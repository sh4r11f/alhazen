"""Running a drafted experiment's own checks in isolation, before it is saved.

A draft that parses can still fail the moment it runs. ``Checker.run`` copies the assembled
files into a fresh temporary directory and runs, with this host's own Python:

1. ``python -m pytest -q -x`` (the draft's own tests), when pytest is installed here;
2. for a new experiment, ``run.py --task <task> --mode simulate --headless`` once per
   parameter file (at most ``MAX_PARAMETER_FILES``), on a simulated rig written outside the
   project, one trial per condition.

The generated code is untrusted, so it only ever runs inside an operating-system sandbox,
never merely in a subprocess:

- **bubblewrap** (``bwrap``), preferred: the whole filesystem read-only, the home directory
  and any directory the caller protects replaced by empty ones, only the temporary project writable,
  no network (a new network namespace with nothing in it), its own process tree killed with
  the check;
- **unshare** (Linux user, mount, network and pid namespaces) when bwrap is missing: no
  network, the home directory and protected directories replaced by empty ones (the
  interpreter's own files bound back read-only), killed with the check.

The environment is rebuilt, not inherited: no provider keys, tokens or other variables of
this process reach the child. CPU time, file size and open files are limited, every step has a
timeout and the whole check a total limit. Where no sandbox is available (macOS, Windows, a
Linux without user namespaces) nothing is executed: ``Checker.detect`` returns None with the
reason, and the draft is saved on its static checks alone, saying so.

What a check proves is software behavior on this host: the draft's own tests pass and a
simulated session runs. It says nothing about the experiment's scientific validity.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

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


def _keep_paths() -> list[str]:
    """Directories the interpreter needs (its prefixes and import path), deepest-first
    duplicates removed."""
    found: set[str] = set()
    for p in (sys.prefix, sys.base_prefix, sys.exec_prefix):
        found.add(os.path.realpath(p))
    exe = os.path.realpath(sys.executable)
    found.add(os.path.dirname(os.path.dirname(exe)))
    for entry in sys.path:
        if entry and os.path.isdir(entry):
            found.add(os.path.realpath(entry))
    out: list[str] = []
    for p in sorted(found, key=len):
        if not any(p == q or p.startswith(q.rstrip("/") + "/") for q in out):
            out.append(p)
    return out


def _bwrap(protect: Sequence[str]) -> Wrap:
    home = os.path.realpath(os.path.expanduser("~"))
    keep = _keep_paths()

    def wrap(argv: Sequence[str], work: Path) -> list[str]:
        cmd = [
            "bwrap",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--unshare-all",  # network, pid, ipc, uts, cgroup, user
            "--die-with-parent",
            "--new-session",
        ]
        masked = [
            m for m in dict.fromkeys([home, *map(os.path.realpath, protect)]) if os.path.isdir(m)
        ]
        for m in masked:
            cmd += ["--tmpfs", m]
        for k in keep:
            if any(k == m or k.startswith(m.rstrip("/") + "/") for m in [*masked, "/tmp"]):
                cmd += ["--ro-bind", k, k]
        cmd += ["--bind", str(work), str(work), "--chdir", str(work / "project"), "--", *argv]
        return cmd

    return wrap


def _unshare(protect: Sequence[str]) -> Wrap:
    import shlex

    home = os.path.realpath(os.path.expanduser("~"))
    keep = _keep_paths()

    def wrap(argv: Sequence[str], work: Path) -> list[str]:
        stash = work / ".stash"
        stash.mkdir(exist_ok=True)
        q = shlex.quote
        lines = ["set -e"]
        if os.path.isdir(home):
            lines += [
                f"mount --rbind {q(home)} {q(str(stash))}",
                f"mount -t tmpfs -o mode=700,size=64m tmpfs {q(home)}",
            ]
            for k in [*keep, str(work)]:
                if k.startswith(home.rstrip("/") + "/"):
                    rel = os.path.relpath(k, home)
                    ro = k != str(work)
                    lines += [
                        f"mkdir -p {q(k)}",
                        f"mount --rbind {q(str(stash / rel))} {q(k)}",
                    ]
                    if ro:
                        lines.append(f"mount -o remount,bind,ro {q(k)}")
            lines.append(f"umount -l {q(str(stash))}")
        for m in dict.fromkeys(map(os.path.realpath, protect)):
            if os.path.isdir(m) and not m.startswith(home.rstrip("/") + "/"):
                lines.append(f"mount -t tmpfs -o mode=700,size=1m tmpfs {q(m)}")
        lines.append(f"cd {q(str(work / 'project'))}")
        lines.append('exec "$@"')
        return [
            "unshare",
            "--user",
            "--map-root-user",
            "--net",
            "--mount",
            "--pid",
            "--fork",
            "--kill-child",
            "--",
            "sh",
            "-c",
            "\n".join(lines),
            "sh",
            *argv,
        ]

    return wrap


def _works(cmd: list[str]) -> bool:
    try:
        return (
            subprocess.run(
                cmd, capture_output=True, timeout=20, env={"PATH": "/usr/bin:/bin"}
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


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
                "executed under Linux namespaces"
            )
        failed: list[str] = []
        if shutil.which("bwrap") and _works(
            ["bwrap", "--ro-bind", "/", "/", "--unshare-all", "--die-with-parent", "true"]
        ):
            checker = cls(_bwrap(paths), "bubblewrap")
            why = checker.self_test(paths)
            if not why:
                return checker, ""
            failed.append(f"bubblewrap: {why}")
        if shutil.which("unshare") and _works(
            [
                "unshare",
                "--user",
                "--map-root-user",
                "--net",
                "--mount",
                "--pid",
                "--fork",
                "--kill-child",
                "true",
            ]
        ):
            checker = cls(_unshare(paths), "linux-namespaces")
            why = checker.self_test(paths)
            if not why:
                return checker, ""
            failed.append(f"linux namespaces: {why}")
        if failed:
            return None, (
                "the process sandbox failed its self-test (" + "; ".join(failed)[:400] + "); "
                "generated code was not executed"
            )
        return None, (
            "no process sandbox on this host (bubblewrap or unprivileged user namespaces are "
            "needed); generated code was not executed"
        )

    def self_test(self, protect: Sequence[str] = ()) -> str:
        """Why this sandbox is unusable, or "": inside it alhazen must import, the network
        must be unreachable and ``protect`` and the home directory's files invisible. A
        sandbox that fails is never used, so a broken sandbox cannot blame a draft."""
        hidden = [p for p in protect if os.path.isdir(p)]
        home = os.path.expanduser("~")
        # What the sandbox binds back into the hidden home on purpose: the interpreter's
        # own directories under it (_keep_paths, read only). The probe's interpreter
        # cannot know them all: this process's import path can hold more than a fresh
        # one's (PsychoPy, once imported, adds ~/.psychopy3/packages), and the probe
        # would otherwise call that directory a leak.
        real_home = os.path.realpath(home)
        kept = sorted(
            {
                os.path.relpath(k, real_home).split(os.sep)[0]
                for k in _keep_paths()
                if k.startswith(real_home.rstrip(os.sep) + os.sep)
            }
        )
        probe = (
            "import os, socket, sys\n"
            "import alhazen\n"
            f"hidden = {hidden!r}\n"
            "for p in hidden:\n"
            "    if os.path.isdir(p) and os.listdir(p):\n"
            "        sys.exit('a protected directory is visible: ' + p)\n"
            f"home = {home!r}\n"
            "if os.path.isdir(home):\n"
            "    seen = [n for n in os.listdir(home)]\n"
            "    allowed = {os.path.relpath(p, home).split(os.sep)[0] for p in sys.path\n"
            "               if p.startswith(home + os.sep)}\n"
            "    allowed |= {os.path.relpath(sys.prefix, home).split(os.sep)[0]}\n"
            f"    allowed |= set({kept!r})\n"
            "    extra = [n for n in seen if n not in allowed]\n"
            "    if extra:\n"
            "        sys.exit('home directory files are visible: ' + ', '.join(extra[:5]))\n"
            "s = socket.socket()\n"
            "s.settimeout(3)\n"
            "try:\n"
            "    if s.connect_ex(('1.1.1.1', 53)) == 0:\n"
            "        sys.exit('the network is reachable')\n"
            "except OSError:\n"
            "    pass\n"
            "print('sandbox ok')\n"
        )
        with tempfile.TemporaryDirectory(prefix="alhazen-sandbox-test-") as tmp:
            work = Path(tmp).resolve()
            for sub in ("project", "home", "tmp"):
                (work / sub).mkdir()
            step = self._step(
                "sandbox self-test", [self.python, "-c", probe], work, self.clock() + 60
            )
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
                preexec_fn=_limits(int(limit) + 5),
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
            project = work / "project"
            for sub in ("home", "tmp", "sessions"):
                (work / sub).mkdir()
            for path, body in files.items():
                target = project / path
                if not target.resolve().is_relative_to(project.resolve()):
                    continue  # paths were checked before; never write outside the project
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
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
                        step = replace(step, failed_tests=_failed_tests(junit))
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
                    records = work / "sessions" / str(number)
                    shutil.rmtree(records, ignore_errors=True)
                    records.mkdir(parents=True)
                    rig = work / f"rig-sim-{number}.yaml"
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
                            _settle_session(step, records, session, limit, time.time())
                        )
                    else:
                        report.steps.append(_settle_simulation(step, _progress(records)))
        if not report.steps:
            report.ran = False
            report.reason = report.reason or "the draft has no tests and no task to simulate"
        return report


MAX_JUNIT_BYTES = 4 * 1024 * 1024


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
