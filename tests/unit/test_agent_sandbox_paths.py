"""The sandbox never shows the folder its caller stands in.

Each case starts a new interpreter from an invented home directory holding a private
file: as ``python -m``, as a script, with PYTHONPATH pointing there, and from a virtual
environment inside that home. The bind list of the generated command is checked on any
Linux host; with bubblewrap, generated code is also run and must not be able to
read the file.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

import pytest

from alhazen.agent import isolated

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the sandbox is Linux only"
)

SECRET = "PRIVATE-7391"

# Started inside the invented home. Prints what the sandbox would bind, and with a working
# sandbox what generated code can read of the caller's files.
DRIVER = """
import json, os, sys, tempfile, time
from pathlib import Path
from alhazen.agent import isolated

home = os.path.realpath(os.path.expanduser("~"))
out = {"home": home, "cwd": os.path.realpath(os.getcwd()), "path": sys.path}
try:
    out["keep"] = isolated._keep_paths()
    cmd = isolated._bwrap([])(["python"], Path("/check"))
    out["bound"] = [cmd[i + 1] for i, w in enumerate(cmd) if w in ("--ro-bind", "--bind")]
except isolated.SandboxRefused as refused:
    out["refused"] = str(refused)
if os.environ.get("RUN_SANDBOX"):
    checker, why = isolated.Checker.detect()
    out["why"] = why
    if checker is not None:
        read = (
            "import os, sys\\n"
            "import alhazen\\n"
            "for p in sys.argv[1:]:\\n"
            "    try:\\n"
            "        print('READ', open(p).read())\\n"
            "    except OSError as error:\\n"
            "        print('HIDDEN', p, os.path.exists(os.path.dirname(p)))\\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(os.path.realpath(tmp)) / "check"
            for sub in ("project", "home", "tmp"):
                (work / sub).mkdir(parents=True)
            step = checker._step(
                "read", [checker.python, "-c", read, *json.loads(os.environ["SECRETS"])],
                work, time.monotonic() + 60,
            )
        out["ok"], out["tail"] = step.ok, step.tail
print("RESULT" + json.dumps(out))
"""


@pytest.fixture
def tmp_path(tmp_path):
    """Outside /tmp where possible: the sandbox has a private /tmp of its own, so a home
    invented there would be judged as that scratch space and not as somebody's files."""
    if not os.path.isdir("/var/tmp") or not os.access("/var/tmp", os.W_OK):
        yield tmp_path
        return
    made = tempfile.mkdtemp(prefix="alhazen-test-", dir="/var/tmp")
    try:
        yield Path(os.path.realpath(made))
    finally:
        shutil.rmtree(made, ignore_errors=True)


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home" / "someone"
    (home / "private").mkdir(parents=True)
    (home / "private" / "notes.txt").write_text(SECRET)
    (home / "beside.txt").write_text(SECRET)
    (home / "startme.py").write_text(DRIVER)
    return home


def _start(home: Path, argv: list[str], cwd: Path, sandbox: bool, **env: str) -> dict:
    secrets = [str(home / "private" / "notes.txt"), str(home / "beside.txt")]
    environ = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "SECRETS": json.dumps(secrets),
        **({"RUN_SANDBOX": "1"} if sandbox else {}),
        **env,
    }
    done = subprocess.run(
        argv, cwd=cwd, env=environ, capture_output=True, text=True, timeout=300, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.rsplit("RESULT", 1)[1])


def _cases(home: Path, elsewhere: Path, python: str) -> dict[str, tuple[list[str], Path, dict]]:
    return {
        "module": ([python, "-m", "startme"], home, {}),
        "script": ([python, str(home / "startme.py")], elsewhere, {}),
        "pythonpath": ([python, "-c", "import startme"], elsewhere, {"PYTHONPATH": str(home)}),
    }


def _holds(folder: str, path: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _assert_nothing_of_the_caller_is_bound(out: dict, home: Path) -> None:
    real = os.path.realpath(home)
    assert real in {os.path.realpath(p) for p in out["path"] if p} | {out["cwd"]}
    for bound in out["bound"]:
        if bound == "/check":
            continue
        # Neither the home, nor a folder holding it, nor anything in it.
        assert not _holds(bound, real) and not _holds(real, bound), bound
        assert not _holds(bound, out["cwd"]) or out["cwd"] != real, bound


@pytest.mark.parametrize("case", ["module", "script", "pythonpath"])
def test_the_callers_folder_is_never_in_the_bind_list(tmp_path, case):
    home = _home(tmp_path)
    argv, cwd, env = _cases(home, tmp_path, sys.executable)[case]
    out = _start(home, argv, cwd, False, **env)
    assert "refused" not in out, out
    _assert_nothing_of_the_caller_is_bound(out, home)
    assert str(home) not in out["keep"]


@pytest.mark.sandbox
@pytest.mark.parametrize("case", ["module", "script", "pythonpath"])
def test_generated_code_cannot_read_the_callers_folder(tmp_path, case):
    home = _home(tmp_path)
    argv, cwd, env = _cases(home, tmp_path, sys.executable)[case]
    out = _start(home, argv, cwd, True, **env)
    assert out["why"] == "" and out["ok"], out
    assert SECRET not in out["tail"] and out["tail"].count("HIDDEN") == 2, out["tail"]
    # Not even the folders are there.
    assert "True" not in out["tail"]


def _venv_in(home: Path) -> str:
    """A virtual environment inside the home, holding copies of alhazen and of the
    installed packages it imports (hard links where the disk allows)."""
    venv = home / "envs" / "work"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    python = str(venv / "bin" / "python")
    target = subprocess.run(
        [python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    listed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, alhazen, alhazen.agent.isolated\n"
            "print('\\n'.join(sorted({m.split('.')[0] for m in sys.modules})))",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    sources = {sysconfig.get_path("purelib"), sysconfig.get_path("platlib")}

    def link(src: str, dst: str) -> None:
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    for source in sources:
        for entry in sorted(os.listdir(source)):
            stem = entry.split(".")[0]
            if stem not in listed or entry.endswith((".pth", ".dist-info")) or stem == "alhazen":
                continue
            path = os.path.join(source, entry)
            if os.path.isdir(path):
                shutil.copytree(path, os.path.join(target, entry), copy_function=link)
            else:
                link(path, os.path.join(target, entry))
    package = os.path.dirname(os.path.realpath(isolated.alhazen.__file__))
    shutil.copytree(
        package,
        os.path.join(target, "alhazen"),
        copy_function=link,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return python


def test_a_virtual_environment_in_the_home_binds_itself_and_not_its_siblings(tmp_path):
    home = _home(tmp_path)
    python = _venv_in(home)
    (home / "envs" / "beside-the-environment.txt").write_text(SECRET)
    out = _start(home, [python, "-m", "startme"], home, False)
    assert "refused" not in out, out
    venv = os.path.realpath(home / "envs" / "work")
    real = os.path.realpath(home)
    inside = [b for b in out["bound"] if _holds(real, b)]
    assert inside == [venv], out["bound"]
    assert not any(_holds(b, real) for b in out["bound"])


@pytest.mark.sandbox
def test_a_virtual_environment_in_the_home_works_without_showing_its_siblings(tmp_path):
    home = _home(tmp_path)
    python = _venv_in(home)
    beside = home / "envs" / "beside-the-environment.txt"
    beside.write_text(SECRET)
    secrets = [str(home / "private" / "notes.txt"), str(home / "beside.txt"), str(beside)]
    out = _start(home, [python, "-m", "startme"], home, True, SECRETS=json.dumps(secrets))
    # The self-test passed and the step imported alhazen from the environment.
    assert out["why"] == "" and out["ok"], out
    assert SECRET not in out["tail"] and out["tail"].count("HIDDEN") == 3, out["tail"]


def test_alhazen_importable_only_from_the_callers_folder_is_refused(tmp_path):
    # A copy of the package lying in the folder the program is started from: on the import
    # path, but not installed. It is not bound; the sandbox is refused with the reason.
    home = _home(tmp_path)
    python = _venv_in(home)
    site = subprocess.run(
        [python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    shutil.move(os.path.join(site, "alhazen"), str(home / "alhazen"))
    out = _start(home, [python, "-m", "startme"], home, True)
    assert "neither an installed package folder nor an editable install" in out["refused"]
    # detect() looks for bubblewrap first, so only a host that has it gets as far as the
    # refusal. Either way nothing was executed.
    if shutil.which("bwrap"):
        assert "the process sandbox was not used" in out["why"]
        assert "neither an installed package folder nor an editable install" in out["why"]
    else:
        assert "no process sandbox on this host (bubblewrap is needed)" in out["why"]
    assert "tail" not in out


def test_an_editable_install_binds_its_package_folders_only(tmp_path, monkeypatch):
    # An editable alhazen whose source folder lies in the home: the package folder is
    # bound, not the source folder with whatever else lies in it.
    source = tmp_path / "home" / "someone" / "code" / "alhazen"
    package = source / "src" / "alhazen"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (source / "notes.txt").write_text(SECRET)

    record = tmp_path / "site" / "alhazen_vision-0.dist-info" / "direct_url.json"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"url": source.as_uri(), "dir_info": {"editable": True}}), encoding="utf-8"
    )

    class Entry:
        name, parent = record.name, record.parent

        def locate(self):
            return record

    class Dist:
        requires: list[str] = []
        files = [Entry()]

    class Spec:
        submodule_search_locations = [str(package)]

    monkeypatch.setattr(isolated.metadata, "distribution", lambda name: Dist())
    monkeypatch.setattr(isolated.importlib.util, "find_spec", lambda name: Spec())
    monkeypatch.setattr(isolated.alhazen, "__file__", str(package / "__init__.py"))
    monkeypatch.setenv("HOME", str(tmp_path / "home" / "someone"))
    keep = isolated._keep_paths()
    real = os.path.realpath(package)
    assert real in keep
    assert os.path.realpath(source) not in keep
    assert not any(_holds(k, os.path.realpath(source)) for k in keep)
