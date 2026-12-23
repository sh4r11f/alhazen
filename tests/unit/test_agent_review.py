"""The review of a drafted experiment (agent.contracts, agent.isolated, drafts._review):
static whole-draft checks, sandboxed execution checks, repairs and atomic refusal.
Providers are stubbed; generated code is executed only by the isolated tests, and only
code written here."""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

import pytest
from tests.unit.agent_support import ME, Bench, Shelf, experiment

from alhazen._scaffold import scaffold
from alhazen.agent import contracts, drafts, isolated, providers
from alhazen.agent.isolated import Checker, Report, Step
from alhazen.agent.providers import Reply
from alhazen.platform_client.errors import InvalidRequest

TITLE = "Blink demo"
PKG = "blink_demo"
TASK = f"src/{PKG}/task.py"
REQUIRED = ("configs/task.yaml", TASK, "tests/test_task.py")
GOOD_TASK = "class BlinkDemoTask:\n    pass\n\n\nclass BlinkDemoTaskParams:\n    pass\n"

# A simulated presenter as a model once wrote it (trimmed):
# alhazen polls a response device with no arguments, so poll = keys(self, ctx) fails.
LIVE_SIMULATE = """
from alhazen.modes.simulation import Simulation


class ScriptedOperator:
    def __init__(self, seed: int) -> None:
        self.seed = seed

    def keys(self, ctx):
        return []

    def __call__(self, ctx):
        return self.keys(ctx)

    poll = keys


def simulated_operator(seed: int):
    operator = ScriptedOperator(seed)
    return Simulation(tracker=None, response=operator, describe={})
"""

FIXED_SIMULATE = """
from alhazen.devices.response import ResponseSample
from alhazen.modes.simulation import Simulation


class ScriptedOperator:
    def __init__(self, seed: int) -> None:
        self.seed = seed
        self.pending: list[str] = []

    def on_event(self, event) -> None:
        if event.name == "STREAM_END":
            self.pending.append("r")

    def poll(self) -> ResponseSample:
        keys, self.pending = tuple(self.pending), []
        return ResponseSample(keys=keys)


def simulated_operator(seed: int):
    return Simulation(response=ScriptedOperator(seed), describe={})
"""


def starter_files() -> dict[str, bytes]:
    return {p: t.encode() for p, t in drafts.starter(TITLE).files.items()}


# ---------------------------------------------------------------- static contracts
def test_the_live_simulated_presenter_is_caught_without_running_it():
    files = {**starter_files(), TASK: GOOD_TASK.encode(), f"src/{PKG}/simulate.py": LIVE_SIMULATE}
    problems = contracts.check(files, PKG)
    assert len(problems) == 1
    p = problems[0]
    assert p.path == f"src/{PKG}/simulate.py" and p.line == 15
    assert "ScriptedOperator.poll() cannot be called the way alhazen calls it" in p.message
    assert "requires 1 argument but alhazen passes 0" in p.message


def test_a_response_device_written_to_the_protocol_passes():
    files = {**starter_files(), TASK: GOOD_TASK.encode(), f"src/{PKG}/simulate.py": FIXED_SIMULATE}
    assert contracts.check(files, PKG) == []


def test_a_device_missing_the_protocol_method_is_named():
    body = FIXED_SIMULATE.replace("def poll(self)", "def read(self)")
    problems = contracts.check({f"src/{PKG}/simulate.py": body}, PKG)
    assert any("has no poll()" in p.message for p in problems)


def test_the_starter_and_real_experiment_shapes_raise_nothing(tmp_path):
    root = scaffold(PKG, tmp_path / "ref")
    files = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert contracts.check(files, PKG) == []
    assert contracts.check(experiment()) == []


def test_imports_between_draft_files_must_resolve():
    files = {
        f"src/{PKG}/phases.py": "KEY_START = 'space'\n\ndef awaiting_keys(ctx):\n    return ()\n",
        f"src/{PKG}/task.py": "from blink_demo.phases import KEY_START, KEY_STOP\n"
        "from .stimuli import Word\n" + GOOD_TASK,
    }
    found = [str(p) for p in contracts.check(files, PKG)]
    assert any(
        "imports KEY_STOP from blink_demo.phases, which does not define it" in f for f in found
    )
    assert any(
        "imports Word from blink_demo.stimuli, a module the draft does not have" in f for f in found
    )


def test_alhazen_names_are_checked_against_the_installed_alhazen():
    body = "from alhazen.devices.response import ResponseSample, KeyboardSample\n"
    found = [str(p) for p in contracts.check({"src/x/a.py": body}, "x")]
    assert found == [
        "src/x/a.py:1: imports KeyboardSample from alhazen.devices.response, "
        "which alhazen does not define"
    ]


def test_guarded_optional_imports_are_not_problems():
    body = "try:\n    from alhazen import Tone\nexcept ImportError:\n    Tone = None\n"
    assert contracts.check({"src/x/a.py": body}, "x") == []


def test_overriding_a_task_method_with_other_arguments_is_named():
    body = (
        "from alhazen import Task\n\n\nclass T(Task):\n"
        "    def simulation(self):\n        return None\n\n"
        "    def score(self, record, extra=None):\n        return record\n"
    )
    found = [str(p) for p in contracts.check({"src/x/task.py": body}, "x")]
    assert len(found) == 1 and "T.simulation() overrides Task.simulation(self, seed" in found[0]


def test_parse_errors_and_invented_sections_are_reported_per_file():
    files = {
        "src/x/a.py": "def broken(:\n",
        "src/x/b.py": 'from alhazen import section\nS = section("stream")\n',
    }
    found = [str(p) for p in contracts.check(files, "x")]
    assert found[0].startswith("src/x/a.py:1: is not valid Python")
    assert "uses parameter section 'stream'" in found[1]


# ---------------------------------------------------------------- the review in a draft
class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Provider:
    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, provider_id, key, model, system, messages, *, max_tokens, timeout, opener):
        call = {"system": system, "text": messages[-1].text, "max_tokens": max_tokens}
        self.calls.append(call)
        return self.steps.pop(0)(call)


def reply(body: Any, stop: str = "stop") -> Reply:
    return Reply(json.dumps(body), "gpt-5", stop, input_tokens=100, output_tokens=50)


def asked(call: dict[str, Any]) -> list[str]:
    found = re.search(r"Write now, each in full: (.+?)\. Answer", call["text"])
    assert found, "not a batch request"
    return found.group(1).split(", ")


def plan(*paths: str):
    body = {"summary": "A plan.", "files": [{"path": p, "purpose": f"holds {p}"} for p in paths]}
    return lambda call: reply(body)


def write(bodies: dict[str, str]):
    return lambda call: reply({"files": {p: bodies.get(p, f"# {p}\n") for p in asked(call)}})


def repair(bodies: dict[str, str], note: str = "fixed"):
    def step(call):
        assert "Repair " in call["text"] and "What failed" in call["text"], "not a repair"
        return reply({"files": bodies, "note": note})

    return step


class FakeChecker:
    """Stands in for the sandbox: returns scripted reports and records what it was given."""

    def __init__(self, *reports: Report) -> None:
        self.reports = list(reports)
        self.runs: list[dict[str, Any]] = []
        self.total_seconds = isolated.TOTAL_SECONDS

    def run(self, files, *, task=None, parameter_files=(), total_seconds=None):
        self.runs.append({"files": dict(files), "task": task, "params": list(parameter_files)})
        return self.reports.pop(0)


def failing(name: str, tail: str) -> Report:
    return Report(True, "fake", steps=[Step(name, False, 1.0, 1, False, tail)])


def passing() -> Report:
    return Report(True, "fake", steps=[Step("tests (pytest)", True, 1.0, 0, False, "3 passed")])


@pytest.fixture()
def env(monkeypatch):
    service = Shelf()
    service.add("lab", "dots", experiment())

    def make(checker: Any = None) -> Bench:
        return Bench(service, clock=Clock(), checker=checker, checker_reason="no sandbox")

    def use(*steps: Any) -> Provider:
        fake = Provider(*steps)
        monkeypatch.setattr(providers, "complete", fake)
        return fake

    return make, service, use


def test_a_static_problem_is_repaired_before_the_draft_is_saved(env):
    make, service, use = env
    fake = use(plan(*REQUIRED), write({}), repair({TASK: GOOD_TASK}))
    made = make().new_experiment(ME, TITLE, "demo")
    repair_text = fake.calls[-1]["text"]
    assert "run.py:" in repair_text and "imports BlinkDemoTask from blink_demo.task" in repair_text
    checks = made["checks"]
    assert checks["repairs"] == 1 and checks["static"] == "passed"
    assert checks["execution"] == {"ran": False, "ok": False, "reason": "no sandbox", "steps": []}
    assert "after 1 repair" in checks["line"] and "not evidence" in checks["scope"]
    assert service.files(made["id"])[TASK] == GOOD_TASK.encode()
    assert "execution checks not run: no sandbox" in checks["line"]


def test_problems_left_after_the_last_repair_save_nothing(env):
    make, service, use = env
    still = repair({TASK: "x = 1\n"})
    use(plan(*REQUIRED), write({}), still, still)
    with pytest.raises(
        InvalidRequest, match="still fails its checks after 2 repairs.*No experiment"
    ):
        make().new_experiment(ME, TITLE, "demo")
    assert service.forks(ME) == {}


def test_a_failing_sandbox_run_goes_back_with_its_output_and_the_fix_is_rechecked(env):
    make, service, use = env
    checker = FakeChecker(
        failing("tests (pytest)", "E   assert 6.667000000000002 <= 6.666667666666667\n1 failed"),
        passing(),
    )
    fake = use(
        plan(*REQUIRED, "configs/task-demo.yaml"),
        write({TASK: GOOD_TASK}),
        write({TASK: GOOD_TASK}),
        repair({"tests/test_task.py": "def test_x():\n    assert True\n"}),
    )
    made = make(checker).new_experiment(ME, TITLE, "demo")
    assert "assert 6.667000000000002" in fake.calls[-1]["text"]
    assert checker.runs[0]["task"] == "blink-demo"
    assert checker.runs[0]["params"] == ["configs/task.yaml", "configs/task-demo.yaml"]
    assert made["checks"]["execution"]["ok"] is True and made["checks"]["repairs"] == 1
    assert made["checks"]["line"].startswith("Checks passed: tests (pytest)")
    assert made["id"] in service.forks(ME)


def test_a_repair_cut_off_at_the_output_limit_saves_nothing(env):
    make, service, use = env
    cut = lambda call: reply({"files": {TASK: GOOD_TASK}}, stop="max_tokens")  # noqa: E731
    use(plan(*REQUIRED), write({}), cut)
    with pytest.raises(InvalidRequest, match="repair was cut off.*No experiment was saved"):
        make().new_experiment(ME, TITLE, "demo")
    assert service.forks(ME) == {}


def test_a_repair_may_not_touch_starter_files_or_attached_originals(env):
    make, service, use = env
    use(plan(*REQUIRED), write({}), repair({"run.py": "print('x')\n"}))
    with pytest.raises(InvalidRequest, match="part of the alhazen starter"):
        make().new_experiment(ME, TITLE, "demo")
    assert service.forks(ME) == {}


def test_a_fork_does_not_blame_the_change_for_what_the_listing_already_fails(env):
    make, service, use = env
    checker = FakeChecker(
        failing("tests (pytest)", "no module named scipy"),
        failing("tests (pytest)", "no module named scipy"),
    )
    use(plan("README.md"), write({"README.md": "# Changed\n"}))
    made = make(checker).fork_experiment(ME, "lab", "dots", "Say what changed")
    assert len(checker.runs) == 2  # the change, then the listing as it was
    assert made["checks"]["inherited"] == ["tests (pytest)"]
    assert made["checks"]["line"] == (
        "No new failures: tests (pytest) fails only as the listing's own files already did"
    )
    assert made["id"] in service.forks(ME)


def test_a_fork_is_blamed_for_new_failing_tests_even_where_the_listing_fails(env):
    make, _, use = env

    def tests(*ids: str) -> Report:
        step = Step("tests (pytest)", False, 1.0, 1, False, "failed", failed_tests=ids)
        return Report(True, "fake", steps=[step])

    checker = FakeChecker(
        tests("tests.test_notebook::collect", "tests.test_task::test_new"),
        tests("tests.test_notebook::collect"),
        tests("tests.test_notebook::collect"),
    )
    fake = use(plan("README.md"), write({}), repair({"README.md": "# Fixed\n"}))
    made = make(checker).fork_experiment(ME, "lab", "dots", "Say what changed")
    text = fake.calls[-1]["text"]
    assert "Failing now but not in the listing as it was" in text
    assert "tests.test_task::test_new" in text and made["checks"]["repairs"] == 1
    assert made["checks"]["inherited"] == ["tests (pytest)"]


def test_failed_test_ids_are_read_from_pytest_s_report():
    files = tiny_project("def test_ok():\n    pass\n\n\ndef test_bad():\n    assert False\n", "")
    report = Checker(plain, "none (test)").run(files)
    assert report.steps[0].failed_tests == ("tests.test_ok::test_bad",)


def test_a_fork_change_that_breaks_a_passing_listing_is_repaired(env):
    make, _, use = env
    checker = FakeChecker(failing("tests (pytest)", "1 failed"), passing(), passing())
    fake = use(plan("README.md"), write({}), repair({"README.md": "# Fixed\n"}))
    made = make(checker).fork_experiment(ME, "lab", "dots", "Say what changed")
    assert "1 failed" in fake.calls[-1]["text"] and made["checks"]["repairs"] == 1


def test_repairs_count_against_the_draft_limits(env, monkeypatch):
    make, service, use = env
    monkeypatch.setattr(drafts, "MAX_REQUESTS", 2)
    use(plan(*REQUIRED), write({}))
    with pytest.raises(InvalidRequest, match="more than 2 requests"):
        make().new_experiment(ME, TITLE, "demo")
    assert service.forks(ME) == {}


def test_the_repair_prompt_states_how_alhazen_calls_a_response_device():
    from alhazen.agent import prompts

    text = prompts.repair_prompt("new")
    assert "poll(self)" in text and "on_event(self, event)" in text
    assert "Do not weaken or delete a test" in text
    assert "includes that rounding" in prompts.batch_prompt("new")


# ---------------------------------------------------------------- the sandboxed runner
def plain(argv, work):  # test-only: no sandbox, for code written in this file
    return list(argv)


def tiny_project(test_body: str, run_body: str) -> dict[str, bytes]:
    return {
        "pyproject.toml": b"[tool.pytest.ini_options]\npythonpath = ['src']\n",
        "tests/test_ok.py": test_body.encode(),
        "run.py": run_body.encode(),
    }


def test_the_runner_reports_each_step_and_never_passes_the_servers_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-never-there")
    files = tiny_project(
        "import os\n\ndef test_env():\n    assert 'ANTHROPIC_API_KEY' not in os.environ\n"
        "    assert os.path.basename(os.environ['HOME']) == 'home'\n",
        "import sys\nprint('simulated', sys.argv[1:4])\nraise SystemExit(3)\n",
    )
    report = Checker(plain, "none (test)").run(files, task="t", parameter_files=["configs/x.yaml"])
    assert [s.name for s in report.steps] == [
        "tests (pytest)",
        "simulated session (default parameters)",
    ]
    assert report.steps[0].ok and not report.steps[1].ok and report.steps[1].exit == 3
    assert "simulated ['--task', 't', '--mode']" in report.steps[1].tail
    assert report.line() == "Checks failed: simulated session (default parameters)"
    assert "sk-never-there" not in json.dumps(report.as_dict())


# Where a fake run.py finds the folder its session records into: beside the rig file.
RECORDS = (
    "import sys\nRECORDS = pathlib.Path(sys.argv[sys.argv.index('--rig') + 1]).parent / 'records'\n"
)


def test_a_long_simulated_session_that_records_trials_passes_as_stopped():
    run = (
        "import pathlib, time\n"
        + RECORDS
        + "d = (RECORDS / 'data-rehearsal/sub-sim'); d.mkdir(parents=True)\n"
        "(d / 'x_trials.csv').write_text('trial,outcome\\n0,DONE\\n1,DONE\\n')\n"
        "print('two trials', flush=True)\ntime.sleep(60)\n"
    )
    report = Checker(plain, "none (test)", simulate_seconds=3).run(tiny_project("", run), task="t")
    step = report.steps[-1]
    assert step.ok and step.timed_out and "after 2 completed trials, without an error" in step.tail


def test_trials_logged_by_a_running_session_count_as_progress():
    run = (
        "import pathlib, time\n"
        + RECORDS
        + "d = (RECORDS / 'data-rehearsal/v0.1.0/sub-sim/ses-001/run-01')\n"
        "d.mkdir(parents=True)\n"
        "(d / 'session.log').write_text(''.join(\n"
        "    f'2026-11-02 INFO alhazen.session.runner: trial {i} attempt 1: CORRECT\\n'\n"
        "    f'2026-11-02 WARNING alhazen.session.runner: trial {i} attempt 1: a detail\\n'\n"
        "    for i in range(1, 4)))\n"
        "time.sleep(60)\n"
    )
    report = Checker(plain, "none (test)", simulate_seconds=3).run(tiny_project("", run), task="t")
    assert report.steps[-1].ok and "after 3 completed trials" in report.steps[-1].tail


def test_a_session_whose_every_attempt_is_cut_short_fails_with_the_reason():
    line = (
        "2026-11-02 INFO alhazen.session.runner: trial {i} attempt 1: ABORTED — not completed, "
        "condition re-served (tracker_stopped)"
    )
    run = (
        "import pathlib, time\n" + RECORDS + "d = (RECORDS / 'data-rehearsal/run-01')\n"
        "d.mkdir(parents=True)\n"
        f"(d / 'session.log').write_text(chr(10).join({line!r}.format(i=i) for i in range(50)))\n"
        "time.sleep(60)\n"
    )
    report = Checker(plain, "none (test)", simulate_seconds=3).run(tiny_project("", run), task="t")
    step = report.steps[-1]
    assert not step.ok
    assert (
        "no trial was completed before the time limit: 50 attempts were not completed" in step.tail
    )
    assert "tracker_stopped x50" in step.tail


def test_the_prompt_says_a_keyboard_task_passes_no_tracker():
    from alhazen.agent import prompts

    assert "leaves `tracker` out (None)" in prompts.device_facts()


def test_a_simulated_session_that_records_nothing_in_time_fails():
    run = "import time\nprint('waiting', flush=True)\ntime.sleep(60)\n"
    report = Checker(plain, "none (test)", simulate_seconds=3).run(tiny_project("", run), task="t")
    step = report.steps[-1]
    assert not step.ok and "no trial was completed before the time limit" in step.tail
    assert "waiting" in step.tail  # unbuffered: the output before the limit is kept


def test_a_step_that_runs_too_long_is_killed():
    files = tiny_project("import time\n\ndef test_slow():\n    time.sleep(60)\n", "")
    report = Checker(plain, "none (test)", step_seconds=2).run(files)
    assert report.steps[0].timed_out and not report.ok and report.steps[0].seconds < 30


def test_a_sandbox_that_leaks_the_store_fails_its_self_test(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    (store / "ai.sqlite3").write_text("sealed")
    why = Checker(plain, "none (test)").self_test([str(store)])
    # Without a sandbox the first property to fail is the write outside the check folder.
    assert why.startswith("a write outside the check folder succeeded")


def test_a_sandbox_failing_its_self_test_is_never_used(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(isolated.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(Checker, "self_test", lambda self, protect=(): "the network is reachable")
    checker, reason = Checker.detect()
    assert checker is None and "failed its self-test" in reason
    assert "bubblewrap: the network is reachable" in reason


def test_without_a_sandbox_nothing_is_executed(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    checker, reason = Checker.detect()
    assert checker is None and "no process sandbox" in reason


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bubblewrap is Linux only")
def test_the_bubblewrap_command_binds_only_what_a_check_needs(tmp_path, monkeypatch):
    store = tmp_path / "store"
    (store / "site").mkdir(parents=True)
    packages = tmp_path / "python" / "site-packages"
    packages.mkdir(parents=True)
    monkeypatch.setattr(isolated, "_keep_paths", lambda: [str(packages), str(store / "site")])
    work = tmp_path / "work"
    cmd = isolated._bwrap([str(store)])(["python", "-V"], work)
    joined = " ".join(cmd)
    assert cmd[0] == "bwrap" and "--unshare-all" in cmd and "--ro-bind / /" not in joined
    bound = [cmd[i + 1] for i, word in enumerate(cmd) if word in ("--ro-bind", "--bind")]
    allowed = (*isolated._SYSTEM_DIRS, *isolated._SYSTEM_FILES, str(packages), str(work))
    assert sorted(bound) == sorted(p for p in allowed if os.path.exists(p) or p == str(work))
    # Only the check folder is writable, and a protected folder is never bound.
    assert [cmd[i + 1] for i, word in enumerate(cmd) if word == "--bind"] == [str(work)]
    assert str(store) not in joined and os.path.expanduser("~") not in bound
    assert cmd[-3:] == ["--", "python", "-V"] and "--remount-ro / " in joined


def test_there_is_no_fallback_sandbox(monkeypatch):
    # A host with user namespaces but no bubblewrap executes nothing.
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        isolated.shutil, "which", lambda name: None if name == "bwrap" else f"/usr/bin/{name}"
    )
    monkeypatch.setattr(Checker, "self_test", lambda self, protect=(): "")
    checker, reason = Checker.detect()
    assert checker is None and "bubblewrap is needed" in reason
    assert not hasattr(isolated, "_unshare")


def _sandbox_available() -> bool:
    checker, _ = Checker.detect()
    return checker is not None


@pytest.mark.skipif(not _sandbox_available(), reason="no process sandbox on this host")
def test_in_the_real_sandbox_the_store_is_hidden_and_the_network_is_gone(tmp_path):
    store = tmp_path / "secret-store"
    store.mkdir()
    (store / "key").write_text("sealed")
    checker, why = Checker.detect(protect=[store])
    assert checker is not None, why
    probe = (
        "import os, socket\n\n"
        f"def test_isolated():\n    assert not os.path.exists({str(store / 'key')!r})\n"
        "    s = socket.socket()\n    s.settimeout(3)\n"
        "    assert s.connect_ex(('1.1.1.1', 80)) != 0\n"
    )
    report = checker.run(tiny_project(probe, ""))
    assert report.ok, report.failures()


def test_the_self_test_allows_what_the_sandbox_keeps_in_the_home_directory(monkeypatch, tmp_path):
    # This process's import path can hold a directory under the home that a fresh
    # interpreter's does not (PsychoPy adds ~/.psychopy3/packages once imported); the
    # sandbox binds it back read only, and the probe must not call it a leak.
    from alhazen.agent import isolated

    home = os.path.realpath(os.path.expanduser("~"))
    monkeypatch.setattr(
        isolated, "_keep_paths", lambda: [os.path.join(home, ".psychopy3", "packages")]
    )
    seen = {}

    class Probe(isolated.Checker):
        def _step(self, name, argv, work, deadline):  # type: ignore[override]
            seen["probe"] = argv[-1]
            return isolated.Step(name, True, 0.0, 0, False, "sandbox ok")

    checker = Probe(lambda argv, work: list(argv), "test")
    assert checker.self_test([]) == ""
    # The probe holds the path as a Python literal (backslashes doubled on Windows).
    assert repr(os.path.join(home, ".psychopy3", "packages"))[1:-1] in seen["probe"]


@pytest.mark.skipif(not _sandbox_available(), reason="no process sandbox on this host")
def test_in_the_real_sandbox_only_the_check_folder_can_be_written_or_read():
    import tempfile
    from pathlib import Path

    checker, why = Checker.detect()
    assert checker is not None, why
    # Not under the home directory and not under /tmp: where a data disk would be.
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="alhazen-outside-") as outside:
        os.chmod(outside, 0o777)
        Path(outside, "records.csv").write_text("subject,answer\n")
        probe = (
            "import os, pathlib, pytest\n\n"
            f"OUTSIDE = pathlib.Path({outside!r})\n\n"
            "def test_nothing_outside_is_readable():\n"
            "    assert not OUTSIDE.exists() and not os.path.isdir('/var')\n\n"
            "def test_nothing_outside_is_writable():\n"
            "    for name in (str(OUTSIDE), '/', '/usr', '/var/tmp'):\n"
            "        folder = pathlib.Path(name)\n"
            "        with pytest.raises(OSError):\n"
            "            folder.mkdir(parents=True, exist_ok=True)\n"
            "            (folder / 'written.txt').write_text('x')\n\n"
            "def test_the_check_folder_is_writable():\n"
            "    pathlib.Path('made-here.txt').write_text('x')\n"
            "    pathlib.Path(os.environ['TMPDIR'], 'made-here.txt').write_text('x')\n"
        )
        report = checker.run(tiny_project(probe, ""))
        assert report.ok, report.failures()
        assert sorted(os.listdir(outside)) == ["records.csv"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bubblewrap is Linux only")
def test_links_on_the_way_to_the_interpreter_are_made_in_the_sandbox(tmp_path, monkeypatch):
    # A virtual environment whose python is a link through a linked folder beside the
    # real installation: the links outside what is bound are recreated, not followed.
    real = tmp_path / "pythons" / "cpython-3.11.9" / "bin"
    real.mkdir(parents=True)
    (real / "python3.11").write_text("")
    (tmp_path / "pythons" / "cpython-3.11").symlink_to(tmp_path / "pythons" / "cpython-3.11.9")
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(tmp_path / "pythons" / "cpython-3.11" / "bin" / "python3.11")
    bound = [str(tmp_path / "venv"), str(tmp_path / "pythons" / "cpython-3.11.9")]
    assert isolated._links(str(venv / "python"), bound) == [
        (str(tmp_path / "pythons" / "cpython-3.11.9"), str(tmp_path / "pythons" / "cpython-3.11"))
    ]
    monkeypatch.setattr(isolated, "_keep_paths", lambda: bound)
    monkeypatch.setattr(sys, "executable", str(venv / "python"))
    cmd = isolated._bwrap([])(["python"], tmp_path / "work")
    at = cmd.index("--symlink")
    assert cmd[at + 2] == str(tmp_path / "pythons" / "cpython-3.11")
