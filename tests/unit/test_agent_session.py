"""The completed simulated session of a new experiment (agent.sessions, the ``session``
step of agent.isolated, drafts._review).

The provider is scripted: every "model" answer is written in this file, and no request
leaves the process. The sessions are real: alhazen's own runner executes the tilt task
below, headless on a simulated rig, and the trial records it writes are what is compared.
The runner is called without a sandbox (``plain``), as the other runner tests do, because
the only code it executes is written here; one test repeats the passing case inside the
host's real sandbox where there is one.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from tests.unit.agent_support import ME, Bench, Shelf
from tests.unit.test_agent_review import Clock, Provider, repair, reply, write

from alhazen.agent import drafts, providers, sessions
from alhazen.agent.isolated import Checker
from alhazen.platform_client.errors import InvalidRequest

TITLE = "Tilt task"
TASK = "src/tilt_task/task.py"
REQUIRED = ("configs/task.yaml", TASK, "tests/test_task.py")
BRIEF = (
    "A two-choice tilt task with -10 and +10 degree gratings, left and right keys "
    "respectively, four trials of each in shuffled order. A scripted observer answers by "
    "that mapping."
)

# What the request fixes, as the plan states it before anything is written or run.
SESSION = {
    "condition_column": "tilt_deg",
    "response_column": "response_key",
    "conditions": [
        {"value": -10, "trials": 4, "response": "left"},
        {"value": 10, "trials": 4, "response": "right"},
    ],
}
EXPECTED = sessions.parse(SESSION)
assert EXPECTED is not None

TASK_YAML = """response_timeout: {ms: 30000}
iti: {ms: 50}
paradigm:
  kind: sequence
  n_per_condition: 4
  shuffle: true
"""

TEST_TASK = """from tilt_task.task import KEY_FOR_TILT, TILTS_DEG


def test_the_requested_tilts_and_keys():
    assert TILTS_DEG == (-10.0, 10.0)
    assert KEY_FOR_TILT == {-10.0: "left", 10.0: "right"}
"""


def task_py(
    *,
    observer: str = "KEY_FOR_TILT",
    served: str = "TILTS_DEG",
    answers: str = "None",
) -> str:
    """The tilt task. ``observer`` is the mapping the scripted observer presses by,
    ``served`` the tilts the task serves and ``answers`` how many trials the observer
    answers before it goes silent: the three places a fault is put."""
    return f'''"""A two-choice tilt task: -10 or +10 degrees, answered left or right."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from alhazen import Condition, Duration, Model, Task, TrialPlan, TrialSetup, outcomes
from alhazen.core.events import EventSchema
from alhazen.devices.response import ResponseSample
from alhazen.paradigms.config import SchedulerConfig
from alhazen.stimuli.base import NullStimulus
from alhazen.task import phases

TILTS_DEG = (-10.0, 10.0)
KEY_FOR_TILT = {{-10.0: "left", 10.0: "right"}}
SWAPPED = {{-10.0: "right", 10.0: "left"}}
ONLY_LEFT_TILT = (-10.0,)
ANSWER_ON_POLL = 2
ANSWERED_TRIALS = {answers}


class TiltTaskTaskParams(Model):
    response_timeout: Duration = Duration(ms=2000)
    iti: Duration = Duration(ms=200)
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=4)


class ScriptedObserver:
    def __init__(self) -> None:
        self._tilt: float | None = None
        self._polls_left: int | None = None
        self._trials = 0

    def on_event(self, event) -> None:
        if event.name == "TRIAL_START":
            self._tilt = float(event.payload["tilt_deg"])
            self._polls_left = None
            self._trials += 1
        elif event.name == "RESPONSE_CUE" and self._tilt is not None:
            if ANSWERED_TRIALS is None or self._trials <= ANSWERED_TRIALS:
                self._polls_left = ANSWER_ON_POLL

    def poll(self) -> ResponseSample:
        if self._polls_left is None or self._tilt is None:
            return ResponseSample()
        self._polls_left -= 1
        if self._polls_left > 0:
            return ResponseSample()
        self._polls_left = None
        return ResponseSample(keys=({observer}[self._tilt],))


class TiltTaskTask(Task):
    name = "tilt-task"
    events = EventSchema(("RESPONSE_CUE", "RESPONSE"))
    outcomes = outcomes(
        CORRECT=dict(completed=True, success=True),
        WRONG=dict(completed=True, success=False),
        NO_RESPONSE=dict(completed=False),
    )
    params_model = TiltTaskTaskParams

    @classmethod
    def default_params(cls) -> Path:
        return Path(__file__).resolve().parents[2] / "configs" / "task.yaml"

    def instructions(self) -> str | None:
        return "Press LEFT for a left tilt and RIGHT for a right tilt."

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        return [Condition({{"tilt_deg": tilt}}) for tilt in {served}]

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        params: TiltTaskTaskParams = self.params  # type: ignore[assignment]
        hz = setup.refresh_rate_hz
        tilt = float(setup.condition.params["tilt_deg"])
        keys = {{
            key: self.outcomes["CORRECT" if key == KEY_FOR_TILT[tilt] else "WRONG"]
            for key in ("left", "right")
        }}
        return TrialPlan(
            phases=[
                phases.ResponseWindow(
                    keys=keys,
                    timeout_s=params.response_timeout.seconds(hz),
                    on_timeout=self.outcomes["NO_RESPONSE"],
                    stimulus_keys=["grating"],
                ),
                phases.Blank(duration_s=params.iti.seconds(hz)),
            ],
            stimuli={{"grating": NullStimulus("grating")}},
            regions={{}},
            record={{"tilt_deg": tilt}},
        )

    def simulation(self, seed: int):
        from alhazen.modes.simulation import Simulation

        return Simulation(response=ScriptedObserver(), describe={{"observer": "scripted"}})
'''


GOOD = task_py()
WRONG_MAPPING = task_py(observer="SWAPPED")
MISSING_CONDITION = task_py(served="ONLY_LEFT_TILT")
ONE_TRIAL_THEN_SILENT = task_py(answers="1")
THREE_TRIALS_THEN_SILENT = task_py(answers="3")


def plain(argv, work):  # test-only: no sandbox, for code written in this file
    return list(argv)


# A session too long for a lowered limit: twenty trials per tilt, half a second apart.
LONG_YAML = TASK_YAML.replace("ms: 50}", "ms: 500}").replace(
    "n_per_condition: 4", "n_per_condition: 20"
)
LONG = {**SESSION, "conditions": [{**c, "trials": 20} for c in SESSION["conditions"]]}
LONG_EXPECTED = sessions.parse(LONG)
assert LONG_EXPECTED is not None
# The silent observer's attempts end after a second, so they are recorded as not completed.
SHORT_WINDOW_YAML = TASK_YAML.replace("ms: 30000}", "ms: 1000}")


def project(task: str, yaml: str = TASK_YAML) -> dict[str, bytes]:
    files = {p: t.encode() for p, t in drafts.starter(TITLE).files.items()}
    files.update(
        {TASK: task.encode(), "configs/task.yaml": yaml.encode()},
    )
    files["tests/test_task.py"] = TEST_TASK.encode()
    return files


def plan(session: Any = SESSION):
    body: dict[str, Any] = {
        "summary": "A two-choice tilt task with a scripted observer.",
        "files": [{"path": p, "purpose": f"holds {p}"} for p in REQUIRED],
    }
    if session is not None:
        body["session"] = session
    return lambda call: reply(body)


def files(task: str, yaml: str = TASK_YAML):
    return write({TASK: task, "configs/task.yaml": yaml, "tests/test_task.py": TEST_TASK})


def counts(session: dict[str, Any]) -> dict[str, tuple[int, dict[str, int]]]:
    return {c["value"]: (c["completed"], c["responses"]) for c in session["conditions"]}


@pytest.fixture()
def env(monkeypatch):
    service = Shelf()
    checker = Checker(plain, "none (test)")

    def use(*steps: Any) -> Provider:
        fake = Provider(*steps)
        monkeypatch.setattr(providers, "complete", fake)
        return fake

    return Bench(service, clock=Clock(), checker=checker), service, use


# ---------------------------------------------------------------- the expectation
def test_the_plan_s_session_is_read_once_into_a_fixed_expectation():
    assert EXPECTED.total == 8
    assert [(c.value, c.trials, c.response) for c in EXPECTED.conditions] == [
        ("-10", 4, "left"),
        ("10", 4, "right"),
    ]
    assert sessions.parse(None) is None
    assert sessions.canon("-10.0") == sessions.canon(-10) == "-10"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"conditions": []}, "lists no conditions"),
        ({"condition_column": "tilt deg"}, "not a trial-record column name"),
        ({"conditions": [{"value": 1, "trials": 0}]}, "1 to 50 are checked"),
        ({"conditions": [{"value": 1, "trials": 2}, {"value": 1.0, "trials": 2}]}, "twice"),
        ({"conditions": [{"value": i, "trials": 50} for i in range(3)]}, "at most 120"),
    ],
)
def test_an_unusable_session_is_refused_by_name(change, message):
    with pytest.raises(ValueError, match=message):
        sessions.parse({**SESSION, **change})


def rows(*trials: tuple[float, str, bool]) -> list[dict[str, Any]]:
    return [{"tilt_deg": t, "response_key": k, "completed": str(done)} for t, k, done in trials]


def test_records_are_compared_by_condition_and_response():
    good = rows(*[(-10.0, "left", True)] * 4, *[(10.0, "right", True)] * 4)
    result = sessions.compare(EXPECTED, good, "trials file", finished=True)
    assert result.ok and result.completed == 8 and result.mismatches == ()
    # A model saying the session passed changes nothing: only records and the exit count.
    assert not sessions.compare(EXPECTED, [], "no trial records", finished=True).ok
    # Attempts that were not completed are not trials.
    short = [*good[:7], *rows((10.0, "right", False))]
    result = sessions.compare(EXPECTED, short, "trials file", finished=True)
    assert not result.ok and result.not_completed == 1
    assert "tilt_deg=10: 3 completed trials, expected 4" in result.mismatches
    # A condition nobody asked for is a mismatch even when the expected ones are complete.
    extra = sessions.compare(
        EXPECTED, [*good, *rows((0.0, "left", True))], "trials file", finished=True
    )
    assert any("tilt_deg=0: 1 completed trials of a condition" in m for m in extra.mismatches)


def test_a_response_left_unstated_is_reported_and_not_checked():
    loose = sessions.parse(
        {"condition_column": "tilt_deg", "conditions": [{"value": -10, "trials": 2}]}
    )
    assert loose is not None and loose.response_column == "response_key"
    result = sessions.compare(
        loose, rows((-10.0, "left", True), (-10.0, "right", True)), "trials file", finished=True
    )
    assert result.ok and "(not checked)" in result.table() and "left x1, right x1" in result.line()


# ---------------------------------------------------------------- real sessions
def test_the_tilt_task_completes_eight_trials_with_the_mapped_responses():
    report = Checker(plain, "none (test)").run(
        project(GOOD), task="tilt-task", parameter_files=["configs/task.yaml"], session=EXPECTED
    )
    assert [s.name for s in report.steps] == [
        "tests (pytest)",
        "completed session (configs/task.yaml)",
    ]
    step = report.steps[1]
    assert report.ok and step.exit == 0 and not step.timed_out, step.tail
    assert step.session["status"] == "completed" and step.session["records"] == "trials file"
    assert counts(step.session) == {"-10": (4, {"left": 4}), "10": (4, {"right": 4})}
    assert step.session["table"].splitlines()[2:] == [
        "| -10 | 4 | 4 | left | left x4 |",
        "| 10 | 4 | 4 | right | right x4 |",
    ]
    assert "tilt_deg" in step.evidence["trials"] and "TRIAL_START" in step.evidence["events"]
    assert "session" in report.as_dict()["steps"][1]


def test_a_timeout_after_one_trial_is_incomplete_under_the_long_response_window():
    # The second trial waits 30 s for an answer that never comes: nothing is recorded as
    # not completed, and the one completed trial matched. It is a stall, not a long session.
    whole = (
        Checker(plain, "none (test)", total_seconds=14)
        .run(project(ONE_TRIAL_THEN_SILENT), task="tilt-task", session=EXPECTED)
        .steps[-1]
    )
    assert whole.name == "completed session (default parameters)"
    assert whole.timed_out and not whole.ok
    found = whole.session
    assert found["status"] == "mismatch" and "secondsPerTrial" not in found
    assert found["completed"] == 1 and found["notCompleted"] == 0
    assert found["mismatches"][0] == (
        "the session was stopped at its time limit after 1 of 8 completed trials: incomplete"
    )
    assert re.fullmatch(
        r"no trial finished in the last \d+ s before the time limit", found["mismatches"][1]
    )


def test_a_session_that_stalls_after_three_correct_trials_is_a_mismatch_not_too_long():
    # Eight such trials fit the limit many times over; the fourth never ends.
    report = Checker(plain, "none (test)", total_seconds=14).run(
        project(THREE_TRIALS_THEN_SILENT), task="tilt-task", session=EXPECTED
    )
    whole = report.steps[-1]
    assert whole.timed_out and not whole.ok and not report.ok
    found = whole.session
    assert found["status"] == "mismatch" and found["completed"] == 3
    assert found["notCompleted"] == 0
    for row in found["conditions"]:  # nothing recorded is wrong: only the stall is
        assert set(row["responses"]) <= {row["expectedResponse"]}
    assert re.fullmatch(
        r"no trial finished in the last \d+ s before the time limit "
        r"\(trials took about 0\.\d s each\)",
        found["mismatches"][1],
    )


def test_a_timeout_after_one_trial_is_incomplete_though_the_crash_check_passes_it():
    draft = project(ONE_TRIAL_THEN_SILENT, SHORT_WINDOW_YAML)
    whole = (
        Checker(plain, "none (test)", total_seconds=14)
        .run(draft, task="tilt-task", session=EXPECTED)
        .steps[-1]
    )
    assert whole.name == "completed session (default parameters)"
    assert whole.timed_out and not whole.ok
    assert whole.session["completed"] == 1 and whole.session["status"] == "mismatch"
    assert whole.session["notCompleted"] >= 1  # the fault: attempts nobody answered
    assert whole.session["records"] == "session journal (no trials file was written)"
    assert (
        "the session was stopped at its time limit after 1 of 8 completed trials: incomplete"
        in whole.session["mismatches"]
    )
    # The crash check is unchanged: the same draft, without an expectation, still passes it
    # as stopped at its own limit after one completed trial.
    crash = Checker(plain, "none (test)", simulate_seconds=6).run(draft, task="tilt-task")
    crash = crash.steps[-1]
    assert crash.name == "simulated session (default parameters)" and crash.session is None
    assert crash.ok and crash.timed_out
    assert "after 1 completed trial" in crash.tail and "without an error" in crash.tail


def test_the_completed_session_has_the_check_s_remaining_time_not_the_crash_limit():
    # A crash-check limit far below the session's length does not stop the whole session.
    checker = Checker(plain, "none (test)", simulate_seconds=1)
    step = checker.run(project(GOOD), task="tilt-task", session=EXPECTED).steps[-1]
    assert step.ok and not step.timed_out and step.seconds > 1
    assert step.session["status"] == "completed"


def test_a_correct_session_longer_than_the_limit_is_too_long_and_not_a_mismatch():
    checker = Checker(plain, "none (test)", total_seconds=14)
    report = checker.run(project(GOOD, LONG_YAML), task="tilt-task", session=LONG_EXPECTED)
    step = report.steps[-1]
    assert step.name == "session too long to check (default parameters)"
    assert step.timed_out and step.ok and report.ok  # nothing for a repair to fix
    found = step.session
    assert found["status"] == "too_long" and not found["ok"] and found["mismatches"] == []
    assert 0 < found["completed"] < 40 and found["notCompleted"] == 0
    assert found["secondsPerTrial"] > 0.5
    assert found["projectedSeconds"] > found["limitSeconds"]
    assert found["reason"].startswith(
        f"the session is longer than the check can run; {found['completed']} of 40 trials "
        "recorded and all matched so far"
    )
    for row in found["conditions"]:
        assert set(row["responses"]) <= {row["expectedResponse"]} and row["completed"] <= 20


def test_what_counts_as_a_fault_in_a_session_stopped_at_its_limit():
    def stopped(*trials: tuple[float, str, bool], ages=(4.0, 2.0, 0.5), seconds=6.0):
        return sessions.compare(
            EXPECTED,
            rows(*trials),
            "session journal",
            finished=False,
            timed_out=True,
            seconds=seconds,
            limit=6.0,
            ages=ages,
        )

    fine = stopped((-10.0, "left", True), (10.0, "right", True), (10.0, "right", True))
    assert fine.status == "too_long" and not fine.ok and fine.mismatches == ()
    assert fine.seconds_per_trial == 2.0
    assert (
        "3 of 8 trials recorded and all matched so far (2.0 s per trial, about 16 s"
        in fine.reason()
    )
    for faulty in (
        stopped(),  # nothing completed: nothing matched
        stopped((-10.0, "right", True)),  # a wrong response
        stopped((0.0, "left", True)),  # a condition nobody asked for
        stopped((-10.0, "left", True), (10.0, "right", False)),  # an attempt not completed
        stopped(*[(-10.0, "left", True)] * 5),  # more than the condition holds
    ):
        assert faulty.status == "mismatch" and not faulty.too_long
        assert "stopped at its time limit" in faulty.mismatches[0]
    # Nothing recorded is wrong, but the session was not simply long.
    three = ((-10.0, "left", True), (10.0, "right", True), (10.0, "right", True))
    for ages, seconds, line in (
        (
            (19.0, 17.0, 15.5),
            20.0,
            "no trial finished in the last 16 s before the time limit "
            "(trials took about 1.8 s each)",
        ),
        ((40.0, 30.0, 20.0), 50.0, None),  # 20 s after 10 s trials: still running them
        (
            (4.0, 2.0, 0.5),
            2.0,
            "at 0.7 s per trial the 8 trials should have taken about 5 s, "
            "within the limit of 6 s, but the session did not end",
        ),
        (
            None,
            6.0,
            "no time of the completed trials could be read from the session log, so "
            "it is not known whether the session was still running trials when it was stopped",
        ),
        (
            (2.0, 0.5),
            6.0,
            "no time of the completed trials could be read from the session "
            "log, so it is not known whether the session was still running trials when it was "
            "stopped",
        ),
    ):
        found = stopped(*three, ages=ages, seconds=seconds)
        if line is None:
            assert found.status == "too_long"
        else:
            assert found.status == "mismatch" and found.mismatches[1] == line
    # A session that ended by itself is never too long, whatever it is short of.
    ended = sessions.compare(EXPECTED, rows((-10.0, "left", True)), "trials file", finished=True)
    assert ended.status == "mismatch"


def _sandbox() -> Checker | None:
    return Checker.detect()[0]


@pytest.mark.skipif(_sandbox() is None, reason="no process sandbox on this host")
def test_the_same_session_passes_inside_the_host_s_sandbox():
    checker = _sandbox()
    assert checker is not None
    report = checker.run(project(GOOD), task="tilt-task", session=EXPECTED)
    step = report.steps[-1]
    assert step.ok, step.tail
    assert counts(step.session) == {"-10": (4, {"left": 4}), "10": (4, {"right": 4})}


# ---------------------------------------------------------------- the draft
def test_a_passing_draft_is_saved_with_its_expected_versus_completed_table(env):
    assistant, service, use = env
    fake = use(plan(), files(GOOD))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    assert len(fake.calls) == 2  # the plan and the files: no request claimed the pass
    session = made["checks"]["session"]
    assert session["status"] == "completed" and made["checks"]["repairs"] == 0
    assert session["expected"]["total"] == 8 and session["completed"] == 8
    assert counts(session) == {"-10": (4, {"left": 4}), "10": (4, {"right": 4})}
    assert "| -10 | 4 | 4 | left | left x4 |" in session["table"]
    assert "not what was shown on the screen" in session["scope"]
    assert session["assumptions"][0].startswith("the expectation was read from the plan")
    assert "Completed simulated session: 8 of 8 trials" in made["checks"]["line"]
    assert service.files(made["id"])[TASK] == GOOD.encode()


@pytest.mark.parametrize(
    ("fault", "before", "named"),
    [
        (
            WRONG_MAPPING,
            {"-10": (4, {"right": 4}), "10": (4, {"left": 4})},
            "| -10 | 4 | 4 | left | right x4 |",
        ),
        (
            MISSING_CONDITION,
            {"-10": (4, {"left": 4}), "10": (0, {})},
            "| 10 | 4 | 0 | right | none |",
        ),
    ],
    ids=["wrong mapping", "missing condition"],
)
def test_a_fault_only_the_trial_records_show_is_repaired_and_run_again(env, fault, before, named):
    assistant, service, use = env
    fake = use(plan(), files(fault), repair({TASK: GOOD}))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    # The faulty draft's process succeeded: its tests passed and the session exited 0. The
    # repair request exists only because of what the trial records held.
    request = fake.calls[-1]["text"]
    assert "the process exited 0" in request and named in request
    assert "never change it" in request and '"action": "inspect"' in request
    first, second = made["checks"]["rounds"]
    assert first["failed"] == ["completed session (configs/task.yaml)"]
    assert counts(first["session"]) == before and not first["session"]["ok"]
    # A fresh run of the repaired files, not the model's note, is what passed.
    assert second["failed"] == [] and second["session"]["ok"]
    assert counts(second["session"]) == {"-10": (4, {"left": 4}), "10": (4, {"right": 4})}
    assert made["checks"]["repairs"] == 1 and made["checks"]["session"]["status"] == "completed"
    assert made["id"] in service.forks(ME)


def test_two_unsuccessful_repairs_stop_with_the_mismatch_and_save_nothing(env):
    assistant, service, use = env
    same = repair({TASK: WRONG_MAPPING}, note="fixed, the session now passes")
    fake = use(plan(), files(WRONG_MAPPING), same, same)
    with pytest.raises(InvalidRequest) as stopped:
        assistant.new_experiment(ME, TITLE, BRIEF)
    message = str(stopped.value)
    assert "still fails its checks after 2 repairs" in message
    assert "tilt_deg=-10: 4 of 4 completed, response_key right x4 (expected left)" in message
    assert "No experiment was saved" in message
    assert len(fake.calls) == 4 and "Repair 2 of at most 2" in fake.calls[-1]["text"]
    assert service.forks(ME) == {}
    # The refusal carries the last session's comparison, so a caller can show the
    # unresolved mismatch as a table.
    assert counts(stopped.value.session) == {"-10": (4, {"right": 4}), "10": (4, {"left": 4})}
    assert stopped.value.session["status"] == "mismatch"
    assert len(stopped.value.session["mismatches"]) == 2


def test_a_repair_may_inspect_the_session_s_records_before_it_revises(env):
    assistant, service, use = env

    def inspect(call):
        return reply({"action": "inspect", "evidence": "trials"})

    fake = use(plan(), files(WRONG_MAPPING), inspect, repair({TASK: GOOD}))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    shown = fake.calls[-1]["text"]
    assert "Evidence you asked for (trials;" in shown
    assert "trial_index,attempt,tilt_deg,response_key,outcome,completed" in shown
    assert ",-10.0,right,WRONG,True" in shown
    assert made["checks"]["repairs"] == 1  # reading evidence is not a repair attempt
    outcomes = [a["outcome"] for a in made["generation"]["attempts"]]
    assert outcomes[-2:] == ["inspected", "repaired"]


def test_only_named_evidence_can_be_read_and_finish_never_passes(env):
    assistant, service, use = env
    use(plan(), files(WRONG_MAPPING), lambda call: reply({"action": "inspect", "evidence": "~"}))
    with pytest.raises(InvalidRequest, match="only trials, log, events can be read"):
        assistant.new_experiment(ME, TITLE, BRIEF)
    use(
        plan(),
        files(WRONG_MAPPING),
        lambda call: reply({"action": "finish", "reason": "the session is fine as it is"}),
    )
    with pytest.raises(InvalidRequest) as stopped:
        assistant.new_experiment(ME, TITLE, BRIEF)
    assert "stopped without repairing the draft (the session is fine as it is)" in str(
        stopped.value
    )
    assert "response_key right x4 (expected left)" in str(stopped.value)
    assert service.forks(ME) == {}


def test_a_correct_draft_too_long_to_check_is_saved_unconfirmed_without_a_repair(env):
    assistant, service, use = env
    assistant.checker = Checker(plain, "none (test)", total_seconds=14)
    fake = use(plan(LONG), files(GOOD, LONG_YAML))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    assert len(fake.calls) == 2  # the plan and the files: no repair was asked for
    checks = made["checks"]
    assert checks["repairs"] == 0 and checks["rounds"][0]["failed"] == []
    session = checks["session"]
    assert session["status"] == "too_long" and not session["ok"]
    assert "all matched so far" in session["reason"]
    # Saved like a draft whose session could not be run, and never called a pass.
    assert made["id"] in service.forks(ME)
    assert (
        "Completed session not confirmed: the session is longer than the check can run"
        in (checks["line"])
    )
    assert "session too long" not in checks["line"].split(". Completed session")[0]


def test_a_faulty_draft_under_the_same_timing_still_goes_to_repair(env):
    assistant, service, use = env
    assistant.checker = Checker(plain, "none (test)", total_seconds=14)
    fake = use(plan(LONG), files(WRONG_MAPPING, LONG_YAML), repair({TASK: GOOD}))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    assert len(fake.calls) == 3
    request = fake.calls[-1]["text"]
    assert "was stopped at its time limit" in request
    assert "recorded response_key other than left" in request
    first, second = made["checks"]["rounds"]
    assert first["session"]["status"] == "mismatch" and first["failed"]
    # The repaired draft is correct and still too long: unconfirmed, not passed.
    assert second["session"]["status"] == "too_long" and second["failed"] == []
    assert made["checks"]["repairs"] == 1
    assert made["checks"]["session"]["status"] == "too_long"


def test_a_draft_that_stalls_goes_to_repair_with_the_stall_named(env):
    assistant, service, use = env
    assistant.checker = Checker(plain, "none (test)", total_seconds=14)
    fake = use(plan(), files(THREE_TRIALS_THEN_SILENT), repair({TASK: GOOD}))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    assert len(fake.calls) == 3
    request = fake.calls[-1]["text"]
    assert "stopped at its time limit after 3 of 8 completed trials: incomplete" in request
    assert re.search(r"no trial finished in the last \d+ s before the time limit", request)
    first, second = made["checks"]["rounds"]
    assert first["session"]["status"] == "mismatch" and first["failed"]
    assert second["session"]["status"] == "completed"
    assert made["checks"]["session"]["ok"] and made["checks"]["repairs"] == 1


def test_trial_times_are_read_from_the_log_as_utc_and_another_zone_is_rejected(tmp_path):
    log = tmp_path / "data" / "session.log"
    log.parent.mkdir()
    line = "2026-12-13 21:01:{} INFO alhazen.session.runner: trial {} attempt 1: {}\n"
    log.write_text(
        "2026-12-13 21:01:50,000 INFO alhazen.session.runner: session started\n"
        + line.format("55,994", 1, "CORRECT")
        + line.format("56,500", 2, "ABORTED — not completed, condition re-served (no_response)")
        + line.format("57,494", 3, "INCORRECT")
    )
    import calendar

    stop = calendar.timegm((2026, 12, 13, 21, 2, 0, 0, 0, 0))
    ages = sessions.trial_ages(tmp_path, stop, 12.0)
    assert ages is not None and [round(a, 3) for a in ages] == [4.006, 2.506]
    # A log written in another zone puts its trials after the stop or before the session
    # began: rejected, not read as some other age. So is one older than the session.
    for offset in (3600, -8 * 3600, 5 * 3600 + 2700, 900, -900):
        assert sessions.trial_ages(tmp_path, stop + offset, 12.0) is None
    assert sessions.trial_ages(tmp_path, stop, 1.9) is None
    assert sessions.trial_ages(tmp_path, stop - 4.6, 12.0) is None  # 2.1 s after the stop
    late = sessions.trial_ages(tmp_path, stop - 3.0, 12.0)  # within the slack: age zero
    assert late is not None and [round(a, 3) for a in late] == [1.006, 0.0]
    assert sessions.trial_ages(tmp_path / "data" / "nothing", stop, 12.0) is None
    log.write_text("trial 1 attempt 1: CORRECT\n")
    assert sessions.trial_ages(tmp_path, stop, 12.0) is None


def test_the_check_runs_its_sessions_in_utc_whatever_the_server_s_zone(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    assert Checker(plain, "none (test)")._env(tmp_path)["TZ"] == "UTC"


def test_a_plan_without_a_session_says_so_and_keeps_the_crash_check(env):
    assistant, service, use = env
    use(plan(session=None), files(GOOD))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    steps = [s["name"] for s in made["checks"]["execution"]["steps"]]
    assert steps == ["tests (pytest)", "simulated session (configs/task.yaml)"]
    assert made["checks"]["session"]["status"] == "unsupported"
    assert "only the crash check ran" in made["checks"]["session"]["reason"]


def test_without_a_sandbox_the_session_is_reported_unavailable(env, tmp_path):
    assistant, service, use = env
    assistant.checker, assistant.checker_reason = None, "no sandbox"
    use(plan(), files(GOOD))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    session = made["checks"]["session"]
    assert session["status"] == "unavailable" and not session["ok"]
    assert session["reason"] == "the completed session was not run: no sandbox"
    assert "Completed session not run: no sandbox" in made["checks"]["line"]


def test_an_unusable_session_in_the_plan_is_asked_for_once_more(env):
    assistant, service, use = env
    fake = use(plan(session={**SESSION, "conditions": []}), plan(), files(GOOD))
    made = assistant.new_experiment(ME, TITLE, BRIEF)
    assert "not accepted: The plan's session lists no conditions" in fake.calls[1]["text"]
    assert made["checks"]["session"]["status"] == "completed"
