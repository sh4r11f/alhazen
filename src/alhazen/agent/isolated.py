"""Running a drafted experiment's own checks in isolation, before it is saved.

A draft that parses can still fail the moment it runs. ``Checker.run`` copies the assembled
files into a fresh temporary directory and runs, with this host's own Python:

1. ``python -m pytest -q -x`` (the draft's own tests), when pytest is installed here;
2. for a new experiment, ``run.py --task <task> --mode simulate --headless`` once per
   parameter file (at most ``MAX_PARAMETER_FILES``), on a simulated rig written outside the
   project, one trial per condition.

The generated code is untrusted, so it only ever runs inside an operating-system sandbox,
never merely in a subprocess:

- **bubblewrap** (``bwrap``) on Linux. The sandbox starts empty. Bound into it read-only
  are the system's program and library folders and the interpreter with its packages; the
  check's own temporary folder is the only host folder it can write, beside a private
  ``/tmp`` that is discarded. The home directory, other disks and any folder the caller
  protects are not there at all. No network (a new network namespace with nothing in
  it); its own process tree is killed with the check.

``Checker.detect`` uses the sandbox only after ``Checker.self_test`` has seen each of these
hold in it: no network, a write refused outside the check folder, a file outside it
unreadable, the check folder writable, alhazen importable. The environment is rebuilt, not
inherited: no provider keys, tokens or other variables of this process reach the child. CPU
time, file size and open files are limited, every step has a timeout and the whole check a
total limit, and a step's output is read with a fixed memory bound. Everything read back
afterwards goes through ``readback``. Where there is no such sandbox (macOS, Windows, a
Linux without bubblewrap or where it fails its self-test) nothing is executed:
``Checker.detect`` returns None with the reason, and the draft is returned on its static
checks alone, saying so.

What a check proves is software behavior on this host: the draft's own tests pass and a
simulated session runs. It says nothing about the experiment's scientific validity.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import shutil
import site
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from importlib import metadata
from pathlib import Path
from typing import Any, TypeVar

import alhazen
from alhazen.agent import readback, sessions

STEP_SECONDS = 150  # the tests
SIMULATE_SECONDS = 90  # one simulated session (see ``_settle_simulation``)
TOTAL_SECONDS = 330  # every step of one check together
MAX_PARAMETER_FILES = 2
TAIL_CHARS = 6_000
OUTPUT_TAIL_BYTES = 256 * 1024  # of a step's output held in memory while it runs
FILE_SIZE_LIMIT = 256 * 1024 * 1024
OPEN_FILES_LIMIT = 1024

SIM_RIG = """# Written by alhazen's draft check: a simulated rig, no devices, no real data.
monitor:
  {{width_px: 1920, height_px: 1080, width_cm: 53.0, distance_cm: 57.0, refresh_rate_hz: 60.0}}
display: {{backend: simulated}}
devices: {{}}
real_data: false
data_root: {data}
"""


@dataclass(frozen=True)
class Step:
    name: str
    ok: bool
    seconds: float
    exit: int | None
    timed_out: bool
    tail: str
    # pytest node ids that failed or errored (collection errors included), when known.
    failed_tests: tuple[str, ...] = ()
    # A completed session's records against its expectation (``sessions.Result.as_dict``);
    # None for every other step, the crash check included.
    session: dict[str, Any] | None = None
    # Bounded excerpts of what that session wrote (``sessions.evidence``), for a repair.
    evidence: Mapping[str, str] = field(default_factory=dict, compare=False)

    def as_dict(self) -> dict[str, Any]:
        if self.session is not None:
            return {**self._plain(), "session": self.session}
        return self._plain()

    def _plain(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "seconds": self.seconds,
            "exit": self.exit,
            "timedOut": self.timed_out,
            "tail": self.tail[-1_500:],
            "failedTests": list(self.failed_tests[:50]),
        }


@dataclass
class Report:
    """What one check did. ``ran`` False means nothing was executed (``reason`` says why)."""

    ran: bool
    isolation: str
    reason: str = ""
    steps: list[Step] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.ran and all(s.ok for s in self.steps)

    def failures(self) -> str:
        """The failed steps' commands and output, for a person or a repair request."""
        out = []
        for s in self.steps:
            if not s.ok:
                what = "timed out" if s.timed_out else f"exit {s.exit}"
                out.append(f"--- {s.name} ({what}) ---\n{s.tail.strip()}")
        return "\n\n".join(out)

    def line(self) -> str:
        """One plain line for a caller to show or record."""
        if not self.ran:
            return f"Execution checks not run: {self.reason}"
        if self.ok:
            return "Checks passed: " + "; ".join(s.name for s in self.steps)
        return "Checks failed: " + "; ".join(s.name for s in self.steps if not s.ok)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ran": self.ran,
            "ok": self.ok,
            "isolation": self.isolation,
            "reason": self.reason,
            "steps": [s.as_dict() for s in self.steps],
        }


Wrap = Callable[[Sequence[str], Path], list[str]]
_Read = TypeVar("_Read")


class SandboxRefused(Exception):
    """The sandbox cannot be set up without exposing a folder it must not show."""


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def _real(path: str) -> str:
    return os.path.realpath(path)


def _real_dir(path: str | None) -> str | None:
    if not path:
        return None
    real = os.path.realpath(path)
    return real if os.path.isdir(real) else None


def _user_site() -> str | None:
    """The per-user site-packages folder, when this interpreter uses one as it starts: not
    in a virtual environment and not switched off. What a running program has since made
    of ``site.USER_SITE`` is not followed."""
    if sys.prefix != sys.base_prefix or sys.flags.no_user_site or sys.flags.isolated:
        return None
    scheme = "nt_user" if os.name == "nt" else "posix_user"
    try:
        return sysconfig.get_path("purelib", scheme)
    except KeyError:
        return None


def _interpreter_folders() -> set[str]:
    """Where the interpreter, its standard library and its installed packages are."""
    exe = os.path.realpath(sys.executable)
    candidates: list[str | None] = [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        os.path.dirname(os.path.dirname(exe)),
        *(sysconfig.get_path(name) for name in ("stdlib", "platstdlib", "purelib", "platlib")),
        *site.getsitepackages(),
    ]
    candidates.append(_user_site())
    return {real for real in map(_real_dir, candidates) if real}


def _requirement_names(dist: metadata.Distribution) -> list[str]:
    names = []
    for requirement in dist.requires or []:
        match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
        if match:
            names.append(match.group(0))
    return names


def _installed_from(dist: metadata.Distribution) -> dict[str, Any]:
    """The distribution's own record of where it was installed from (direct_url.json), or
    {} when it came from an index."""
    for entry in dist.files or []:
        if entry.name == "direct_url.json" and entry.parent.name.endswith(".dist-info"):
            found = json.loads(Path(str(entry.locate())).read_text(encoding="utf-8"))
            return found if isinstance(found, dict) else {}
    return {}


def _editable_folders() -> set[str]:
    """The package folders of alhazen and of the packages it needs that are installed
    from a source folder (an editable install). Found from each distribution's record of
    where it was installed from, and only the importable packages there: never the source
    folder as a whole, nor anything merely on the import path."""
    found: set[str] = set()
    pending, seen = ["alhazen-vision"], set()
    while pending:
        name = re.sub(r"[-_.]+", "-", pending.pop()).lower()
        if name in seen:
            continue
        seen.add(name)
        try:
            dist = metadata.distribution(name)
            direct = _installed_from(dist)
        except (metadata.PackageNotFoundError, ValueError, OSError):
            continue
        pending += _requirement_names(dist)
        url = str(direct.get("url") or "")
        if not (direct.get("dir_info") or {}).get("editable") or not url.startswith("file://"):
            continue
        root = _real_dir(urllib.request.url2pathname(urllib.parse.urlparse(url).path))
        if root is None:
            continue
        for base in (root, os.path.join(root, "src")):
            try:
                names = sorted(os.listdir(base))[:2000]
            except OSError:
                continue
            for child in names:
                folder = os.path.join(base, child)
                if not os.path.isfile(os.path.join(folder, "__init__.py")):
                    continue
                try:
                    spec = importlib.util.find_spec(child)
                except (ImportError, ValueError, AttributeError):
                    continue
                places = list(spec.submodule_search_locations or []) if spec else []
                if os.path.realpath(folder) in {os.path.realpath(p) for p in places}:
                    found.add(os.path.realpath(folder))
    return found


def _keep_paths() -> list[str]:
    """The folders the sandbox binds read only besides the system's: the interpreter's
    prefixes, its standard library and site-packages, and the package folders of an
    editable alhazen or of its editable dependencies. The import path as a whole is not
    used: it also holds the folder a program was started from, a script's folder and
    PYTHONPATH entries, which are someone's files and not packages. Raises SandboxRefused
    when that leaves alhazen itself out, or when a folder would take the home directory
    with it."""
    found = _interpreter_folders() | _editable_folders()
    package = os.path.dirname(os.path.realpath(alhazen.__file__))
    if not _under(package, found):
        raise SandboxRefused(
            f"alhazen is imported from {package}, which is neither an installed package "
            "folder nor an editable install; install alhazen to run generated code"
        )
    home = os.path.realpath(os.path.expanduser("~"))
    for path in found:
        if _under(home, [path]):
            raise SandboxRefused(
                f"the interpreter's folder {path} holds the home directory, which the "
                "sandbox never shows"
            )
    out: list[str] = []
    for p in sorted(found, key=len):
        if not _under(p, out):
            out.append(p)
    return out


def _links(path: str, bound: Sequence[str]) -> list[tuple[str, str]]:
    """The links on the way from ``path`` to the file it names that lie outside every
    folder in ``bound``, as (target, link): a virtual environment's interpreter is often
    reached through a link beside the real installation, which the sandbox must have too."""

    def inside(candidate: str) -> bool:
        return any(candidate == b or candidate.startswith(b.rstrip("/") + "/") for b in bound)

    out: list[tuple[str, str]] = []
    pending = [path]
    seen: set[str] = set()
    while pending and len(seen) < 40:
        current = pending.pop()
        walked = "/"
        for part in [p for p in current.split("/") if p]:
            walked = os.path.join(walked, part)
            if walked in seen or not os.path.islink(walked):
                continue
            seen.add(walked)
            target = os.readlink(walked)
            if not inside(walked):
                out.append((target, walked))
            rest = current[len(walked) :]
            pending.append(os.path.normpath(os.path.join(os.path.dirname(walked), target)) + rest)
            break
    return out


# What a check may read of the system: program and library folders, and the few files the
# dynamic loader and the clock need. Nothing else of the host is bound into the sandbox.
_SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
_SYSTEM_FILES = ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/localtime")


def _bwrap(protect: Sequence[str]) -> Wrap:
    """The bubblewrap command of one step. The sandbox starts empty and gets, read-only,
    the system's program and library folders and the interpreter with its packages; the
    check folder is the only host folder it can write. ``protect`` names folders that must
    never be bound, even when the interpreter's own paths lie inside them."""
    hidden = [os.path.realpath(p) for p in protect]

    def allowed(path: str) -> bool:
        return not any(path == h or path.startswith(h.rstrip("/") + "/") for h in hidden)

    keep = [k for k in _keep_paths() if allowed(k)]
    links = [
        pair
        for pair in _links(os.path.abspath(sys.executable), [*_SYSTEM_DIRS, *keep])
        if allowed(os.path.realpath(pair[1]))
    ]

    def wrap(argv: Sequence[str], work: Path) -> list[str]:
        cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session"]
        for path in (*_SYSTEM_DIRS, *_SYSTEM_FILES):
            if os.path.exists(path):
                cmd += ["--ro-bind", path, path]
        cmd += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
        for k in keep:
            if not any(k == d or k.startswith(d + "/") for d in _SYSTEM_DIRS):
                cmd += ["--ro-bind", k, k]
        # The sandbox's own root is an empty temporary filesystem: made read-only once the
        # binds are in place, so the folders leading to them cannot be written either.
        for target, link in links:
            cmd += ["--symlink", target, link]
        cmd += ["--bind", str(work), str(work), "--remount-ro", "/"]
        cmd += ["--chdir", str(work / "project"), "--", *argv]
        return cmd

    return wrap


# The system's own program folders, for a check's PATH.
_SYSTEM_PATH = (
    [os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32")]
    if sys.platform == "win32"
    else ["/usr/local/bin", "/usr/bin", "/bin"]
)


def _system_env(work: Path | None) -> dict[str, str]:
    """What a process needs from the system to start at all, and nothing else of this process's.
    On Windows Python cannot initialise its random source (or start a subprocess) without
    SYSTEMROOT, and a check would fail as "Provider DLL failed to initialize correctly";
    its temporary and home folders follow the check's own folder, as TMPDIR and HOME do."""
    if sys.platform != "win32":
        return {}
    env = {
        k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ
    }
    if work is not None:
        env.update(TEMP=str(work / "tmp"), TMP=str(work / "tmp"), USERPROFILE=str(work / "home"))
    return env


def _limits(cpu_seconds: int) -> Callable[[], None] | None:
    # sys.platform rather than os.name: mypy narrows on it, so the Windows type check
    # does not look for `resource` (POSIX only) in this function.
    if sys.platform == "win32":
        return None

    def apply() -> None:
        import resource

        for name, value in (
            ("RLIMIT_CPU", cpu_seconds),
            ("RLIMIT_FSIZE", FILE_SIZE_LIMIT),
            ("RLIMIT_NOFILE", OPEN_FILES_LIMIT),
            ("RLIMIT_CORE", 0),
        ):
            limit = getattr(resource, name, None)
            if limit is None:
                continue
            _soft, hard = resource.getrlimit(limit)
            want = value if hard == resource.RLIM_INFINITY else min(value, hard)
            with contextlib.suppress(ValueError, OSError):
                resource.setrlimit(limit, (want, hard))

    return apply


# Run inside the sandbox by ``Checker.self_test``: exits with the property that does not hold.
_PROBE = """import os, socket, sys
import alhazen
work, canary = {work!r}, {canary!r}
def under(path, roots):
    return any(path == r or path.startswith(r.rstrip('/') + '/') for r in roots)
for folder in (os.path.join(work, 'project'), os.environ['TMPDIR']):
    try:
        with open(os.path.join(folder, 'probe.txt'), 'w') as handle:
            handle.write('x')
    except OSError as error:
        sys.exit('the check folder is not writable: ' + folder)
# Beside the check folder the sandbox has private temporary space, where a write may
# succeed without reaching the host: the host looks for this file afterwards.
try:
    with open(os.path.join(os.path.dirname(work), 'alhazen-sandbox-probe.txt'), 'w') as handle:
        handle.write('x')
except OSError:
    pass
for folder in {outside!r}:
    try:
        with open(os.path.join(folder, 'alhazen-sandbox-probe.txt'), 'w') as handle:
            handle.write('x')
    except OSError:
        continue
    os.remove(os.path.join(folder, 'alhazen-sandbox-probe.txt'))
    sys.exit('a write outside the check folder succeeded: ' + folder)
if os.path.exists(canary):
    sys.exit('a file outside the check folder is readable')
for p in {hidden!r}:
    if os.path.isdir(p) and os.listdir(p):
        sys.exit('a protected directory is visible: ' + p)
# What may be seen is worked out here, inside the sandbox, from this interpreter and the
# alhazen it imported: not from the list of folders the sandbox was given.
import site, sysconfig
def real(p):
    return os.path.realpath(p) if p else ''
own = [real(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix)]
own += [real(sysconfig.get_path(n)) for n in ('stdlib', 'platstdlib', 'purelib', 'platlib')]
own += [real(p) for p in site.getsitepackages()]
usersite = real({usersite!r})
if usersite and os.path.basename(usersite) == 'site-packages' and sys.prefix == sys.base_prefix:
    own.append(usersite)
own += [os.path.dirname(os.path.dirname(real(sys.executable)))]
own = [p for p in own if p and os.path.isdir(p)]
places = {places!r}
roots = {roots!r}
# The package folders of editable installs: each must be a package, and none may be or
# hold a place the caller stands in.
packages = [os.path.dirname(real(alhazen.__file__))]
for p in {packages!r}:
    if not os.path.isfile(os.path.join(p, '__init__.py')):
        sys.exit('a folder that is not a package is visible: ' + p)
    packages.append(p)
for p in packages:
    if not under(p, own) and any(under(q, [p]) for q in places):
        sys.exit('a package folder holds a folder of the caller: ' + p)
kept = own + packages + [work]
def exposed(folder):
    # What is visible under folder and is neither the way to a kept folder nor inside one.
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(folder, name)
        if under(path, kept):
            continue
        if os.path.islink(path) and under(real(path), own):
            continue  # a link on the way to the interpreter shows nothing by itself
        if any(k.startswith(path + '/') for k in kept):
            out += exposed(path)
        else:
            out.append(path)
    return out
for place in places:
    if under(place, kept):
        continue  # the caller stands inside the interpreter's or a package's own folder
    # The system's folders and the sandbox's private /tmp are not the caller's files.
    seen = [p for p in exposed(place) if not under(p, roots)]
    if seen:
        sys.exit('files of the caller are visible: ' + ', '.join(seen[:5]))
extra = [p for p in exposed('/') if not under(p, roots)]
if extra:
    sys.exit('folders outside the system folders are visible: ' + ', '.join(extra[:5]))
s = socket.socket()
s.settimeout(3)
try:
    if s.connect_ex(('1.1.1.1', 53)) == 0:
        sys.exit('the network is reachable')
except OSError:
    pass
print('sandbox ok')
"""


class Checker:
    """Runs a draft's checks through ``wrap`` (a sandbox command builder)."""

    def __init__(
        self,
        wrap: Wrap,
        isolation: str,
        *,
        python: str | None = None,
        step_seconds: float = STEP_SECONDS,
        simulate_seconds: float = SIMULATE_SECONDS,
        total_seconds: float = TOTAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.wrap = wrap
        self.isolation = isolation
        self.python = python or sys.executable
        self.step_seconds = step_seconds
        self.simulate_seconds = simulate_seconds
        self.total_seconds = total_seconds
        self.clock = clock

    @classmethod
    def detect(cls, protect: Sequence[str | os.PathLike[str]] = ()) -> tuple[Checker | None, str]:
        """The best sandbox on this host, or (None, why nothing will be executed).
        ``protect``: directories the checks must never see."""
        paths = [str(p) for p in protect]
        if not sys.platform.startswith("linux"):
            return None, (
                f"no process sandbox on this host ({sys.platform}); generated code is only "
                "executed inside bubblewrap on Linux"
            )
        if not shutil.which("bwrap"):
            return None, (
                "no process sandbox on this host (bubblewrap is needed); generated code was "
                "not executed"
            )
        try:
            checker = cls(_bwrap(paths), "bubblewrap")
        except SandboxRefused as refused:
            return (
                None,
                f"the process sandbox was not used ({refused}); generated code was not executed",
            )
        why = checker.self_test(paths)
        if not why:
            return checker, ""
        return None, (
            f"the process sandbox failed its self-test (bubblewrap: {why[:400]}); "
            "generated code was not executed"
        )

    def self_test(self, protect: Sequence[str] = ()) -> str:
        """Why this sandbox is unusable, or "". Inside it alhazen must import, the network
        must be unreachable, a write must succeed in the check folder and in its private
        temporary space and fail everywhere else, and nothing outside the system folders,
        the interpreter and the check folder may be readable: a file put beside the check
        folder for this test, the home directory, ``protect``. A sandbox that fails any of
        these is never used, so a broken sandbox cannot run or blame a draft."""
        home = os.path.realpath(os.path.expanduser("~"))
        # Where the caller stands: its home, the folder it was started in and everything
        # on its import path. The probe decides by itself which of these are package
        # folders; the rest must not be visible.
        places = [home]
        for entry in (os.getcwd(), *sys.path):
            real = _real_dir(entry or os.getcwd())
            if real and real not in places:
                places.append(real)
        try:
            packages = sorted(_editable_folders() - {os.path.dirname(_real(alhazen.__file__))})
        except OSError:
            packages = []
        with tempfile.TemporaryDirectory(prefix="alhazen-sandbox-test-") as tmp:
            outer = Path(tmp).resolve()
            work = outer / "check"
            for sub in ("project", "home", "tmp"):
                (work / sub).mkdir(parents=True)
            canary = outer / "outside.txt"
            canary.write_text("outside the check folder", encoding="utf-8")
            probe = _PROBE.format(
                work=str(work),
                canary=str(canary),
                outside=[home, "/", "/usr", sys.prefix],
                hidden=[p for p in protect if os.path.isdir(p)],
                places=places,
                packages=packages,
                usersite=_user_site() or "",
                roots=[*_SYSTEM_DIRS, "/etc", "/dev", "/proc", "/tmp"],
            )
            step = self._step(
                "sandbox self-test", [self.python, "-c", probe], work, self.clock() + 60
            )
            leaked = [p.name for p in outer.iterdir() if p.name not in ("check", "outside.txt")]
        if leaked:
            return "a write outside the check folder succeeded"
        if step.ok and "sandbox ok" in step.tail:
            return ""
        return (step.tail.strip().splitlines() or ["no output"])[-1][:200]

    # ------------------------------------------------------------------ running
    def _env(self, work: Path) -> dict[str, str]:
        bindir = os.path.dirname(self.python)
        return {
            **_system_env(work),
            "PATH": os.pathsep.join([bindir, *_SYSTEM_PATH]),
            "HOME": str(work / "home"),
            "TMPDIR": str(work / "tmp"),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            # The session log's times are read against this process's clock
            # (``sessions.trial_ages``): one zone, whatever this host's is.
            "TZ": "UTC",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": "src",
            "MPLBACKEND": "Agg",
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NO_COLOR": "1",
        }

    def _step(
        self,
        name: str,
        argv: Sequence[str],
        work: Path,
        deadline: float,
        seconds: float | None = None,
        cpu_seconds: float | None = None,
    ) -> Step:
        left = deadline - self.clock()
        if left < 5:
            return Step(
                name, False, 0.0, None, True, "Not run: the check's total time was used up."
            )
        limit = min(self.step_seconds if seconds is None else seconds, left)
        began = self.clock()
        cmd = self.wrap(list(argv), work)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(work / "project"),
                env=self._env(work),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                preexec_fn=_limits(int(limit if cpu_seconds is None else cpu_seconds) + 5),
            )
        except OSError as error:
            return Step(name, False, 0.0, None, False, f"Could not start: {error}")
        timed_out = False
        tail = _Tail(proc.stdout)
        try:
            proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(proc)
            proc.wait()
        text = tail.close().decode("utf-8", "replace")
        text = text.replace(str(work / "project") + "/", "").replace(str(work), "<check>")
        text = re.sub(r"\x1b\[[0-9;]*m", "", text)
        home = os.path.expanduser("~")
        if len(home) > 1:
            text = text.replace(home, "~")
        code = proc.returncode
        return Step(
            name,
            (not timed_out) and code == 0,
            round(self.clock() - began, 1),
            None if timed_out else code,
            timed_out,
            text[-TAIL_CHARS:],
        )

    def has_pytest(self) -> bool:
        try:
            return (
                subprocess.run(
                    [self.python, "-c", "import pytest"],
                    capture_output=True,
                    timeout=30,
                    env={
                        **_system_env(None),
                        "PATH": os.pathsep.join(_SYSTEM_PATH),
                        "PYTHONNOUSERSITE": "1",
                    },
                ).returncode
                == 0
            )
        except (OSError, subprocess.SubprocessError):
            return False

    def run_module(
        self,
        files: Mapping[str, bytes],
        module: str,
        arguments: Sequence[str] = (),
        *,
        name: str,
        seconds: float,
        read: Callable[[Path], _Read],
        cpu_seconds: float | None = None,
    ) -> tuple[Step, _Read]:
        """Copy ``files`` into a temporary project and run ``python -m module arguments``
        there as one step: the same sandbox, environment and limits as every step of
        ``run``, stopped after ``seconds``. Its processor time is limited to the same
        number of seconds, or to ``cpu_seconds`` for a step whose work runs on several
        threads at once. ``module`` is one of alhazen's own, which the
        sandbox already holds; the project's files are what it works on. The check folder
        is ``read`` before it is removed, whether or not the step succeeded, and what
        ``read`` returns comes back with the step; ``read`` gets the folder and must take
        what the step wrote through ``readback``."""
        with tempfile.TemporaryDirectory(prefix="alhazen-draft-check-") as tmp:
            work = Path(tmp).resolve()
            _lay_out(work, files).mkdir(exist_ok=True)
            step = self._step(
                name,
                [self.python, "-m", module, *arguments],
                work,
                self.clock() + seconds,
                seconds,
                cpu_seconds,
            )
            return step, read(work)

    def run(
        self,
        files: Mapping[str, bytes],
        *,
        task: str | None = None,
        parameter_files: Sequence[str] = (),
        total_seconds: float | None = None,
        session: sessions.Expectation | None = None,
    ) -> Report:
        """Copy ``files`` into a temporary project and run its checks. ``task`` (a new
        experiment's task name) adds one simulated session per parameter file;
        ``total_seconds`` shortens the check's total limit (a draft's remaining time).
        ``session`` (what a whole session must record) runs the default parameters as a
        completed session instead of a crash check: full length, to its end, its fresh
        records compared with the expectation. The other parameter files keep the crash
        check and its time limit; the completed session runs after them, with whatever is
        left of the check's total time."""
        report = Report(True, self.isolation)
        total = (
            self.total_seconds if total_seconds is None else min(self.total_seconds, total_seconds)
        )
        deadline = self.clock() + total
        with tempfile.TemporaryDirectory(prefix="alhazen-draft-check-") as tmp:
            work = Path(tmp).resolve()
            project = _lay_out(work, files)
            if (project / "tests").is_dir():
                if self.has_pytest():
                    junit = work / "tmp" / "junit.xml"
                    step = self._step(
                        "tests (pytest)",
                        [
                            self.python,
                            "-m",
                            "pytest",
                            "-q",
                            "-rfE",
                            "--maxfail=100",
                            "--continue-on-collection-errors",
                            "-p",
                            "no:cacheprovider",
                            f"--junitxml={junit}",
                        ],
                        work,
                        deadline,
                    )
                    if not step.ok:
                        step = replace(
                            step,
                            failed_tests=_failed_tests(_unlinked(junit.parent) / junit.name),
                        )
                    report.steps.append(step)
                else:
                    report.reason = (
                        "pytest is not installed with this alhazen, so tests were not run"
                    )
            if task and (project / "run.py").is_file():
                chosen: list[str | None] = [p for p in parameter_files if p in files]
                params = chosen[:MAX_PARAMETER_FILES] or [None]
                is_whole = [
                    session is not None and p in (None, "configs/task.yaml") for p in params
                ]
                # Crash checks first: the completed session then has all the time that is left.
                ordered = sorted(zip(is_whole, params, strict=True), key=lambda x: x[0])
                for number, (whole, pfile) in enumerate(ordered, start=1):
                    # Each session records into a folder of its own, made just before it
                    # runs: what the tests, an earlier session or a crash check left is
                    # somewhere else and is never counted as this session's.
                    # The steps before this one could write anywhere in the check folder,
                    # so the folder is a new one under a name they could not know: nothing
                    # they left (a link, a folder that cannot be removed) is in the way.
                    own = Path(tempfile.mkdtemp(prefix=f"session-{number}-", dir=work))
                    records = own / "records"
                    records.mkdir()
                    rig = own / "rig-sim.yaml"
                    rig.write_text(SIM_RIG.format(data=records / "data"), encoding="utf-8")
                    argv = [
                        self.python,
                        "run.py",
                        "--task",
                        task,
                        "--mode",
                        # run mode keeps the parameters' trial counts; simulate mode
                        # rehearses one trial per condition.
                        *(
                            ("run", "--simulate", "all", "--gaze", "autopilot")
                            if whole
                            else ("simulate",)
                        ),
                        "--headless",
                        "--rig",
                        str(rig),
                        "--sub",
                        "sim",
                        "--ses",
                        "1",
                        "--seed",
                        "1",
                    ]
                    if pfile:
                        argv += ["--params", pfile]
                    kind = "completed session" if whole else "simulated session"
                    limit = deadline - self.clock() if whole else self.simulate_seconds
                    step = self._step(
                        f"{kind} ({pfile or 'default parameters'})",
                        argv,
                        work,
                        deadline,
                        limit,
                    )
                    if whole and session is not None:
                        report.steps.append(
                            _settle_session(step, _unlinked(records), session, limit, time.time())
                        )
                    else:
                        report.steps.append(_settle_simulation(step, _progress(_unlinked(records))))
        if not report.steps:
            report.ran = False
            report.reason = report.reason or "the draft has no tests and no task to simulate"
        return report


def _lay_out(work: Path, files: Mapping[str, bytes]) -> Path:
    """The check folder's own folders and the project's files under ``work``; the project."""
    project = work / "project"
    for sub in ("home", "tmp", "sessions"):
        (work / sub).mkdir()
    for path, body in files.items():
        target = project / path
        if not target.resolve().is_relative_to(project.resolve()):
            continue  # paths were checked before; never write outside the project
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    return project


MAX_JUNIT_BYTES = 4 * 1024 * 1024


def _unlinked(folder: Path) -> Path:
    """``folder`` when the way to it holds no link, else a folder that does not exist: the
    session that just ran could have replaced a folder above its records with a link to
    someone else's, and nothing is read through one. (The check's own folder is resolved
    when it is made, so a real path that differs means a link below it.)"""
    try:
        same = folder.resolve() == folder
    except (OSError, RuntimeError):  # RuntimeError: a loop of links, before Python 3.13
        same = False
    return folder if same else folder / "replaced-by-a-link"


# The runner's outcome line, one per attempt: "INFO alhazen.session.runner: trial 3 attempt 1:
# CORRECT" or "...: ABORTED — not completed, condition re-served (tracker_stopped)". Other
# lines about the same trial (warnings, details) are not outcomes.
_TRIAL_LINE = re.compile(
    rb"INFO alhazen\.session\.runner: trial \d+ attempt \d+: ([A-Z][A-Z0-9_]*[^\n]*)"
)
_REASON = re.compile(rb"\(([a-z_]+)\)\s*$")


@dataclass(frozen=True)
class Progress:
    """Trials a simulated session got through: completed, and attempts not completed with
    why (the runner's own words, e.g. ``tracker_stopped``)."""

    completed: int = 0
    not_completed: int = 0
    reasons: tuple[tuple[str, int], ...] = ()

    def describe(self) -> str:
        why = ", ".join(f"{name} x{count}" for name, count in self.reasons[:5])
        return f"{self.not_completed} attempts were not completed" + (f" ({why})" if why else "")


def _progress(work: Path) -> Progress:
    """Read the runner's ``trial N attempt M: <outcome>`` lines in every session.log under
    ``work``, the session's own folder (data written by the sandboxed run: regular files
    inside it only, size-capped, only counted)."""
    completed = 0
    missed = 0
    reasons: dict[str, int] = {}
    for path in readback.find(work, "session.log"):
        text = readback.read(work, path, MAX_JUNIT_BYTES)
        if text is None:
            continue
        for rest in _TRIAL_LINE.findall(text):
            if b"not completed" in rest:
                missed += 1
                found = _REASON.search(rest)
                key = found.group(1).decode() if found else "unknown"
                reasons[key] = reasons.get(key, 0) + 1
            else:
                completed += 1
    if not completed and not missed:
        # No runner log: a trials file written at the end of a session (rows with a false
        # ``completed`` column are not counted).
        completed = _completed_rows(work)
    ordered = tuple(sorted(reasons.items(), key=lambda kv: -kv[1]))
    return Progress(completed, missed, ordered)


def _completed_rows(work: Path) -> int:
    import csv
    import io

    rows = 0
    for path in readback.find(work, "*_trials.csv"):
        raw = readback.read(work, path, MAX_JUNIT_BYTES, whole=True)
        if raw is None:
            continue
        try:
            for row in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"), newline="")):
                flag = str(row.get("completed", "true")).strip().lower()
                rows += flag not in ("false", "0", "no", "")
        except csv.Error:
            continue
    return rows


def _settle_simulation(step: Step, progress: Progress) -> Step:
    """A simulated session is a crash test, not a duration test. It passes when it ran
    without an error (to its end, or stopped at its time limit) and completed at least one
    trial; a session whose every attempt was cut short (a fault re-served forever) fails."""
    if step.timed_out or step.ok:
        if progress.completed > 0:
            if not step.timed_out:
                return step
            note = (
                f"\n[draft check] stopped at the time limit after {progress.completed} "
                f"completed trial{'s' if progress.completed != 1 else ''}, without an error; "
                "the rest of the session was not run."
            )
            if progress.not_completed:
                note += f" Also: {progress.describe()}."
            return replace(step, ok=True, tail=step.tail + note)
        detail = f": {progress.describe()}" if progress.not_completed else ""
        when = "before the time limit" if step.timed_out else "in the whole session"
        note = f"\n[draft check] no trial was completed {when}{detail}."
        return replace(step, ok=False, tail=step.tail + note)
    return step


def _settle_session(
    step: Step,
    work: Path,
    expectation: sessions.Expectation,
    limit: float = 0.0,
    stopped: float = 0.0,
) -> Step:
    """A completed session is not the crash check: it passes only when the process ended by
    itself without an error and the records it left hold exactly the expected trials. A
    session stopped at its time limit is never complete. When something in what it recorded
    is wrong, or it had stopped running trials before ``stopped`` (``time.time()`` at the
    limit), it fails, for a repair; otherwise it is too long for this check
    (``session["status"] == "too_long"``): the step is not a failure, since no repair of
    the code would help, and its session says it was not confirmed."""
    rows, source = sessions.read(work)
    result = sessions.compare(
        expectation,
        rows,
        source,
        finished=step.ok,
        timed_out=step.timed_out,
        seconds=step.seconds,
        limit=limit,
        ages=sessions.trial_ages(work, stopped, step.seconds) if step.timed_out else None,
    )
    note = "\n[draft check] " + result.line()
    if result.mismatches:
        note += "\n" + "\n".join(f"- {m}" for m in result.mismatches)
    if result.too_long:
        note += "\n[draft check] Not confirmed: " + result.reason()
    return replace(
        step,
        name=step.name.replace("completed session", "session too long to check")
        if result.too_long
        else step.name,
        ok=result.ok or result.too_long,
        tail=step.tail + note,
        session=result.as_dict(),
        evidence=sessions.evidence(work, rows, expectation),
    )


class _Tail:
    """The last ``OUTPUT_TAIL_BYTES`` of a step's output, read as it is written. The pipe
    is drained to its end whatever its length, so the child never blocks on a full pipe
    and this process never holds more than the tail."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._kept = bytearray()
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        try:
            while True:
                chunk = self._stream.read1(65_536)
                if not chunk:
                    return
                self._kept += chunk
                if len(self._kept) > 2 * OUTPUT_TAIL_BYTES:
                    del self._kept[:-OUTPUT_TAIL_BYTES]
        except (OSError, ValueError):
            return

    def close(self) -> bytes:
        """What was kept, once the output has ended (or, for a grandchild that still holds
        the pipe, after a short wait)."""
        self._thread.join(5)
        with contextlib.suppress(OSError):
            self._stream.close()
        return bytes(self._kept[-OUTPUT_TAIL_BYTES:])


def _failed_tests(path: Path) -> tuple[str, ...]:
    """Failed or errored test ids from pytest's JUnit report (written by the sandboxed run,
    so read with a size cap and treated as data)."""
    import xml.etree.ElementTree as ET

    raw = readback.read(path.parent, path, MAX_JUNIT_BYTES, whole=True)
    if raw is None:
        return ()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ()
    out: list[str] = []
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            cls = case.get("classname") or ""
            name = case.get("name") or ""
            out.append(f"{cls}::{name}" if cls else name)
    return tuple(sorted(set(out)))[:500]


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":  # no process groups to kill (and no os.killpg)
        with contextlib.suppress(OSError):
            proc.kill()
        return
    try:
        os.killpg(proc.pid, 9)
    except OSError:
        with contextlib.suppress(OSError):
            proc.kill()


__all__ = ["Checker", "Report", "Step", "TOTAL_SECONDS", "STEP_SECONDS"]
