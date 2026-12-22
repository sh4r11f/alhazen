"""Run and training mode refuse a stand-in the launch did not choose, and
every session records what each of its devices was (audit finding E-02;
alhazen.devices.stand_ins, docs/rigs.md §5).

Asked at each place that can start a session: the rule itself, the command
line, ``build_mode_session``, and ``build_session`` — of the rig as written
and of the devices it constructs.
"""

from __future__ import annotations

import json

import pytest
import test_cli_scaffold
import yaml
from test_builder import build as build_over
from test_modes_session import build as build_mode

from alhazen import Model
from alhazen.config.models import (
    DevicesConfig,
    DisplayConfig,
    EyeTrackerConfig,
    RecordingConfig,
    RewardHwConfig,
    RigConfig,
    SpikeSourceConfig,
    SyncHwConfig,
)
from alhazen.core.commands import NullCommands
from alhazen.core.events import EventSchema
from alhazen.devices.response import SubjectKeyboard
from alhazen.devices.reward import SimulatedReward
from alhazen.display.simulated import SimulatedDisplay
from alhazen.errors import ConfigError
from alhazen.modes import Mode
from alhazen.modes.rehearsal import rehearsal_root
from alhazen.modes.simulation import SimulateChoice
from alhazen.session import builder as builder_module
from support import MONITOR

# The roles as session.json spells them.
REAL, STAND_IN, ABSENT, UNUSED = "real", "stand-in", "absent", "unused"


def rule():
    """The module under test, imported where it is used so that the tests of
    the builder, the modes and the command line run on a tree without it."""
    from alhazen.devices import stand_ins

    return stand_ins


SCHEMA = EventSchema(("FIX_ON",))

# One stand-in each, as a rig file names it: (the rig's device, its config,
# the backend the refusal must name, what session.json's `simulated` calls it).
SIMULATED_DISPLAY = ("display", DisplayConfig(backend="simulated"), "simulated", "display")
MOUSE_TRACKER = ("eyetracker", EyeTrackerConfig(backend="mouse_sim"), "mouse_sim", "tracker")
SIMULATED_REWARD = ("reward", RewardHwConfig(backend="simulated"), "simulated", "reward")
NAMED_IN_THE_RIG = [SIMULATED_DISPLAY, MOUSE_TRACKER, SIMULATED_REWARD]
IDS = ["display", "eyetracker", "reward"]


def rig_with(tmp_path, device, config) -> RigConfig:
    """A rig that is real but for ``device``."""
    if device == "display":
        return RigConfig(monitor=MONITOR, display=config, data_root=tmp_path / "data")
    return RigConfig(
        monitor=MONITOR,
        display=DisplayConfig(backend="psychopy"),
        devices=DevicesConfig(**{device: config}),
        data_root=tmp_path / "data",
    )


def nothing_written(tmp_path) -> bool:
    return not any(tmp_path.iterdir())


class TestWhichValuesCount:
    def test_every_fake_backend_a_rig_can_name_is_a_stand_in(self, tmp_path):
        rig = RigConfig(
            monitor=MONITOR,
            display=DisplayConfig(backend="simulated"),
            devices=DevicesConfig(
                eyetracker=EyeTrackerConfig(backend="scripted"),
                reward=RewardHwConfig(backend="simulated"),
                sync=SyncHwConfig(backend="simulated"),
                recording=RecordingConfig(backend="simulated"),
                spikes=SpikeSourceConfig(backend="simulated"),
            ),
            data_root=tmp_path,
        )
        found = rule().device_identities(rig)
        assert {name: one.role for name, one in found.items()} == dict.fromkeys(
            rule().RIG_DEVICES, STAND_IN
        )

    def test_real_backends_are_real(self, tmp_path):
        rig = RigConfig(
            monitor=MONITOR,
            devices=DevicesConfig(
                eyetracker=EyeTrackerConfig(backend="eyelink"),
                reward=RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0"),
                sync=SyncHwConfig(backend="nidaq"),
                recording=RecordingConfig(backend="spikeglx"),
                spikes=SpikeSourceConfig(backend="sorted_stream"),
            ),
            data_root=tmp_path,
        )
        assert {one.role for one in rule().device_identities(rig).values()} == {REAL}

    def test_a_device_the_rig_does_not_have_is_absent_and_so_is_sync_none(self, tmp_path):
        rig = RigConfig(
            monitor=MONITOR,
            devices=DevicesConfig(sync=SyncHwConfig(backend="none")),
            data_root=tmp_path,
        )
        found = rule().device_identities(rig)
        assert found["display"].role == REAL
        for device in ("eyetracker", "reward", "sync", "recording", "spikes"):
            assert found[device].role == ABSENT
        assert rule().stand_in_refusal("run", found) is None
        assert rule().simulated_record(found) is None

    def test_the_modes_refused_are_the_ones_that_drive_a_subject(self):
        assert {mode.value for mode in Mode if mode.drives_subject} == rule().REAL_SUBJECT_MODES

    def test_the_refusal_names_the_device_its_backend_the_rig_file_and_what_to_do(self, tmp_path):
        found = rule().device_identities(rig_with(tmp_path, *MOUSE_TRACKER[:2]))
        refusal = rule().stand_in_refusal("run", found, rig_file="rigs/bench.yaml")
        assert "eyetracker (devices.eyetracker.backend: mouse_sim)" in refusal
        assert "rigs/bench.yaml" in refusal
        assert "--mode test" in refusal
        assert "--simulate" in refusal
        assert "fix the rig" in refusal

    @pytest.mark.parametrize("mode", ["test", "simulate", None])
    def test_a_mode_that_drives_no_subject_is_never_refused(self, tmp_path, mode):
        found = rule().device_identities(rig_with(tmp_path, *SIMULATED_DISPLAY[:2]))
        assert rule().stand_in_refusal(mode, found) is None

    def test_a_launch_that_chose_to_simulate_is_not_refused(self, tmp_path):
        found = rule().device_identities(rig_with(tmp_path, *SIMULATED_REWARD[:2]))
        assert rule().stand_in_refusal("run", found, chosen=True) is None


class TestBuildModeSessionRefusesARigThatNamesAStandIn:
    @pytest.mark.parametrize(("device", "config", "backend", "_"), NAMED_IN_THE_RIG, ids=IDS)
    def test_it_is_refused_before_anything_is_built_or_written(
        self, tmp_path, device, config, backend, _
    ):
        kw = (
            {"display": config}
            if device == "display"
            else {"devices": DevicesConfig(**{device: config})}
        )
        with pytest.raises(ConfigError, match=f"{device}.*{backend}") as refused:
            build_mode(tmp_path, Mode.RUN, sources={"rig": "rigs/bench.yaml"}, **kw)
        assert "rigs/bench.yaml" in str(refused.value)
        assert nothing_written(tmp_path)

    def test_the_builder_is_never_reached(self, tmp_path):
        from test_modes_session import ModeTask, Params, Spy

        from alhazen.modes.session import build_mode_session

        spy = Spy()
        with pytest.raises(ConfigError):
            build_mode_session(
                Mode.RUN,
                rig=rig_with(tmp_path, *SIMULATED_DISPLAY[:2]),
                task=ModeTask(Params()),
                subject="t01",
                session=1,
                build_session=spy,
            )
        assert spy.kwargs is None

    @pytest.mark.parametrize(("device", "config", "backend", "_"), NAMED_IN_THE_RIG, ids=IDS)
    def test_test_mode_takes_the_same_rig(self, tmp_path, device, config, backend, _):
        kw = (
            {"display": config}
            if device == "display"
            else {"devices": DevicesConfig(**{device: config})}
        )
        if device == "display":
            # Nobody can sit a test session at a display with no window.
            with pytest.raises(ConfigError, match="no window to sit at"):
                build_mode(tmp_path, Mode.TEST, **kw)
            return
        built, _spy = build_mode(tmp_path, Mode.TEST, **kw)
        assert built.rehearsal
        assert built.data_root == rehearsal_root(tmp_path / "data")

    def test_run_mode_that_simulates_on_purpose_is_a_rehearsal_and_not_refused(self, tmp_path):
        built, _spy = build_mode(
            tmp_path,
            Mode.RUN,
            devices=DevicesConfig(reward=RewardHwConfig(backend="simulated")),
            simulate=SimulateChoice.parse("reward", None),
        )
        assert built.rehearsal
        assert built.data_root == rehearsal_root(tmp_path / "data")

    def test_a_rig_whose_sync_is_none_is_not_refused(self, tmp_path):
        built, _spy = build_mode(
            tmp_path, Mode.RUN, devices=DevicesConfig(sync=SyncHwConfig(backend="none"))
        )
        assert not built.rehearsal
        assert built.data_root == tmp_path / "data"


def card(tmp_path) -> dict:
    (found,) = tmp_path.rglob("session.json")
    return json.loads(found.read_text(encoding="utf-8"))


class TestBuildSessionRefusesAStandIn:
    @pytest.mark.parametrize("mode", ["run", "training"])
    @pytest.mark.parametrize(("device", "config", "backend", "_"), NAMED_IN_THE_RIG, ids=IDS)
    def test_named_in_the_rig_it_is_refused_before_any_file_is_written(
        self, tmp_path, monkeypatch, mode, device, config, backend, _
    ):
        opened = []
        monkeypatch.setattr(
            builder_module, "PsychoPyDisplay", lambda *a, **k: opened.append("display")
        )
        monkeypatch.setattr(builder_module, "make_tracker", lambda *a: opened.append("tracker"))
        monkeypatch.setattr(builder_module, "make_reward", lambda *a: opened.append("reward"))
        kw = {"display": config} if device == "display" else {f"rig_{device}": config}
        if device != "display":
            kw["display"] = DisplayConfig(backend="psychopy")
        with pytest.raises(ConfigError, match=f"{device}.*{backend}"):
            build_over(tmp_path, SCHEMA, mode=mode, live_monitor=False, **kw)
        assert opened == []
        assert nothing_written(tmp_path)

    def test_an_object_handed_in_is_a_stand_in_unless_its_class_says_otherwise(self, tmp_path):
        with pytest.raises(ConfigError, match="reward .a SimulatedReward object handed"):
            build_over(tmp_path, SCHEMA, mode="run", live_monitor=False, reward=SimulatedReward())
        assert nothing_written(tmp_path)

    def test_a_launch_that_chose_to_simulate_is_built(self, tmp_path):
        runner = build_over(
            tmp_path,
            SCHEMA,
            mode="run",
            live_monitor=False,
            rig_reward=RewardHwConfig(backend="simulated"),
            simulated={"devices": ["reward"], "gaze": None},
        )
        runner.run()
        assert card(tmp_path)["simulated"] == {"devices": ["display", "reward"], "gaze": None}

    @pytest.mark.parametrize("mode", ["run", "training"])
    def test_a_caller_that_declares_a_rehearsal_is_built_and_filed_apart(self, tmp_path, mode):
        # The one line a harness that injects a simulated subject needs.
        data = tmp_path / "data"
        runner = build_over(data, SCHEMA, mode=mode, live_monitor=False, rehearsal=True)
        runner.run()
        (found,) = tmp_path.rglob("session.json")
        assert rehearsal_root(data) in found.parents
        assert not data.exists()
        written = json.loads(found.read_text(encoding="utf-8"))
        assert written["mode"] == mode
        assert "display" in written["simulated"]["devices"]

    def test_a_session_built_with_no_mode_is_not_refused_and_says_what_it_ran_on(self, tmp_path):
        data = tmp_path / "data"
        runner = build_over(data, SCHEMA, live_monitor=False)
        runner.run()
        (found,) = tmp_path.rglob("session.json")
        written = json.loads(found.read_text(encoding="utf-8"))
        assert written["mode"] is None
        assert "display" in written["simulated"]["devices"]
        assert data in found.parents


class BenchDisplay(SimulatedDisplay):
    """A fake of the device layer standing where the monitor is: the builder
    is handed it as the PsychoPy display."""

    kind = "psychopy"
    window = None


class BenchReward(SimulatedReward):
    is_stand_in = False


class BenchKeyboard(SubjectKeyboard):
    """The subject's keyboard, with nobody pressing it."""

    def __init__(self):
        super().__init__(key_getter=list, wheel_getter=lambda: 0.0)


class HumanParams(Model):
    n_trials: int = 1
    subject_kind: str = "human"


class MonkeyParams(Model):
    n_trials: int = 1


@pytest.fixture
def bench(monkeypatch):
    """The device layer of a real rig, faked where it meets the hardware."""
    made = []

    def display(monitor, windowed=False):
        made.append("display")
        return BenchDisplay(monitor.refresh_rate_hz, frame_period_s=0.0)

    def reward(config):
        made.append("reward")
        return BenchReward()

    monkeypatch.setattr(builder_module, "PsychoPyDisplay", display)
    monkeypatch.setattr(builder_module, "make_reward", reward)
    monkeypatch.setattr(builder_module, "KeyboardCommands", NullCommands)
    return made


REAL_DISPLAY = DisplayConfig(backend="psychopy")
REAL_REWARD = RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0")


class TestARealRigIsStillTaken:
    def test_run_mode_on_real_backends_runs_and_records_them_as_real(self, tmp_path, bench):
        runner = build_over(
            tmp_path,
            SCHEMA,
            mode="run",
            live_monitor=False,
            display=REAL_DISPLAY,
            rig_reward=REAL_REWARD,
            task_params=MonkeyParams(),
            response=BenchKeyboard(),
        )
        runner.run()
        assert bench == ["display", "reward"]
        written = card(tmp_path)
        assert written["simulated"] is None
        assert written["devices"]["display"] == {
            "backend": "psychopy",
            "role": REAL,
            "source": "rig",
            "implementation": "BenchDisplay",
        }
        assert written["devices"]["reward"] == {
            "backend": "nidaq",
            "role": REAL,
            "source": "rig",
            "implementation": "BenchReward",
        }
        assert written["devices"]["eyetracker"]["role"] == ABSENT
        assert written["devices"]["response"]["role"] == REAL

    def test_a_human_rig_with_no_reward_line_is_taken(self, tmp_path, bench):
        runner = build_over(
            tmp_path,
            SCHEMA,
            mode="run",
            live_monitor=False,
            display=REAL_DISPLAY,
            task_params=HumanParams(),
            response=BenchKeyboard(),
        )
        runner.run()
        written = card(tmp_path)
        assert written["simulated"] is None
        assert written["devices"]["reward"] == {
            "backend": None,
            "role": ABSENT,
            "source": None,
            "implementation": None,
        }

    def test_a_reward_line_a_human_session_never_opens_is_unused(self, tmp_path, bench):
        # Even a simulated one: nothing is built from it, so nothing stands in.
        runner = build_over(
            tmp_path,
            SCHEMA,
            mode="run",
            live_monitor=False,
            display=REAL_DISPLAY,
            rig_reward=RewardHwConfig(backend="simulated"),
            task_params=HumanParams(),
            response=BenchKeyboard(),
        )
        runner.run()
        assert bench == ["display"]
        written = card(tmp_path)
        assert written["simulated"] is None
        assert written["devices"]["reward"]["role"] == UNUSED

    def test_a_real_backend_that_is_built_as_a_stand_in_is_refused(
        self, tmp_path, bench, monkeypatch
    ):
        # The second check: the rig file says nidaq, the device that came out
        # of the factory is the simulated one.
        monkeypatch.setattr(builder_module, "make_reward", lambda config: SimulatedReward())
        with pytest.raises(ConfigError, match="built as the stand-in SimulatedReward"):
            build_over(
                tmp_path,
                SCHEMA,
                mode="run",
                live_monitor=False,
                display=REAL_DISPLAY,
                rig_reward=REAL_REWARD,
                task_params=MonkeyParams(),
                response=BenchKeyboard(),
            )
        assert not list(tmp_path.rglob("session.json"))
        assert not list(tmp_path.rglob("run-*"))


class TestEverySessionRecordsItsDevices:
    @pytest.mark.parametrize(("device", "config", "backend", "name"), NAMED_IN_THE_RIG[::2])
    def test_a_test_mode_session_on_a_rig_that_names_a_stand_in_says_so(
        self, tmp_path, device, config, backend, name
    ):
        kw = {"display": config} if device == "display" else {f"rig_{device}": config}
        runner = build_over(tmp_path, SCHEMA, mode="test", live_monitor=False, **kw)
        runner.run()
        written = card(tmp_path)
        assert name in written["simulated"]["devices"]
        assert written["devices"][device]["backend"] == backend
        assert written["devices"][device]["role"] == STAND_IN

    def test_a_mouse_for_a_tracker_is_recorded_with_its_gaze(self, tmp_path):
        found = rule().device_identities(rig_with(tmp_path, *MOUSE_TRACKER[:2]))
        assert rule().simulated_record(found) == {"devices": ["tracker"], "gaze": "mouse"}

    def test_the_launchs_own_choice_is_kept_beside_what_was_found(self, tmp_path):
        found = rule().device_identities(rig_with(tmp_path, *SIMULATED_REWARD[:2]))
        chosen = {"devices": ["tracker", "sync"], "gaze": "autopilot"}
        assert rule().simulated_record(found, chosen) == {
            "devices": ["tracker", "reward", "sync"],
            "gaze": "autopilot",
        }

    def test_a_stand_in_the_launch_put_there_is_not_laid_at_the_rigs_door(self, tmp_path):
        # The rig names a real dispenser; --simulate reward stands it down.
        built, spy = build_mode(
            tmp_path,
            Mode.TEST,
            devices=DevicesConfig(reward=REAL_REWARD),
            simulate=SimulateChoice.parse("reward", None),
        )
        assert "reward" in spy.kwargs["substituted"]
        found = rule().device_identities(spy.kwargs["rig"], substituted=["reward"])
        assert (found["reward"].role, found["reward"].source) == (STAND_IN, "launch")

    def test_a_stand_in_the_rig_named_stays_the_rigs(self, tmp_path):
        built, spy = build_mode(
            tmp_path,
            Mode.TEST,
            devices=DevicesConfig(reward=RewardHwConfig(backend="simulated")),
            simulate=SimulateChoice.parse("reward", None),
        )
        assert "reward" not in spy.kwargs.get("substituted", ())
        found = rule().device_identities(spy.kwargs["rig"])
        assert (found["reward"].role, found["reward"].source) == (STAND_IN, "rig")


class TestTheCommandLineRefusesIt:
    @pytest.mark.parametrize(
        ("display", "devices", "names"),
        [
            ("simulated", None, "display (display.backend: simulated)"),
            (
                "psychopy",
                {"eyetracker": {"backend": "mouse_sim"}},
                "eyetracker (devices.eyetracker.backend: mouse_sim)",
            ),
            (
                "psychopy",
                {"reward": {"backend": "simulated"}},
                "reward (devices.reward.backend: simulated)",
            ),
        ],
        ids=IDS,
    )
    def test_before_anything_is_written(
        self, tmp_path, monkeypatch, capsys, display, devices, names
    ):
        from alhazen.cli.main import main

        launch = test_cli_scaffold.TestRunCommand()
        rig = launch.registered(monkeypatch, tmp_path)
        body = yaml.safe_load(rig.read_text())
        body["display"] = {"backend": display}
        if devices is not None:
            body["devices"] = devices
        rig.write_text(yaml.safe_dump(body))
        before = sorted(p.name for p in tmp_path.iterdir())

        code = main(launch.run_args(rig, "--sub", "s01", "--ses", "1", "--initials", "SO"))

        assert code == 2
        err = capsys.readouterr().err
        assert err.startswith("CANNOT RUN: run mode records real data")
        assert names in err
        assert str(rig) in err
        assert sorted(p.name for p in tmp_path.iterdir()) == before
        assert not (tmp_path / "data").exists()
