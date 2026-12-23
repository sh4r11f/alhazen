"""A session whose subject is the task's autopilot ends itself after 50
trials in a row that were not completed.

A simulated participant does the same thing on every trial. One whose gaze
never satisfies fixation ends every trial NO_FIXATION, each is served again,
and nobody is there to answer a pause, so the session used to run until it
was killed. It now stops, "stopped" in session.json with the reason, the
trials so far kept, and `alhazen run` exits non-zero. A session with a person
in the chair gets no limit from this.
"""

from __future__ import annotations

import csv
import json
import logging

import pytest
import yaml

from alhazen import (
    CircleRegion,
    Condition,
    Model,
    Task,
    TrialPlan,
    TrialSetup,
    build_session,
    outcomes,
)
from alhazen.config.models import DevicesConfig, DisplayConfig, RigConfig
from alhazen.core.events import EventSchema
from alhazen.core.trial import ABORTED, DROPPED_FRAMES, FAULT_TRACKER_STOPPED, PAUSED, Outcome
from alhazen.devices.eyetracker import GazeSample
from alhazen.devices.eyetracker.scripted import ScriptedTracker
from alhazen.modes import Mode
from alhazen.modes.session import build_mode_session
from alhazen.modes.simulation import SimulateChoice, Simulation
from alhazen.paradigms.config import SchedulerConfig
from alhazen.session.streaks import (
    AUTOPILOT_MAX_CONSECUTIVE_FAILURES,
    AutopilotStreak,
    StreakMonitor,
)
from alhazen.task import phases
from alhazen.testing import FakeClock
from support import MONITOR, RunForFrames

CORRECT = Outcome("CORRECT", completed=True, success=True)
NO_FIXATION = Outcome("NO_FIXATION", completed=False)
FIX_BREAK = Outcome("FIX_BREAK", completed=False)
NO_RESPONSE = Outcome("NO_RESPONSE", completed=False)


def test_the_limit_is_fifty():
    assert AUTOPILOT_MAX_CONSECUTIVE_FAILURES == 50


# ----------------------------------------------------------------------
# The count, fed outcomes directly
# ----------------------------------------------------------------------


def monitor(*, autopilot: bool = True, task_limit: int | None = None) -> StreakMonitor:
    return StreakMonitor(task_limit, None, autopilot=autopilot)


def count(m: StreakMonitor, outcome: Outcome = NO_FIXATION, fault: str | None = None):
    return m.count_autopilot_failure(outcome, fault=fault)


class TestTheCount:
    def test_the_fiftieth_in_a_row_is_reported_and_none_before_it(self):
        m = monitor()
        assert all(count(m) is None for _ in range(49))
        assert count(m) == AutopilotStreak(count=50, outcomes=(("NO_FIXATION", 50),))

    def test_a_completed_trial_ends_the_streak(self):
        m = monitor()
        for _ in range(49):
            count(m)
        assert count(m, CORRECT) is None
        assert all(count(m) is None for _ in range(49))
        assert count(m) is not None

    def test_a_dropped_frames_trial_ends_it_too(self):
        m = monitor()
        for _ in range(49):
            count(m)
        assert count(m, DROPPED_FRAMES) is None
        assert count(m) is None

    def test_paused_and_device_cut_trials_neither_count_nor_end_it(self):
        m = monitor()
        for _ in range(49):
            count(m)
        for _ in range(60):
            assert count(m, PAUSED) is None
            assert count(m, ABORTED, fault=FAULT_TRACKER_STOPPED) is None
        assert count(m) == AutopilotStreak(count=50, outcomes=(("NO_FIXATION", 50),))

    def test_the_tasks_own_limit_does_not_reset_it(self):
        # The task's streak is reported, and restarts, every 6; this one
        # counts through all of them.
        m = monitor(task_limit=6)
        pauses = 0
        for trial in range(1, 51):
            pauses += m.count_failure(NO_FIXATION, fault=None, display_failing=False) is not None
            assert (count(m) is not None) == (trial == 50)
        assert pauses == 8

    def test_a_person_is_never_counted(self):
        m = monitor(autopilot=False)
        assert all(count(m) is None for _ in range(500))


class TestTheMessage:
    def test_fixation_is_named_when_every_outcome_is_about_it(self):
        streak = AutopilotStreak(count=50, outcomes=(("NO_FIXATION", 50),))
        assert streak.message("MyTask") == (
            "Stopped: 50 trials in a row were not completed (50 NO_FIXATION). The simulated "
            "participant never did what the task waits for. Check the gaze that "
            "MyTask.simulation() returns against the fixation window."
        )

    def test_each_outcome_is_counted_most_frequent_first(self):
        m = monitor()
        for i in range(49):
            count(m, FIX_BREAK if i % 5 == 0 else NO_FIXATION)
        streak = count(m, FIX_BREAK)
        assert "(39 NO_FIXATION, 11 FIX_BREAK)" in streak.message("MyTask")
        assert "fixation window" in streak.message("MyTask")

    def test_no_cause_is_guessed_for_other_outcomes(self):
        m = monitor()
        for i in range(50):
            streak = count(m, NO_RESPONSE if i % 2 else NO_FIXATION)
        said = streak.message("MyTask")
        assert "(25 NO_FIXATION, 25 NO_RESPONSE)" in said
        assert "fixation window" not in said and "gaze" not in said
        assert said.endswith("Check what MyTask.simulation() returns against these outcomes.")


# ----------------------------------------------------------------------
# Whole sessions
# ----------------------------------------------------------------------

OUTCOMES = outcomes(DONE=dict(completed=True, success=True), NO_FIXATION=dict(completed=False))


class Params(Model):
    # Simulate and test mode shorten a session to one of each condition.
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=1)


class PausingParams(Params):
    max_consecutive_failures: int = 6


def looking_at(gx: float, gy: float) -> Simulation:
    return Simulation(
        tracker=ScriptedTracker([(0.0, GazeSample(gx=gx, gy=gy, t=0.0))], FakeClock())
    )


class GazeTask(Task):
    """A task every trial of which waits for fixation, and a simulated
    subject who looks at the screen's centre."""

    name = "gaze-task"
    events = EventSchema(("FIX_ON", "FIX_ACQUIRED", "STIM_ON"))
    outcomes = OUTCOMES
    params_model = Params

    def conditions(self, rng):
        return [Condition({"level": 1})]

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        from alhazen.stimuli import make_fixation

        return TrialPlan(
            phases=[
                phases.AcquireFixation(timeout_s=0.05, on_timeout=self.outcomes["NO_FIXATION"]),
                RunForFrames(1, self.outcomes["DONE"]),
            ],
            stimuli={"fixation": make_fixation(setup.display, setup.screen, 0.3)},
            regions={"fixation": CircleRegion(center=(0.0, 0.0), radius=setup.screen.deg2px(2.0))},
        )

    def simulation(self, seed: int) -> Simulation:
        return looking_at(MONITOR.width_px / 2, MONITOR.height_px / 2)


class LooksAway(GazeTask):
    """The same task with a subject who looks at a corner, for ever."""

    name = "looks-away"

    def simulation(self, seed: int) -> Simulation:
        return looking_at(1.0, 1.0)


class Scripted(GazeTask):
    """Trials that end as a script says, then DONE: ``failures`` trials not
    completed come first."""

    name = "scripted"
    failures = 49

    def __init__(self, params):
        super().__init__(params)
        self.served = 0

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        self.served += 1
        name = "NO_FIXATION" if self.served <= self.failures else "DONE"
        return TrialPlan(phases=[RunForFrames(1, self.outcomes[name])])


def session(tmp_path, task, mode=Mode.SIMULATE, **kw):
    kw.setdefault("headless", True)
    return build_mode_session(
        mode,
        rig=RigConfig(
            monitor=MONITOR,
            data_root=tmp_path / "data",
            devices=DevicesConfig(),
            display=DisplayConfig(backend="simulated"),
        ),
        task=task,
        subject="t01",
        session=1,
        clock=FakeClock(),
        **kw,
    )


def trials(built) -> list[str]:
    (path,) = built.data_root.rglob("*_trials.csv")
    with path.open(newline="", encoding="utf-8") as f:
        return [row["outcome"] for row in csv.DictReader(f)]


def session_json(built) -> dict:
    (path,) = built.data_root.rglob("session.json")
    return json.loads(path.read_text(encoding="utf-8"))


FIFTY_NO_FIXATION = (
    "Stopped: 50 trials in a row were not completed (50 NO_FIXATION). The simulated "
    "participant never did what the task waits for. Check the gaze that "
    "LooksAway.simulation() returns against the fixation window."
)


class TestASessionTheAutopilotNeverCompletes:
    @pytest.mark.parametrize("params", [Params, PausingParams])
    def test_it_stops_at_exactly_fifty_with_the_reason(self, tmp_path, caplog, params):
        # With max_consecutive_failures: 6 on the task as well: its pauses
        # resume by themselves and its counter restarts at each, so only a
        # count of its own gets to 50.
        built = session(tmp_path, LooksAway(params()))
        with caplog.at_level(logging.WARNING):
            built.runner.run()

        assert trials(built) == ["NO_FIXATION"] * 50
        assert built.data_root.name == "data-rehearsal"
        recorded = session_json(built)
        assert recorded["status"] == "stopped"
        assert recorded["status_reason"] == FIFTY_NO_FIXATION
        assert built.runner.ended_without_progress == FIFTY_NO_FIXATION
        assert FIFTY_NO_FIXATION in caplog.text
        if params is PausingParams:
            # The task's own limit still did what it does today.
            assert caplog.text.count("6 trials in a row not completed") == 8

    def test_gaze_autopilot_in_test_mode_is_limited_too(self, tmp_path):
        built = session(
            tmp_path,
            LooksAway(Params()),
            mode=Mode.TEST,
            headless=False,
            simulate=SimulateChoice.parse("tracker", "autopilot"),
        )
        built.runner.run()
        assert trials(built) == ["NO_FIXATION"] * 50
        assert session_json(built)["status"] == "stopped"


class TestSessionsThatCarryOn:
    def test_forty_nine_failures_then_a_completed_trial_carries_on(self, tmp_path):
        built = session(tmp_path, Scripted(Params()))
        built.runner.run()
        assert trials(built) == ["NO_FIXATION"] * 49 + ["DONE"]
        assert session_json(built)["status"] == "complete"
        assert built.runner.ended_without_progress is None

    def test_a_normal_autopilot_session_finishes_as_before(self, tmp_path):
        built = session(tmp_path, GazeTask(Params()))
        built.runner.run()
        assert trials(built) == ["DONE"]
        recorded = session_json(built)
        assert recorded["status"] == "complete"
        assert recorded.get("status_reason") is None

    def test_a_session_with_a_person_is_not_limited(self, tmp_path):
        # No autopilot: 120 trials in a row not completed, and the session
        # goes on to its end.
        class Person(Scripted):
            failures = 120

        clock = FakeClock()
        runner = build_session(
            rig=RigConfig(
                monitor=MONITOR,
                data_root=tmp_path / "data",
                devices=DevicesConfig(),
                display=DisplayConfig(backend="simulated"),
            ),
            subject="t01",
            session=1,
            run=1,
            task=Person(Params()),
            tracker=ScriptedTracker([(0.0, GazeSample(gx=1.0, gy=1.0, t=0.0))], clock),
            clock=clock,
            seed=1,
            simulated_frame_period_s=0.0,
        )
        runner.run()
        (path,) = (tmp_path / "data").rglob("*_trials.csv")
        with path.open(newline="", encoding="utf-8") as f:
            assert [row["outcome"] for row in csv.DictReader(f)] == ["NO_FIXATION"] * 120 + ["DONE"]
        (recorded,) = (tmp_path / "data").rglob("session.json")
        assert json.loads(recorded.read_text(encoding="utf-8"))["status"] == "complete"
        assert runner.ended_without_progress is None

    @pytest.mark.parametrize("mode", [Mode.RUN, Mode.TEST])
    def test_the_modes_name_an_autopilot_only_when_it_supplies_gaze(self, tmp_path, mode):
        def built_with(**kw):
            seen = {}

            class Runner:
                setup_notes: list[str] = []

            def spy(**kwargs):
                seen.update(kwargs)
                return Runner()

            build_mode_session(
                mode,
                rig=RigConfig(monitor=MONITOR, data_root=tmp_path / "data"),
                task=GazeTask(Params()),
                subject="t01",
                session=1,
                build_session=spy,
                **kw,
            )
            return seen["autopilot"]

        assert built_with() is None
        assert built_with(simulate=SimulateChoice.parse("tracker", "autopilot")) == "GazeTask"


# ----------------------------------------------------------------------
# The command line: the exit status a launcher files the run by
# ----------------------------------------------------------------------


def rig_file(tmp_path):
    body = {
        "data_root": str(tmp_path / "data"),
        "live_monitor": {"enabled": False},
        # The screen whose centre GazeTask's simulated subject looks at.
        "monitor": MONITOR.model_dump(mode="json"),
        "display": {"backend": "simulated"},
    }
    path = tmp_path / "rig.yaml"
    path.write_text(yaml.safe_dump(body))
    return path


def run(tmp_path, task_class, *flags):
    from alhazen.cli.modes import run_experiment

    return run_experiment(
        task_class=task_class,
        default_rig=rig_file(tmp_path),
        argv=["--task", task_class.name, "--sub", "t01", "--ses", "1", "--initials", "TT", *flags],
    )


class TestTheExitStatus:
    @pytest.mark.parametrize(
        "flags",
        [
            ("--mode", "simulate", "--headless"),
            ("--mode", "test", "--simulate", "tracker", "--gaze", "autopilot"),
        ],
    )
    def test_a_stopped_session_exits_non_zero_and_says_why(
        self, tmp_path, capsys, monkeypatch, flags
    ):
        monkeypatch.chdir(tmp_path)
        code = run(tmp_path, LooksAway, *flags)
        captured = capsys.readouterr()
        assert code == 1
        assert f"SESSION STOPPED: {FIFTY_NO_FIXATION}" in captured.err
        assert "session complete" not in captured.out + captured.err
        (recorded,) = (tmp_path / "data-rehearsal").rglob("session.json")
        assert json.loads(recorded.read_text(encoding="utf-8"))["status"] == "stopped"
        (rows,) = (tmp_path / "data-rehearsal").rglob("*_trials.csv")
        assert len(rows.read_text(encoding="utf-8").splitlines()) == 51

    def test_a_session_that_finishes_still_exits_zero(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert run(tmp_path, GazeTask, "--mode", "simulate", "--headless") == 0
        assert "session complete" in capsys.readouterr().out
