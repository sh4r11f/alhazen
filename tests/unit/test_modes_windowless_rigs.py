"""Every mode on a rig with no window, with and without --headless and
--windowed: each combination finishes or refuses in one plain sentence.

The case this exists for: ``--mode test`` on the shared lab-rehearsal rig (a
simulated display and ``mouse_sim`` for a tracker) built the mouse tracker
against a display with no window and died inside PsychoPy with an
AttributeError. Test mode is for a person to sit through, and a person
cannot take part without a window, so on a simulated display it is refused
before anything is written, whatever the tracker and the task, unless the
task's autopilot supplies gaze. No cursor is ever read from a display that
has no window.
"""

from __future__ import annotations

import itertools

import pytest
import yaml

from alhazen import Condition, Model, Task, TrialPlan, TrialSetup, outcomes
from alhazen.config import load_rig
from alhazen.config.models import DisplayConfig, EyeTrackerConfig
from alhazen.config.rigs import shared_rig_files
from alhazen.core.clock import MonotonicClock
from alhazen.core.events import EventSchema
from alhazen.devices.eyetracker import make_tracker
from alhazen.display.screen import Screen
from alhazen.display.simulated import SimulatedDisplay
from alhazen.errors import ConfigError, DisplayError
from alhazen.modes import TEST_NEEDS_A_WINDOW, Mode, window_refusal
from alhazen.modes.session import rig_for_mode
from alhazen.modes.simulation import SIMULATABLE, SimulateChoice, Simulation
from alhazen.paradigms.config import SchedulerConfig
from support import RunForFrames


class Params(Model):
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=2)


class WindowlessTask(Task):
    name = "windowless-task"
    events = EventSchema(("STIM_ON",))
    outcomes = outcomes(DONE=dict(completed=True, success=True))
    params_model = Params

    def conditions(self, rng):
        return [Condition({"level": 1})]

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        return TrialPlan(phases=[RunForFrames(1, self.outcomes["DONE"])])

    def simulation(self, seed: int) -> Simulation:
        # A subject with no tracker of its own: the rig's must not be built
        # in its place when the rig's is the mouse and there is no window.
        return Simulation(task=self, describe={"seed": seed})


MODES = ["run", "test", "simulate", "training", "measure", "demo", "movie"]
FLAGS = [(), ("--headless",), ("--windowed",), ("--headless", "--windowed")]
RIGS = ["lab-rehearsal", "simulated-display", "simulated-display-mouse"]

FINISHES = "finishes"


def rig_file(tmp_path, which):
    """The shared lab-rehearsal as an experiment extends it, and two rigs
    written out: a simulated display with no tracker, and with the mouse."""
    body = {"data_root": str(tmp_path / "data"), "live_monitor": {"enabled": False}}
    if which == "lab-rehearsal":
        body["extends"] = "lab-rehearsal"
    else:
        body["monitor"] = {
            "width_px": 800,
            "height_px": 600,
            "width_cm": 40,
            "distance_cm": 57,
            "refresh_rate_hz": 120,
        }
        body["display"] = {"backend": "simulated"}
        if which == "simulated-display-mouse":
            body["devices"] = {"eyetracker": {"backend": "mouse_sim"}}
    path = tmp_path / f"rig-{which}.yaml"
    path.write_text(yaml.safe_dump(body))
    return path


def expected(mode, flags, which):
    """What each combination does: FINISHES, or words its refusal contains."""
    headless = "--headless" in flags
    if mode == "training":
        # No ladder in this experiment: refused before the rig is looked at.
        # What training does with these rigs is in the class below.
        return "training"
    if headless and mode != "simulate":
        return "--headless"
    if mode == "run":
        # Declared a development rig, or named stand-ins: either way before
        # anything is written.
        return "real_data" if which == "lab-rehearsal" else "stand-in"
    if mode in ("measure", "demo"):
        # These open the machine's own window whatever the rig says; here the
        # window is made to fail, and the failure is reported.
        return "no window in this test"
    if mode == "movie":
        return "movie"
    if mode == "test":
        # For a person to sit through, and there is no window to sit at:
        # whatever the tracker, whatever the task.
        return TEST_NEEDS_A_WINDOW
    return FINISHES


@pytest.fixture
def no_window(monkeypatch):
    from alhazen.display import psychopy_backend

    def refuse(self):
        raise DisplayError("no window in this test")

    monkeypatch.setattr(psychopy_backend.PsychoPyDisplay, "open", refuse)


@pytest.fixture
def no_real_cursor(monkeypatch):
    """PsychoPy's Mouse is never constructed: built, it fails the test."""
    psychopy = pytest.importorskip("psychopy")
    del psychopy
    from psychopy import event

    def forbidden(*args, **kwargs):
        raise AssertionError("a mouse cursor was read on a rig with no window")

    monkeypatch.setattr(event, "Mouse", forbidden)


@pytest.mark.parametrize(
    ("mode", "flags", "which"),
    list(itertools.product(MODES, FLAGS, RIGS)),
    ids=lambda v: " ".join(v) or "plain" if isinstance(v, tuple) else v,
)
def test_no_combination_ends_in_a_traceback(
    tmp_path, capsys, monkeypatch, no_window, no_real_cursor, mode, flags, which
):
    from alhazen.cli.modes import run_experiment

    monkeypatch.chdir(tmp_path)
    # Any exception escaping run_experiment fails the test: that is the
    # traceback a person would have read.
    code = run_experiment(
        task_class=WindowlessTask,
        default_rig=rig_file(tmp_path, which),
        argv=["--task", "windowless-task", "--mode", mode, "--sub", "t01", "--ses", "1"]
        + ["--initials", "TT", *flags],
    )
    captured = capsys.readouterr()
    said = captured.out + captured.err
    assert "Traceback" not in said
    want = expected(mode, flags, which)
    rehearsal = tmp_path / "data-rehearsal"
    if want == FINISHES:
        assert code == 0, said
        assert "session complete" in said
        # The whole session's data, under the rehearsal root and nowhere else.
        assert list(rehearsal.rglob("session.json")), said
        assert list(rehearsal.rglob("*_trials.csv")), said
        assert not (tmp_path / "data").exists()
    else:
        assert code != 0, said
        assert want in said, said
        # Refused before anything was written.
        assert not rehearsal.exists()
        assert not list((tmp_path / "data").rglob("session.json"))


@pytest.mark.parametrize("which", RIGS)
@pytest.mark.parametrize("simulate", ["tracker", "all"])
def test_test_mode_finishes_when_the_autopilot_is_the_subject(
    tmp_path, capsys, monkeypatch, no_window, no_real_cursor, which, simulate
):
    """The one test session a rig with no window runs: someone supplies gaze."""
    from alhazen.cli.modes import run_experiment

    monkeypatch.chdir(tmp_path)
    code = run_experiment(
        task_class=WindowlessTask,
        default_rig=rig_file(tmp_path, which),
        argv=["--task", "windowless-task", "--mode", "test", "--sub", "t01", "--ses", "1"]
        + ["--initials", "TT", "--simulate", simulate, "--gaze", "autopilot"],
    )
    captured = capsys.readouterr()
    said = captured.out + captured.err
    assert code == 0, said
    assert "session complete" in said
    rehearsal = tmp_path / "data-rehearsal"
    assert list(rehearsal.rglob("session.json")), said
    assert list(rehearsal.rglob("*_trials.csv")), said


class TestTheMouseOnARigWithNoWindow:
    def lab_rehearsal(self):
        return load_rig(shared_rig_files()["lab-rehearsal"])

    def test_test_mode_is_refused_naming_what_to_use(self):
        with pytest.raises(ConfigError) as refusal:
            rig_for_mode(Mode.TEST, self.lab_rehearsal())

        said = str(refusal.value)
        assert said == TEST_NEEDS_A_WINDOW
        assert "--mode simulate --headless" in said
        assert "a machine with a screen" in said
        assert said.count(". ") == 0

    def test_test_mode_with_something_else_simulated_is_refused_too(self):
        choice = SimulateChoice(frozenset({"reward"}), None)
        with pytest.raises(ConfigError, match="no window to sit at"):
            rig_for_mode(Mode.TEST, self.lab_rehearsal(), simulate=choice)

    @pytest.mark.parametrize("tracker", [None, "mouse_sim", "scripted", "eyelink"])
    def test_test_mode_is_refused_whatever_the_tracker(self, tracker):
        rig = self.lab_rehearsal()
        configured = None if tracker is None else EyeTrackerConfig(backend=tracker)
        rig = rig.model_copy(
            update={"devices": rig.devices.model_copy(update={"eyetracker": configured})}
        )
        with pytest.raises(ConfigError, match="no window to sit at"):
            rig_for_mode(Mode.TEST, rig)

    @pytest.mark.parametrize("devices", [{"tracker"}, set(SIMULATABLE)])
    def test_test_mode_runs_when_the_autopilot_supplies_gaze(self, devices):
        choice = SimulateChoice(frozenset(devices), "autopilot")
        rig, _ = rig_for_mode(Mode.TEST, self.lab_rehearsal(), simulate=choice)

        assert rig.devices.eyetracker is None

    def test_the_gate_the_workspace_and_the_command_line_share(self):
        assert window_refusal(Mode.TEST, simulated_display=True, autopilot=False) == (
            TEST_NEEDS_A_WINDOW
        )
        assert window_refusal(Mode.TEST, simulated_display=True, autopilot=True) is None
        assert window_refusal(Mode.TEST, simulated_display=False, autopilot=False) is None
        for mode in Mode:
            if mode is not Mode.TEST:
                assert window_refusal(mode, simulated_display=True, autopilot=False) is None

    def test_the_mouse_is_still_refused_when_asked_for(self):
        with pytest.raises(ConfigError, match="--mouse needs a window"):
            rig_for_mode(Mode.TEST, self.lab_rehearsal(), mouse=True)

    @pytest.mark.parametrize("mode", [Mode.SIMULATE, Mode.TEST, Mode.RUN, Mode.TRAINING])
    def test_the_autopilot_never_leaves_the_mouse_to_be_built(self, mode):
        choice = (
            SimulateChoice(frozenset({"tracker"}), "autopilot")
            if mode is not Mode.SIMULATE
            else SimulateChoice(frozenset(), None)
        )
        rig, notes = rig_for_mode(mode, self.lab_rehearsal(), simulate=choice)

        assert rig.devices.eyetracker is None
        assert any("mouse_sim stands down" in note for note in notes)

    @pytest.mark.parametrize("mode", [Mode.RUN, Mode.TRAINING])
    def test_run_and_training_refuse_it_naming_what_to_use(self, mode):
        choice = SimulateChoice(frozenset({"reward"}), None)
        with pytest.raises(ConfigError, match="no window to read a cursor from") as refusal:
            rig_for_mode(mode, self.lab_rehearsal(), simulate=choice)

        assert "--simulate tracker --gaze autopilot" in str(refusal.value)
        assert "a machine with a screen" in str(refusal.value)

    @pytest.mark.parametrize("mode", [Mode.MEASURE, Mode.DEMO, Mode.MOVIE])
    def test_the_modes_that_run_no_trials_take_the_rig_unchanged(self, mode):
        rig = self.lab_rehearsal()

        assert rig_for_mode(mode, rig) == (rig, [])

    def test_a_mouse_with_a_window_is_left_alone(self):
        rig = self.lab_rehearsal().model_copy(update={"display": DisplayConfig()})
        driven, notes = rig_for_mode(Mode.TEST, rig)

        assert driven.devices.eyetracker.backend == "mouse_sim"
        assert notes == []

    def test_make_tracker_refuses_it_for_every_other_caller(self, no_real_cursor):
        display = SimulatedDisplay(60.0)
        screen = Screen(width_px=800, height_px=600, px_per_deg=20.0)
        with pytest.raises(ConfigError, match="a simulated display has none"):
            make_tracker(EyeTrackerConfig(backend="mouse_sim"), display, screen, MonotonicClock())

    def test_the_shared_rigs_this_is_about(self):
        """The table above covers every shared rig with a simulated display or
        the mouse; a new one has to be added to it."""
        windowless = []
        for name, path in shared_rig_files().items():
            rig = load_rig(path)
            tracker = rig.devices.eyetracker
            if rig.display.backend == "simulated" or (
                tracker is not None and tracker.backend == "mouse_sim"
            ):
                windowless.append(name)

        assert windowless == ["lab-rehearsal"]
