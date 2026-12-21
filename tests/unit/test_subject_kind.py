"""Human and monkey sessions: who is in the chair decides whether the juice
line opens, and what pays on it (task/subject_kind.py).

The promises tested here, each against a session actually built and run:

- a human session never opens the rig's reward line, whatever the rig has
  and whatever the task class pays: no NI-DAQ task is created, no trial is
  paid, and the experimenter's ``r`` key has nothing to call;
- a monkey session pays exactly the outcomes its params file's ``reward``
  block names, on exactly those trials, as the pulse train it configures,
  played out on the rig file's device and channel at the hardware rate;
- a monkey session is refused where it could not be paid (run mode on a rig
  with no line), rehearsals stand a simulated line in, and it shows no
  instruction screen;
- both kinds say who they were on every row, in session.log and in
  session.json; params that declare neither keep the old rule.

The NI-DAQ is a fake ``nidaqmx`` module standing in for the driver: it
records every task the real ``NidaqReward`` opens, so these tests exercise
the same code path the lab rig runs, down to the buffer written to ao0.
"""

from __future__ import annotations

import csv
import json
import sys
import types
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from pydantic import ValidationError

from alhazen import (
    Condition,
    RewardPolicy,
    RewardPulses,
    RigConfig,
    SubjectKind,
    SubjectParams,
    Task,
    TrialPlan,
    TrialSetup,
    outcomes,
)
from alhazen.config.models import (
    DevicesConfig,
    DisplayConfig,
    Duration,
    EyeTrackerConfig,
    RewardHwConfig,
)
from alhazen.config.reward_calibration import (
    load_reward_calibration,
    record_reward_calibration,
    reward_calibration_path,
    ul_per_pulse,
)
from alhazen.core.events import EventSchema
from alhazen.devices.eyetracker.procedures import validate
from alhazen.devices.eyetracker.protocol import GazeSample
from alhazen.devices.reward import SAMPLE_RATE_HZ, SimulatedReward, build_reward_waveform
from alhazen.errors import ConfigError, RewardUncertainError, SessionError
from alhazen.modes import Mode
from alhazen.modes.session import build_mode_session
from alhazen.modes.simulation import Simulation
from alhazen.paradigms.base import SimpleSequence
from alhazen.session.builder import build_session
from alhazen.session.startup_calibration import CalibrationLedger, StartupCalibration
from alhazen.task.subject_kind import opens_reward_line, reward_for, subject_kind_of
from alhazen.testing import FakeClock
from alhazen.training.stages import Curriculum, Stage
from support import MONITOR, FreshScriptedTracker, RunForFrames

# Two completed outcomes, so no trial is served again and the trial list is
# exactly the plan: HIT is what a monkey is paid for, MISS is not.
OUTCOMES = outcomes(
    HIT=dict(completed=True, success=True),
    MISS=dict(completed=True, success=False),
)
PLAN = ["HIT", "MISS", "HIT", "HIT", "MISS", "MISS", "HIT"]
JUICE = RewardPulses(n_pulses=2, pulse_ms=200, inter_pulse_ms=200)


class Params(SubjectParams):
    n_trials: int = len(PLAN)


class OutcomeTask(Task):
    """Ends each trial as the outcome its condition names, in PLAN order."""

    name = "outcome-task"
    events = EventSchema(())
    outcomes = OUTCOMES
    params_model = Params

    def make_source(self, params, rng):
        conditions = [Condition({"plan_index": i, "result": r}) for i, r in enumerate(PLAN)]
        return SimpleSequence(conditions, n_repeats=1, rng=rng, shuffle=False)

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        result = setup.condition.params["result"]
        return TrialPlan(phases=[RunForFrames(1, self.outcomes[result])])

    def simulation(self, seed: int) -> Simulation:
        return Simulation(tracker=object(), describe={"seed": seed})


class ReadingTask(OutcomeTask):
    """A task with an instruction screen for its subject."""

    name = "reading-task"

    def instructions(self) -> str | None:
        return "Look at the dot."


class PayingClassTask(OutcomeTask):
    """A task whose class pays HIT: the shape mbri had before 2.12, where
    the policy lived in code and paid on any rig with a line."""

    name = "paying-class-task"
    reward = RewardPolicy(by_outcome={"HIT": JUICE})


def human() -> Params:
    return Params(subject_kind="human")


def monkey(**reward: Any) -> Params:
    policy = reward or {"by_outcome": {"HIT": JUICE.model_dump()}}
    return Params(subject_kind="monkey", reward=policy)


# ----------------------------------------------------------------------
# The fake NI-DAQ driver
# ----------------------------------------------------------------------


class FakeDaq:
    """Every analog-output task the code under test opened, in order."""

    def __init__(self) -> None:
        # Reward trains, one task each. The on-demand 0 V safe writes
        # (NidaqReward.close, and after a fault) are kept apart in `zeroed`,
        # so `tasks` still counts deliveries.
        self.tasks: list[FakeAoTask] = []
        self.zeroed: list[FakeAoTask] = []


class FakeAoTask:
    def __init__(self, daq: FakeDaq) -> None:
        self.channels: list[dict[str, Any]] = []
        self.clock: dict[str, Any] = {}
        self.written: list[float] | None = None
        self.auto_start: bool | None = None
        self.waited = False
        self.stopped = False
        self.closed = False
        outer = self

        class _Channels:
            def add_ao_voltage_chan(self, name, min_val, max_val, units):
                outer.channels.append(
                    {"name": name, "min_val": min_val, "max_val": max_val, "units": units}
                )

        class _Timing:
            def cfg_samp_clk_timing(self, rate, sample_mode, samps_per_chan):
                outer.clock = {"rate": rate, "mode": sample_mode, "samples": samps_per_chan}

        self.ao_channels = _Channels()
        self.timing = _Timing()
        self._daq = daq
        daq.tasks.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def write(self, data, auto_start=False):
        if isinstance(data, (int, float)):  # the on-demand safe write
            self._daq.tasks.remove(self)
            self._daq.zeroed.append(self)
            data = [data]
        self.written = list(data)
        self.auto_start = auto_start

    def wait_until_done(self, timeout):
        self.waited = True

    def stop(self):
        self.stopped = True


@pytest.fixture
def daq(monkeypatch) -> FakeDaq:
    """Install a fake ``nidaqmx`` that records what NidaqReward does."""
    record = FakeDaq()
    module = types.ModuleType("nidaqmx")
    constants = types.ModuleType("nidaqmx.constants")
    constants.AcquisitionType = types.SimpleNamespace(FINITE="FINITE")  # type: ignore[attr-defined]
    constants.VoltageUnits = types.SimpleNamespace(VOLTS="VOLTS")  # type: ignore[attr-defined]

    class DaqError(Exception):
        pass

    module.Task = lambda: FakeAoTask(record)  # type: ignore[attr-defined]
    module.DaqError = DaqError  # type: ignore[attr-defined]
    module.constants = constants  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nidaqmx", module)
    monkeypatch.setitem(sys.modules, "nidaqmx.constants", constants)
    return record


LAB_LINE = RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0", voltage=5.0)


def rig(tmp_path: Path, reward: RewardHwConfig | None) -> RigConfig:
    return RigConfig(
        monitor=MONITOR,
        display=DisplayConfig(backend="simulated"),
        devices=DevicesConfig(reward=reward),
        data_root=tmp_path,
    )


def build(tmp_path: Path, task: Task, reward_line: RewardHwConfig | None = LAB_LINE, **kw):
    return build_session(
        rig=rig(tmp_path, reward_line),
        subject="t01",
        session=1,
        run=1,
        task=task,
        seed=1,
        iti=Duration(ms=0),
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20261008",
        **kw,
    )


def rows(tmp_path: Path) -> list[dict[str, str]]:
    with next(tmp_path.rglob("*_trials.csv")).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def events(tmp_path: Path, name: str) -> list[dict[str, str]]:
    with next(tmp_path.rglob("*_events.csv")).open(encoding="utf-8", newline="") as f:
        return [row for row in csv.DictReader(f) if row["event"] == name]


def card(tmp_path: Path) -> dict[str, Any]:
    return json.loads(next(tmp_path.rglob("session.json")).read_text(encoding="utf-8"))


# ----------------------------------------------------------------------
# The params declaration
# ----------------------------------------------------------------------


class TestDeclaration:
    def test_a_human_file_with_a_reward_block_is_refused(self):
        with pytest.raises(ValidationError, match="human session never pays"):
            Params(subject_kind="human", reward={"by_outcome": {"HIT": JUICE.model_dump()}})

    def test_a_monkey_file_without_a_reward_block_is_refused(self):
        with pytest.raises(ValidationError, match="no reward block"):
            Params(subject_kind="monkey")

    def test_a_monkey_file_that_pays_nothing_is_refused(self):
        with pytest.raises(ValidationError, match="pays nothing"):
            Params(subject_kind="monkey", reward={"by_outcome": {}})

    def test_a_scale_that_rounds_every_entry_away_is_refused(self):
        with pytest.raises(ValidationError, match="single pulse"):
            Params(
                subject_kind="monkey",
                reward={"by_outcome": {"HIT": {"n_pulses": 1}}, "scale": 0.2},
            )

    def test_a_reward_block_without_a_kind_is_refused(self):
        with pytest.raises(ValidationError, match="no subject_kind"):
            Params(reward={"by_outcome": {"HIT": JUICE.model_dump()}})

    def test_an_unknown_kind_is_refused(self):
        with pytest.raises(ValidationError):
            Params(subject_kind="macaque")
        with pytest.raises(ConfigError, match="not one of human, monkey"):
            subject_kind_of({"subject_kind": "macaque"})

    def test_the_kind_reads_the_same_from_the_model_and_its_dump(self):
        params = monkey()
        assert subject_kind_of(params) is SubjectKind.MONKEY
        assert subject_kind_of(params.model_dump(mode="json")) is SubjectKind.MONKEY
        assert subject_kind_of(Params()) is None
        assert subject_kind_of({}) is None

    def test_only_a_human_closes_the_line(self):
        assert opens_reward_line(human()) is False
        assert opens_reward_line(monkey()) is True
        assert opens_reward_line(Params()) is True


class TestPolicy:
    def test_a_human_task_pays_nothing_even_when_its_class_pays(self):
        assert PayingClassTask(human()).reward is None

    def test_a_monkey_task_pays_its_params_block_not_its_class(self):
        block = {"by_outcome": {"MISS": {"n_pulses": 1, "pulse_ms": 50, "inter_pulse_ms": 0}}}
        task = PayingClassTask(monkey(**block))
        assert task.reward is not None
        assert set(task.reward.by_outcome) == {"MISS"}

    def test_undeclared_params_keep_the_class_policy(self):
        assert PayingClassTask(Params()).reward is PayingClassTask.reward
        assert OutcomeTask(Params()).reward is None

    def test_a_misspelt_outcome_is_refused_when_the_task_is_built(self):
        with pytest.raises(ConfigError, match="HTI.*does not declare"):
            OutcomeTask(monkey(by_outcome={"HTI": JUICE.model_dump()}))

    def test_reward_for_is_the_same_rule_outside_a_task(self):
        names = OUTCOMES.names
        assert reward_for(PayingClassTask.reward, human(), names) is None
        assert reward_for(None, monkey(), names) == monkey().reward

    def test_a_human_task_that_asks_for_mid_trial_drops_is_refused(self):
        class Pursuit(OutcomeTask):
            name = "pursuit"
            mid_trial_reward = True

        with pytest.raises(ConfigError, match="mid_trial_reward = True.*subject_kind: human"):
            Pursuit(human())


# ----------------------------------------------------------------------
# Human sessions
# ----------------------------------------------------------------------


class TestHumanSession:
    def test_the_lab_line_is_never_opened_and_nothing_is_paid(self, tmp_path, daq):
        runner = build(tmp_path, PayingClassTask(human()))
        # Nothing to deliver through, and nothing behind the `r` key.
        assert runner._reward is None
        assert runner._engine._on_manual_reward is None
        runner.run()

        assert daq.tasks == [] and daq.zeroed == []  # no NI-DAQ task was ever created
        written = rows(tmp_path)
        assert [row["outcome"] for row in written] == PLAN
        assert all(row["subject_kind"] == "human" for row in written)
        assert all(row.get("rewarded", "") == "" for row in written)
        assert events(tmp_path, "REWARD") == []
        assert events(tmp_path, "NO_REWARD") == []

    def test_session_json_and_log_say_the_line_was_closed(self, tmp_path, daq):
        build(tmp_path, OutcomeTask(human())).run()
        log_text = next(tmp_path.rglob("*session.log")).read_text(encoding="utf-8")
        assert "subject kind: human" in log_text
        assert "reward nidaq (closed: human subject)" in log_text
        record = card(tmp_path)
        assert record["subject_kind"] == "human"
        assert record["reward"] == {
            "line_open": False,
            "backend": None,
            "line": None,
            "voltage": None,
            "policy": None,
            "volumes": None,
        }

    def test_a_dispenser_handed_in_is_refused(self, tmp_path):
        with pytest.raises(ConfigError, match="human.*handed a reward dispenser"):
            build(tmp_path, OutcomeTask(human()), reward=SimulatedReward())
        assert not list(tmp_path.rglob("session.json"))


# ----------------------------------------------------------------------
# Monkey sessions
# ----------------------------------------------------------------------


class TestMonkeySession:
    def test_juice_goes_out_on_exactly_the_paying_trials(self, tmp_path, daq):
        build(tmp_path, OutcomeTask(monkey())).run()

        written = rows(tmp_path)
        assert [row["outcome"] for row in written] == PLAN
        assert all(row["subject_kind"] == "monkey" for row in written)
        paid = [row["trial_index"] for row in written if row["outcome"] == "HIT"]
        assert [row["trial_index"] for row in written if row["rewarded"] == "True"] == paid
        # One analog-output task per paying trial, and none for a miss.
        assert len(daq.tasks) == PLAN.count("HIT")
        assert [e["trial_index"] for e in events(tmp_path, "REWARD")] == paid
        assert len(events(tmp_path, "NO_REWARD")) == PLAN.count("MISS")

    def test_each_delivery_is_the_configured_train_on_the_rig_line(self, tmp_path, daq):
        pulses = RewardPulses(n_pulses=3, pulse_ms=120, inter_pulse_ms=80)
        line = RewardHwConfig(backend="nidaq", device="Dev2", channel="ao1", voltage=4.5)
        task = OutcomeTask(monkey(by_outcome={"HIT": pulses.model_dump()}))
        build(tmp_path, task, reward_line=line).run()

        assert daq.tasks, "no delivery reached the fake NI-DAQ"
        for ao in daq.tasks:
            assert ao.channels == [
                {"name": "Dev2/ao1", "min_val": 0.0, "max_val": 10.0, "units": "VOLTS"}
            ]
            assert ao.clock["rate"] == SAMPLE_RATE_HZ == 1000
            assert ao.clock["mode"] == "FINITE"
            samples = np.asarray(ao.written)
            assert ao.clock["samples"] == len(samples)
            assert ao.auto_start is True and ao.waited and ao.stopped and ao.closed
            # The train, sample by sample at 1 kHz: 120 ms at 4.5 V, 80 ms at
            # 0 V, three times; ends at 0 V so the valve closes.
            np.testing.assert_array_equal(samples, build_reward_waveform(4.5, pulses))
            on = samples > 0
            edges = np.flatnonzero(np.diff(on.astype(int)))
            widths_ms = np.diff(np.concatenate([[-1], edges]))[0::2]
            assert list(widths_ms) == [120, 120, 120]
            assert int(on.sum()) == 3 * 120
            assert len(samples) == 3 * (120 + 80)
            assert samples[-1] == 0.0

    def test_the_default_train_matches_realtime_rdk_give_reward(self, tmp_path, daq):
        # realtime-rdk's give_reward (mib_staircase.py, 2025-09): Dev1/ao0,
        # 5 V, 1 kHz finite buffer, 2 pulses of 200 ms with 200 ms between.
        build(tmp_path, OutcomeTask(monkey())).run()
        reference = np.tile(np.concatenate([np.full(200, 5.0), np.zeros(200)]), 2)
        assert daq.tasks
        for ao in daq.tasks:
            assert ao.channels[0]["name"] == "Dev1/ao0"
            np.testing.assert_array_equal(np.asarray(ao.written), reference)

    def test_session_json_records_the_line_and_the_policy(self, tmp_path, daq):
        build(tmp_path, OutcomeTask(monkey())).run()
        record = card(tmp_path)
        assert record["subject_kind"] == "monkey"
        assert record["reward"]["line_open"] is True
        assert record["reward"]["backend"] == "nidaq"
        assert record["reward"]["line"] == "Dev1/ao0"
        assert record["reward"]["voltage"] == 5.0
        assert record["reward"]["policy"]["by_outcome"] == {"HIT": JUICE.model_dump()}

    def test_a_monkey_session_has_no_instruction_screen(self, tmp_path, daq):
        assert build(tmp_path / "h", ReadingTask(human()))._instructions == "Look at the dot."
        assert build(tmp_path / "m", ReadingTask(monkey()))._instructions is None
        given = build(tmp_path / "c", ReadingTask(monkey()), instructions="Read me")
        assert given._instructions is None

    def test_run_on_a_rig_with_no_line_is_refused_before_anything_is_written(self, tmp_path):
        with pytest.raises(ConfigError, match="subject_kind: monkey.*rig has none"):
            build(tmp_path, OutcomeTask(monkey()), reward_line=None)
        assert not list(tmp_path.rglob("session.json"))


# ----------------------------------------------------------------------
# What each mode does with the line
# ----------------------------------------------------------------------


class Spy:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] | None = None
        self.runner = types.SimpleNamespace(setup_notes=[])

    def __call__(self, **kwargs):
        self.kwargs = kwargs
        return self.runner


def mode_build(tmp_path: Path, mode: Mode, task: Task, reward_line: RewardHwConfig | None):
    spy = Spy()
    build_mode_session(
        mode,
        rig=RigConfig(
            monitor=MONITOR,
            data_root=tmp_path / "data",
            devices=DevicesConfig(reward=reward_line),
            display=DisplayConfig(),
        ),
        task=task,
        subject="t01",
        session=1,
        build_session=spy,
    )
    assert spy.kwargs is not None
    return spy.kwargs["rig"], spy.runner.setup_notes


class TestModes:
    @pytest.mark.parametrize("mode", [Mode.TEST, Mode.SIMULATE])
    def test_a_rehearsal_stands_a_simulated_line_in_for_a_monkey(self, tmp_path, mode):
        rig_used, notes = mode_build(tmp_path, mode, OutcomeTask(monkey()), None)
        assert rig_used.devices.reward == RewardHwConfig(backend="simulated")
        assert any("subject_kind is monkey" in note for note in notes)

    def test_run_mode_does_not_stand_one_in(self, tmp_path):
        rig_used, _ = mode_build(tmp_path, Mode.RUN, OutcomeTask(monkey()), None)
        assert rig_used.devices.reward is None  # build_session refuses it

    @pytest.mark.parametrize("mode", [Mode.RUN, Mode.TEST, Mode.SIMULATE])
    def test_a_human_session_says_the_line_stays_closed(self, tmp_path, mode):
        _, notes = mode_build(tmp_path, mode, OutcomeTask(human()), LAB_LINE)
        assert any("reward: closed" in note for note in notes)

    def test_a_human_rehearsal_on_a_bare_rig_gets_no_stand_in(self, tmp_path):
        rig_used, _ = mode_build(tmp_path, Mode.TEST, OutcomeTask(human()), None)
        assert rig_used.devices.reward is None


class TestUndeclared:
    """Params that do not say keep the rule of 2.11 and before."""

    def test_a_paying_class_still_pays_on_a_rig_with_a_line(self, tmp_path, daq):
        build(tmp_path, PayingClassTask(Params())).run()
        assert len(daq.tasks) == PLAN.count("HIT")
        # No new column: a run of undeclared params writes what it always did.
        assert all("subject_kind" not in row for row in rows(tmp_path))
        assert card(tmp_path)["subject_kind"] is None


# ----------------------------------------------------------------------
# A small reward on a device fault, settable to none
# ----------------------------------------------------------------------


class TestFaultReward:
    def test_on_fault_pays_its_pulses_and_zero_pulses_pays_nothing(self):
        one = monkey(by_outcome={"HIT": JUICE.model_dump()}, on_fault={"n_pulses": 1})
        assert one.reward is not None
        assert one.reward.pulses_for_fault() == RewardPulses(n_pulses=1)
        none = monkey(by_outcome={"HIT": JUICE.model_dump()}, on_fault={"n_pulses": 0})
        assert none.reward is not None and none.reward.pulses_for_fault() is None


# ----------------------------------------------------------------------
# Reward in µL, from the rig's measured calibration
# ----------------------------------------------------------------------


def rig_file(tmp_path: Path, reward: RewardHwConfig | None = LAB_LINE) -> Path:
    path = tmp_path / "rig-lab.yaml"
    line = (
        f"  reward: {{backend: {reward.backend}, device: {reward.device}, "
        f"channel: {reward.channel}, voltage: {reward.voltage}}}\n"
        if reward is not None
        else ""
    )
    path.write_text(
        "monitor: {width_px: 1920, height_px: 1080, width_cm: 53.0, distance_cm: 57.0,"
        " refresh_rate_hz: 60.0}\n"
        "display: {backend: simulated}\n"
        f"devices:\n{line}"
        f"data_root: {tmp_path / 'data'}\n",
        encoding="utf-8",
    )
    return path


def build_on_file(path: Path, task: Task, **kwargs):
    return build_session(
        rig=path,
        subject="t01",
        session=1,
        run=1,
        task=task,
        seed=1,
        iti=Duration(ms=0),
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20261008",
        **kwargs,
    )


def measured(path: Path, *, pulse_ms=200, ul=120.0, line="Dev1/ao0", voltage=5.0):
    return record_reward_calibration(
        path,
        {
            "pulse_ms": pulse_ms,
            "ul_per_pulse": ul,
            "line": line,
            "voltage": voltage,
            "measured_at": "2026-10-08T12:00:00+00:00",
        },
    )


class TestCalibrationFile:
    def test_a_new_measurement_replaces_a_width_and_keeps_the_old_one(self, tmp_path):
        path = rig_file(tmp_path)
        measured(path, ul=100.0)
        measured(path, ul=120.0)
        measured(path, pulse_ms=50, ul=20.0)
        stored = load_reward_calibration(path)
        assert stored is not None
        assert stored["widths"][200]["ul_per_pulse"] == 120.0
        assert stored["widths"][200]["previous"][0]["ul_per_pulse"] == 100.0
        assert stored["widths"][50]["ul_per_pulse"] == 20.0
        assert reward_calibration_path(path).name == "rig-lab.reward.yaml"

    def test_only_the_same_width_line_and_voltage_count(self, tmp_path):
        path = rig_file(tmp_path)
        measured(path)
        stored = load_reward_calibration(path)
        assert ul_per_pulse(stored, pulse_ms=200, line="Dev1/ao0", voltage=5.0)
        assert ul_per_pulse(stored, pulse_ms=150, line="Dev1/ao0", voltage=5.0) is None
        assert ul_per_pulse(stored, pulse_ms=200, line="Dev1/ao1", voltage=5.0) is None
        assert ul_per_pulse(stored, pulse_ms=200, line="Dev1/ao0", voltage=4.0) is None
        assert load_reward_calibration(tmp_path / "rig-none.yaml") is None


class TestRewardInMicrolitres:
    def asking(self, ul: float = 250.0) -> Params:
        return monkey(by_outcome={"HIT": {"volume_ul": ul, "pulse_ms": 200}})

    def test_a_volume_becomes_pulses_from_the_measured_width(self, tmp_path, daq):
        path = rig_file(tmp_path)
        measured(path, ul=120.0)
        runner = build_on_file(path, OutcomeTask(self.asking(250.0)))
        policy = runner._payer.policy
        assert policy is not None
        assert policy.by_outcome["HIT"].n_pulses == 2  # 250 / 120, rounded
        runner.run()
        assert len(daq.tasks) == PLAN.count("HIT")
        assert all(sum(np.asarray(ao.written) > 0) == 2 * 200 for ao in daq.tasks)
        volumes = card(tmp_path)["reward"]["volumes"]["HIT"]
        assert volumes["n_pulses"] == 2 and volumes["ul_per_pulse"] == 120.0
        assert volumes["ul"] == 240.0 and volumes["volume_ul_asked"] == 250.0

    def test_a_volume_with_no_measurement_is_refused(self, tmp_path):
        with pytest.raises(ConfigError, match="no measured µL per 200 ms pulse"):
            build_on_file(rig_file(tmp_path), OutcomeTask(self.asking()))

    def test_a_measurement_on_another_line_is_not_used(self, tmp_path):
        path = rig_file(tmp_path)
        measured(path, line="Dev2/ao0")
        with pytest.raises(ConfigError, match="no measured"):
            build_on_file(path, OutcomeTask(self.asking()))

    def test_pulses_given_as_a_count_show_their_measured_volume(self, tmp_path, daq):
        path = rig_file(tmp_path)
        measured(path, ul=120.0)
        build_on_file(path, OutcomeTask(monkey())).run()
        volumes = card(tmp_path)["reward"]["volumes"]["HIT"]
        assert volumes == {
            "n_pulses": 2,
            "pulse_ms": 200,
            "volume_ul_asked": None,
            "ul_per_pulse": 120.0,
            "ul": 240.0,
            "measured_at": "2026-10-08T12:00:00+00:00",
            # This entry records no inter_pulse_ms: accepted for
            # compatibility, not called measured at the reward's spacing.
            "calibration_spacing": "not_recorded",
        }

    def test_with_nothing_measured_the_record_claims_no_volume(self, tmp_path, daq):
        build_on_file(rig_file(tmp_path), OutcomeTask(monkey())).run()
        volumes = card(tmp_path)["reward"]["volumes"]["HIT"]
        assert volumes["ul_per_pulse"] is None and volumes["ul"] is None


class TestCalibrationTargetReward:
    @pytest.mark.parametrize("procedure", ["calibration", "validation"])
    def test_a_failed_startup_target_stops_the_walk_and_session(
        self, tmp_path, monkeypatch, procedure
    ):
        class TargetTracker(FreshScriptedTracker):
            def set_calibration_target_hook(self, hook):
                self.on_target = hook

            def calibrate(self):
                if procedure == "calibration":
                    self.on_target(1)
                    self.on_target(2)

        class FailingPump(SimulatedReward):
            def deliver(self, pulses):
                self.deliveries.append(pulses)
                raise RewardUncertainError("delivery could not be confirmed")

        clock = FakeClock()
        tracker = TargetTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock)
        pump = FailingPump()
        task = OutcomeTask(monkey(by_outcome={"HIT": JUICE}, on_calibration_target=JUICE))
        runner = build(tmp_path, task, clock=clock, tracker=tracker, reward=pump)
        startup = StartupCalibration(
            monitor=runner._eyetracker,
            tracker=tracker,
            cfg=EyeTrackerConfig(backend="viewpixx"),
            screen_monitor=MONITOR,
            ledger=CalibrationLedger(tmp_path / "ledger.jsonl"),
            subject="t01",
            session=1,
            show=lambda *_: None,
            poll_keys=list,
        )
        monkeypatch.setattr(StartupCalibration, "_key", lambda self: "return")
        runner._startup_calibration = startup

        with pytest.raises(SessionError, match=f"{procedure} target 1.*Check the pump"):
            runner.run()
        assert tracker.on_target is None
        assert pump.deliveries == [JUICE]
        assert not events(tmp_path, "TRIAL_START")
        assert not events(tmp_path, "REWARD")
        [failure] = events(tmp_path, "REWARD_FAILED")
        payload = json.loads(failure["payload_json"])
        assert (payload["procedure"], payload["target_index"], payload["uncertain"]) == (
            procedure,
            1,
            True,
        )
        if procedure == "validation":
            [validation] = events(tmp_path, "VALIDATION")
            validation_payload = json.loads(validation["payload_json"])
            assert validation_payload["aborted"] is True
            assert validation_payload["n_targets"] == 1
            assert validation_payload["targets"][0]["error_deg"] == pytest.approx(0.0)

    @pytest.mark.parametrize("with_curriculum", [False, True])
    def test_target_only_rewards_require_a_tracker(self, tmp_path, with_curriculum):
        task = OutcomeTask(monkey(on_calibration_target=JUICE))
        curriculum = (
            Curriculum(stages=[Stage(name="silent", reward_scale=0), Stage(name="paid")])
            if with_curriculum
            else None
        )
        with pytest.raises(
            ConfigError, match="reward.on_calibration_target.*requires an eye tracker"
        ):
            build(tmp_path, task, curriculum=curriculum)

    def test_trial_and_target_rewards_can_share_a_config_on_a_trackerless_rig(self, tmp_path, daq):
        task = OutcomeTask(monkey(by_outcome={"HIT": JUICE}, on_calibration_target=JUICE))
        build(tmp_path, task).run()
        payloads = [json.loads(row["payload_json"]) for row in events(tmp_path, "REWARD")]
        assert [pay["outcome"] for pay in payloads] == ["HIT"] * PLAN.count("HIT")

    def test_a_curriculum_stage_that_only_pays_targets_requires_a_tracker(self, tmp_path):
        trial_reward = JUICE.model_copy(update={"n_pulses": 1})
        task = OutcomeTask(monkey(by_outcome={"HIT": trial_reward}, on_calibration_target=JUICE))
        curriculum = Curriculum(stages=[Stage(name="full"), Stage(name="half", reward_scale=0.5)])
        with pytest.raises(
            ConfigError, match="reward.on_calibration_target.*requires an eye tracker"
        ):
            build(tmp_path, task, curriculum=curriculum, reward=SimulatedReward())

    @pytest.mark.parametrize("enabled", [True, False])
    def test_the_task_controls_calibration_and_validation_pay_separately_from_trials(
        self, tmp_path, daq, enabled
    ):
        path = rig_file(tmp_path)
        measured(path, pulse_ms=50, ul=20.0)
        clock = FakeClock()

        class TargetTracker(FreshScriptedTracker):
            def set_calibration_target_hook(self, hook):
                self.on_target = hook

            def calibrate(self):
                if getattr(self, "on_target", None) is not None:
                    self.on_target(1)

        # The gaze hits the centre target in validation and misses the rest.
        tracker = TargetTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock)
        target_reward = {"volume_ul": 20.0, "pulse_ms": 50} if enabled else None
        # Paid by the error, the rule before 3.24: only the centre target.
        task = OutcomeTask(
            monkey(
                by_outcome={"HIT": JUICE},
                on_calibration_target=target_reward,
                validation_pays="within_limit",
            )
        )
        runner = build_on_file(path, task, clock=clock, tracker=tracker)
        runner._eyetracker.calibrate()  # also runs the configured post-calibration validation
        assert tracker.on_target is None
        runner.run()

        payloads = [json.loads(row["payload_json"]) for row in events(tmp_path, "REWARD")]
        targets = [pay for pay in payloads if "procedure" in pay]
        assert [(pay["procedure"], pay["target_index"]) for pay in targets] == (
            [("calibration", 1), ("validation", 1)] if enabled else []
        )
        for pay in targets:
            assert pay["pulses"]["n_pulses"] == 1  # 20 µL / 20 µL per pulse
            assert pay["pulses"]["pulse_ms"] == 50
        assert [pay["pulses"] for pay in payloads if "outcome" in pay] == [
            JUICE.model_dump()
        ] * PLAN.count("HIT")
        actual_open_ms = [int(sum(np.asarray(ao.written) > 0)) for ao in daq.tasks]
        assert actual_open_ms == ([50, 50] if enabled else []) + [
            JUICE.n_pulses * JUICE.pulse_ms
        ] * PLAN.count("HIT")
        reward = card(tmp_path)["reward"]
        assert reward["delivered"]["trials_paid"] == PLAN.count("HIT")
        assert reward["delivered"]["by_kind"]["calibration"]["deliveries"] == len(targets)
        if enabled:
            assert reward["volumes"]["on_calibration_target"]["ul"] == 20.0

    def target_session(self, tmp_path, **reward: Any):
        """A session whose gaze sits on the centre target: stable on every
        validation target, and far off all but the first."""
        clock = FakeClock()
        tracker = FreshScriptedTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock)
        pump = SimulatedReward()
        task = OutcomeTask(monkey(by_outcome={"HIT": JUICE}, **reward))
        runner = build(tmp_path, task, clock=clock, tracker=tracker, reward=pump)
        return runner, pump

    def target_rewards(self, tmp_path) -> list[dict[str, Any]]:
        payloads = [json.loads(row["payload_json"]) for row in events(tmp_path, "REWARD")]
        return [pay for pay in payloads if "procedure" in pay]

    def test_validation_pays_each_stable_fixation_whatever_its_error(self, tmp_path):
        runner, pump = self.target_session(tmp_path, on_calibration_target=JUICE)
        result = runner._eyetracker.validate()
        runner.run()
        # Failed on accuracy, and every target was looked at steadily: all paid.
        assert not result.accepted and result.n_missed == 0
        assert result.max_error_deg > 5.0
        assert [
            (pay["procedure"], pay["target_index"], pay["accepted"])
            for pay in self.target_rewards(tmp_path)
        ] == [("validation", index, "auto") for index in range(1, 6)]

    def test_within_limit_pays_only_the_target_inside_the_limit(self, tmp_path):
        runner, pump = self.target_session(
            tmp_path, on_calibration_target=JUICE, validation_pays="within_limit"
        )
        runner._eyetracker.validate()
        runner.run()
        assert [pay["target_index"] for pay in self.target_rewards(tmp_path)] == [1]

    def test_the_file_can_keep_paying_when_measured(self, tmp_path):
        runner, _ = self.target_session(
            tmp_path, on_calibration_target=JUICE, accept_pays="measured"
        )
        assert runner._eyetracker.accept_pays == "measured"
        runner._eyetracker.validate()
        runner.run()
        paid = self.target_rewards(tmp_path)
        assert len(paid) == 5 and {pay["accept_pays"] for pay in paid} == {"measured"}
        assert card(tmp_path)["reward"]["policy"]["accept_pays"] == "measured"

    @pytest.mark.parametrize("amount", ["on_calibration_target", "on_validation_target"])
    def test_the_press_default_reaches_the_walk_the_record_and_the_card(self, tmp_path, amount):
        runner, _ = self.target_session(tmp_path, **{amount: JUICE})
        assert runner._eyetracker.accept_pays == "press"
        runner._eyetracker.validate()
        runner._eyetracker.drift_correct()
        runner.run()
        paid = self.target_rewards(tmp_path)
        # Five validation targets, and nothing for the drift correction's.
        assert [pay["procedure"] for pay in paid] == ["validation"] * 5
        assert {pay["accept_pays"] for pay in paid} == {"press"}
        assert card(tmp_path)["reward"]["policy"]["accept_pays"] == "press"
        snapshot = yaml.safe_load(next(tmp_path.rglob("*config_snapshot.yaml")).read_text())
        assert snapshot["config"]["task_params"]["reward"]["accept_pays"] == "press"

    @pytest.mark.parametrize(
        ("kind", "mode", "effective"),
        [
            ("human", None, "measured"),
            ("monkey", None, "measured"),
            ("monkey", "measured", "measured"),
            ("monkey", "press", "press"),
        ],
    )
    def test_an_unpaid_manual_validation_keeps_the_post_press_verdict(
        self, tmp_path, monkeypatch, kind, mode, effective
    ):
        monkeypatch.setattr(
            "alhazen.session.eyetracker.validate", partial(validate, targets=[(0.0, 0.0)])
        )
        clock = FakeClock()
        leaves_at = float("inf")

        class MovingTracker(FreshScriptedTracker):
            def get_gaze(self):
                return GazeSample(
                    gx=960.0 if clock.now() < leaves_at else 1260.0, gy=540.0, t=clock.now()
                )

        tracker = MovingTracker([], clock)
        params = human() if kind == "human" else monkey(by_outcome={"HIT": JUICE}, accept_pays=mode)
        runner = build(
            tmp_path,
            OutcomeTask(params),
            tracker=tracker,
            clock=clock,
            reward=SimulatedReward() if kind == "monkey" else None,
        )
        monitor = runner._eyetracker
        assert monitor.accept_pays == effective
        pressed_at = clock.now() + 1.0
        leaves_at = pressed_at + 0.04
        pressed = False

        def keys():
            nonlocal pressed
            if clock.now() >= pressed_at and not pressed:
                pressed = True
                return ["space"]
            return []

        monkeypatch.setattr(monitor, "_poll_keys", keys)
        result = monitor.validate(advance="manual")
        assert result.n_missed == 0
        # The 4.2.0 window is off-target and fails. An explicit press takes
        # the same trace's stable pre-press window, which passes.
        assert result.accepted is (effective == "press")
        assert (
            result.targets[0].error_deg > 2.0
            if effective == "measured"
            else (result.targets[0].error_deg == pytest.approx(0.0))
        )
        runner.run()
        assert self.target_rewards(tmp_path) == []
        log_text = next(tmp_path.rglob("*session.log")).read_text(encoding="utf-8")
        assert log_text.count(f"accept_pays: {effective} (no target rewards)") == 1
        if kind == "monkey":
            assert card(tmp_path)["reward"]["policy"]["accept_pays"] == effective

    @pytest.mark.parametrize(("mode", "effective"), [(None, "measured"), ("press", "press")])
    def test_no_dispenser_keeps_the_measured_default(self, tmp_path, mode, effective):
        class LegacyTask(OutcomeTask):
            reward = RewardPolicy(
                by_outcome={"HIT": JUICE}, on_calibration_target=JUICE, accept_pays=mode
            )

        clock = FakeClock()
        runner = build(
            tmp_path,
            LegacyTask(Params()),
            reward_line=None,
            clock=clock,
            tracker=FreshScriptedTracker([], clock),
        )
        assert runner._reward is None
        assert runner._eyetracker.accept_pays == effective
        runner.run()
        assert events(tmp_path, "REWARD") == []

    def test_validation_pays_its_own_amount_and_drift_correction_nothing(self, tmp_path):
        small = JUICE.model_copy(update={"n_pulses": 1})
        runner, pump = self.target_session(
            tmp_path, on_calibration_target=JUICE, on_validation_target=small
        )
        runner._eyetracker.validate()
        runner._eyetracker.drift_correct()
        runner.run()
        paid = self.target_rewards(tmp_path)
        assert [(pay["procedure"], pay["target_index"]) for pay in paid] == [
            ("validation", index) for index in range(1, 6)
        ]
        assert all(pay["pulses"]["n_pulses"] == 1 for pay in paid)
        assert pump.deliveries[:5] == [small] * 5

    def test_without_its_own_amount_validation_pays_the_calibration_amount(self, tmp_path):
        runner, pump = self.target_session(tmp_path, on_calibration_target=JUICE)
        runner._eyetracker.validate()
        runner.run()
        paid = self.target_rewards(tmp_path)
        assert [pay["procedure"] for pay in paid] == ["validation"] * 5
        assert all(pay["pulses"] == JUICE.model_dump(mode="json") for pay in paid)

    def test_a_drift_correction_pays_no_target(self, tmp_path):
        runner, pump = self.target_session(tmp_path, on_calibration_target=JUICE)
        runner._eyetracker.drift_correct()
        runner.run()
        assert self.target_rewards(tmp_path) == []

    def test_a_validation_amount_alone_pays_validation_and_not_calibration(self, tmp_path):
        class TargetTracker(FreshScriptedTracker):
            def set_calibration_target_hook(self, hook):
                self.on_target = hook

            def calibrate(self):
                if getattr(self, "on_target", None) is not None:
                    self.on_target(1, "manual")

        clock = FakeClock()
        tracker = TargetTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock)
        task = OutcomeTask(monkey(by_outcome={"HIT": JUICE}, on_validation_target=JUICE))
        runner = build(tmp_path, task, clock=clock, tracker=tracker, reward=SimulatedReward())
        runner._eyetracker.calibrate()  # and the validation after it
        runner.run()
        assert {pay["procedure"] for pay in self.target_rewards(tmp_path)} == {"validation"}

    def test_a_trackers_manual_accept_is_recorded_as_manual(self, tmp_path):
        class TargetTracker(FreshScriptedTracker):
            def set_calibration_target_hook(self, hook):
                self.on_target = hook

            def calibrate(self):
                if getattr(self, "on_target", None) is not None:
                    self.on_target(1, "manual")
                    self.on_target(2, "auto")

        clock = FakeClock()
        tracker = TargetTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock)
        task = OutcomeTask(monkey(by_outcome={"HIT": JUICE}, on_calibration_target=JUICE))
        runner = build(tmp_path, task, clock=clock, tracker=tracker, reward=SimulatedReward())
        runner._eyetracker.calibrate()
        runner.run()
        calibration = [
            pay for pay in self.target_rewards(tmp_path) if pay["procedure"] == "calibration"
        ]
        assert [(pay["target_index"], pay["accepted"]) for pay in calibration] == [
            (1, "manual"),
            (2, "auto"),
        ]

    def test_a_validation_amount_alone_requires_a_tracker(self, tmp_path):
        task = OutcomeTask(monkey(on_validation_target=JUICE))
        with pytest.raises(ConfigError, match="reward.on_validation_target.*requires an eye"):
            build(tmp_path, task)

    def test_a_monkey_file_may_pay_validation_targets_only(self):
        params = monkey(on_validation_target=JUICE)
        assert params.reward.pays_only_targets()
        with pytest.raises(ValueError, match="on_validation_target.*single pulse"):
            monkey(on_validation_target=JUICE, scale=0.1)

    def test_an_unmeasured_validation_volume_names_the_entry(self, tmp_path):
        task = OutcomeTask(monkey(on_validation_target={"volume_ul": 20.0, "pulse_ms": 50}))
        with pytest.raises(ConfigError, match="on_validation_target.*no measured"):
            build_on_file(rig_file(tmp_path), task)

    def test_the_session_card_lists_the_validation_amount(self, tmp_path, daq):
        path = rig_file(tmp_path)
        measured(path, pulse_ms=50, ul=20.0)
        clock = FakeClock()
        tracker = FreshScriptedTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock)
        task = OutcomeTask(
            monkey(
                by_outcome={"HIT": JUICE},
                on_validation_target={"volume_ul": 40.0, "pulse_ms": 50},
            )
        )
        build_on_file(path, task, clock=clock, tracker=tracker).run()
        assert card(tmp_path)["reward"]["volumes"]["on_validation_target"]["ul"] == 40.0

    def test_an_unmeasured_target_volume_names_the_entry(self, tmp_path):
        task = OutcomeTask(monkey(on_calibration_target={"volume_ul": 20.0, "pulse_ms": 50}))
        with pytest.raises(ConfigError, match="on_calibration_target.*no measured"):
            build_on_file(rig_file(tmp_path), task)

    @pytest.mark.parametrize(
        ("volume", "stage_scales", "expected_pulses"),
        [
            (40.0, None, None),
            (200.0, None, 2),
            (40.0, (0.0, 1.0), None),
            (40.0, (5.0,), 2),
            (40.0, (0.0, 5.0), 0),
            (40.0, (0.0,), 0),
        ],
    )
    def test_a_target_only_volume_is_checked_after_conversion(
        self, tmp_path, daq, volume, stage_scales, expected_pulses
    ):
        path = rig_file(tmp_path)
        measured(path, pulse_ms=50, ul=20.0)
        task = OutcomeTask(
            monkey(
                on_calibration_target={"volume_ul": volume, "pulse_ms": 50},
                scale=0.2,
                validation_pays="within_limit",
            )
        )
        clock = FakeClock()
        tracker = FreshScriptedTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock)
        curriculum = (
            Curriculum(
                stages=[
                    Stage(name=f"stage-{index}", reward_scale=scale)
                    for index, scale in enumerate(stage_scales)
                ]
            )
            if stage_scales is not None
            else None
        )
        if expected_pulses is None:
            with pytest.raises(
                ConfigError, match="none of its reward entries comes to a single pulse"
            ):
                build_on_file(path, task, clock=clock, tracker=tracker, curriculum=curriculum)
        else:
            runner = build_on_file(path, task, clock=clock, tracker=tracker, curriculum=curriculum)
            runner._eyetracker.validate()
            runner.run()
            payloads = [json.loads(row["payload_json"]) for row in events(tmp_path, "REWARD")]
            assert [pay["pulses"]["n_pulses"] for pay in payloads] == (
                [expected_pulses] if expected_pulses else []
            )

    def test_a_curriculum_can_start_in_a_stage_that_turns_off_rewards(self, tmp_path):
        task = OutcomeTask(monkey(on_calibration_target=JUICE))
        curriculum = Curriculum(stages=[Stage(name="no-reward", reward_scale=0)])
        pump = SimulatedReward()
        runner = build(tmp_path, task, curriculum=curriculum, reward=pump)
        runner.run()
        assert len(rows(tmp_path)) == len(PLAN)
        assert not pump.deliveries
