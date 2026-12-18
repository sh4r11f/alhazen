"""NI-DAQ reward: parity with a legacy rig's analog train, and the opt-in
digital line (docs/nidaq-reward.md).

Everything here runs against a fake ``nidaqmx``: it proves what alhazen asks
the driver for (the buffer, the clock, the order of writes, the level left
on the line), never what a device, a pump or a valve does with it.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from tests.unit.test_measure_jobs import FAILED, MEASURED, PASSED, Operator, builtin_job, rig, run
from tests.unit.test_subject_kind import OutcomeTask, build, human

import alhazen
from alhazen import RewardPulses
from alhazen.config.loader import load_rig
from alhazen.config.models import RewardHwConfig
from alhazen.config.reward_calibration import (
    load_reward_calibration,
    record_reward_calibration,
    ul_per_pulse_on,
)
from alhazen.core.trial import RewardRequest
from alhazen.devices.reward import (
    LEVEL_UNKNOWN,
    NidaqDigitalReward,
    NidaqReward,
    QueuedReward,
    SimulatedReward,
    build_digital_levels,
    build_reward_waveform,
    describe_train,
    make_reward,
)
from alhazen.errors import RewardError, RewardLatchedError, RewardUncertainError
from alhazen.modes.measure_jobs import Devices

# The legacy rig's analog reward: 10 V on ao0 at 1000 Hz, 100 samples high.
LEGACY = RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0", voltage=10.0)
# Its two profiles: 300 samples low after each pulse (the main task), or 100
# (the closed-loop variant).
MAIN, CLOSED_LOOP = 300, 100


def digital(**changes: Any) -> RewardHwConfig:
    fields: dict[str, Any] = {
        "backend": "nidaq",
        "output": "digital",
        "device": "Dev1",
        "channel": "port0/line3",
        "active_level": "low",
        "pulse_ms": 5,
        "inter_pulse_ms": 10,
        "rearm_ms": 10,
    }
    fields.update(changes)
    return RewardHwConfig(**{k: v for k, v in fields.items() if v is not ...})


TTL = RewardPulses(n_pulses=2, pulse_ms=5, inter_pulse_ms=10)
LINE = "Dev1/port0/line3"


# ----------------------------------------------------------------------
# The fake NI-DAQ driver
# ----------------------------------------------------------------------


class DaqError(Exception):
    pass


class FakeDaq:
    """A fake ``nidaqmx``: the level each line was last driven to, every
    buffer and write in order, and faults where a test asks for them.

    ``clocked`` is whether a digital line accepts a sample clock (hardware
    timing). ``fail`` maps a step (``"channel"``, ``"timing"``, ``"buffer"``,
    ``"done"``, ``"edge"``: the Nth single digital write of a train, counted
    from 1 across the fake's life; ``"safe"``: an on-demand write in a task
    that has written nothing else) to the exception raised there. ``lost``
    makes every operation fail, as an unplugged device does. ``hold`` keeps
    a clocked train running until ``release`` is set.
    """

    def __init__(self) -> None:
        self.clocked = True
        self.fail: dict[Any, BaseException] = {}
        self.lost = False
        self.hold = False
        self.release = threading.Event()
        self.running = threading.Event()
        self.level: dict[str, Any] = {}
        self.calls: list[tuple[str, Any]] = []
        self.buffers: list[dict[str, Any]] = []
        self.edges = 0
        self.safe = False

    def ops(self, name: str) -> list[Any]:
        return [detail for op, detail in self.calls if op == name]


class FakeTask:
    def __init__(self, daq: FakeDaq) -> None:
        self.daq = daq
        self.channel = ""
        self.kind = ""
        self.range: tuple[float, float] | None = None
        self.clock: dict[str, Any] | None = None
        self.wrote = False
        outer = self

        class _Ao:
            def add_ao_voltage_chan(self, name, min_val, max_val, units):
                outer._open(name, "ao")
                outer.range = (min_val, max_val)

        class _Do:
            def add_do_chan(self, name, line_grouping):
                outer._open(name, "do")

        class _Timing:
            def cfg_samp_clk_timing(self, rate, sample_mode, samps_per_chan):
                outer._check("timing")
                outer.clock = {"rate": rate, "mode": sample_mode, "samples": samps_per_chan}

        self.ao_channels = _Ao()
        self.do_channels = _Do()
        self.timing = _Timing()

    def _open(self, name: str, kind: str) -> None:
        self._check("channel")
        self.channel, self.kind = name, kind
        self.daq.calls.append(("channel", name))

    def _check(self, step: Any) -> None:
        if self.daq.lost:
            raise DaqError("device not found")
        error = self.daq.fail.get(step)
        if error is not None:
            raise error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def control(self, mode):
        self._check("verify")
        if self.kind == "do" and not self.daq.clocked:
            raise DaqError("sample clock not supported on this line")

    def write(self, data, auto_start=False):
        daq = self.daq
        if isinstance(data, list):
            self._check("buffer")
            if self.range is not None and not all(
                self.range[0] <= v <= self.range[1] for v in data
            ):
                raise DaqError("value outside the channel's range")
            daq.buffers.append(
                {
                    "channel": self.channel,
                    "data": list(data),
                    "clock": self.clock,
                    "auto_start": auto_start,
                }
            )
            daq.calls.append(("buffer", self.channel))
            self.wrote = True
            daq.level[self.channel] = data[-1]  # a finite task leaves its last sample
            return
        if self.kind == "ao" or daq.safe:
            self._check("safe")
        else:
            daq.edges += 1
            self._check(("edge", daq.edges))
        self.wrote = True
        daq.level[self.channel] = data
        daq.calls.append(("write", data))

    def is_task_done(self):
        self._check("done")
        if self.daq.hold and not self.daq.release.is_set():
            self.daq.running.set()
            return False
        return True

    def wait_until_done(self, timeout):
        self._check("done")
        if self.daq.hold:
            self.daq.running.set()
            assert self.daq.release.wait(5.0), "the test never released the train"

    def stop(self):
        self.daq.calls.append(("stop", self.channel))


@pytest.fixture
def ni(monkeypatch) -> FakeDaq:
    daq = FakeDaq()
    module = types.ModuleType("nidaqmx")
    constants = types.ModuleType("nidaqmx.constants")
    constants.AcquisitionType = SimpleNamespace(FINITE="FINITE")  # type: ignore[attr-defined]
    constants.VoltageUnits = SimpleNamespace(VOLTS="VOLTS")  # type: ignore[attr-defined]
    constants.LineGrouping = SimpleNamespace(CHAN_PER_LINE="CHAN_PER_LINE")  # type: ignore[attr-defined]
    constants.TaskMode = SimpleNamespace(TASK_VERIFY="VERIFY")  # type: ignore[attr-defined]
    module.Task = lambda: FakeTask(daq)  # type: ignore[attr-defined]
    module.DaqError = DaqError  # type: ignore[attr-defined]
    module.constants = constants  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nidaqmx", module)
    monkeypatch.setitem(sys.modules, "nidaqmx.constants", constants)
    # The digital backend's idle writes are made in tasks of their own
    # (_force_idle): marked, so a fault can be aimed at them or at an edge.
    original = NidaqDigitalReward._force_idle

    def force_idle(self, when):
        daq.safe = True
        try:
            return original(self, when)
        finally:
            daq.safe = False

    monkeypatch.setattr(NidaqDigitalReward, "_force_idle", force_idle)
    return daq


@pytest.fixture
def exits(monkeypatch) -> list[Any]:
    """What was registered to run at interpreter exit, instead of
    registering it with this test process."""
    registered: list[Any] = []
    monkeypatch.setattr("alhazen.devices.reward.atexit.register", registered.append)
    monkeypatch.setattr(
        "alhazen.devices.reward.atexit.unregister",
        lambda f: registered.remove(f) if f in registered else None,
    )
    return registered


def legacy_buffer(n_pulses: int, low: int, volts: float = 10.0) -> list[float]:
    """repmat([ones(100,1)*reward_voltage; zeros(low,1)], n_pulses, 1)"""
    return ([volts] * 100 + [0.0] * low) * n_pulses


# ----------------------------------------------------------------------
# Analog parity
# ----------------------------------------------------------------------


class TestAnalogParity:
    @pytest.mark.parametrize("low", [MAIN, CLOSED_LOOP])
    @pytest.mark.parametrize("n_pulses", [1, 2, 4])
    def test_the_legacy_buffer_is_written_exactly(self, ni, n_pulses, low):
        reward = NidaqReward(LEGACY)
        reward.deliver(RewardPulses(n_pulses=n_pulses, pulse_ms=100, inter_pulse_ms=low))
        (train,) = ni.buffers
        assert train["data"] == legacy_buffer(n_pulses, low)
        assert len(train["data"]) == n_pulses * (100 + low)
        assert train["channel"] == "Dev1/ao0"

    @pytest.mark.parametrize("low", [MAIN, CLOSED_LOOP])
    def test_it_is_a_finite_sample_clocked_task_at_1000_hz(self, ni, low):
        NidaqReward(LEGACY).deliver(RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=low))
        (train,) = ni.buffers
        assert train["clock"] == {"rate": 1000, "mode": "FINITE", "samples": 2 * (100 + low)}
        assert train["auto_start"] is True

    @pytest.mark.parametrize("low", [MAIN, CLOSED_LOOP, 0])
    def test_it_ends_at_zero_volts(self, ni, low):
        reward = NidaqReward(LEGACY)
        reward.deliver(RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=low))
        assert ni.buffers[0]["data"][-1] == 0.0 and ni.level["Dev1/ao0"] == 0.0
        assert reward.last_output["final_level"] == "0 V"
        reward.close()
        assert ni.level["Dev1/ao0"] == 0.0

    def test_the_manual_key_is_one_legacy_pulse(self, ni):
        NidaqReward(LEGACY).deliver(RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=MAIN))
        assert ni.buffers[0]["data"] == [10.0] * 100 + [0.0] * 300

    def test_the_builder_alone_matches(self):
        for low in (MAIN, CLOSED_LOOP):
            for n in (1, 2, 4):
                pulses = RewardPulses(n_pulses=n, pulse_ms=100, inter_pulse_ms=low)
                assert build_reward_waveform(10.0, pulses).tolist() == legacy_buffer(n, low)

    def test_the_channel_is_opened_for_zero_to_ten_volts(self, ni, monkeypatch):
        seen = []
        original = FakeTask._open

        def spy(task, name, kind):
            original(task, name, kind)
            seen.append(task)

        monkeypatch.setattr(FakeTask, "_open", spy)
        NidaqReward(LEGACY).deliver(RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=MAIN))
        assert seen[0].range == (0.0, 10.0)

    @pytest.mark.parametrize("volts", [10.5, 12.0, -5.0, 0.0, float("nan"), float("inf")])
    def test_a_voltage_outside_the_channel_range_is_refused(self, ni, volts):
        line = RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0", voltage=volts)
        with pytest.raises(RewardError, match="outside what the analog-output channel"):
            make_reward(line)
        assert ni.calls == [] and ni.buffers == []

    def test_the_train_read_back_from_the_buffer(self, ni):
        reward = NidaqReward(LEGACY)
        reward.deliver(RewardPulses(n_pulses=4, pulse_ms=100, inter_pulse_ms=MAIN))
        played = reward.last_output
        assert played["timing"] == "hardware" and played["n_pulses"] == 4
        assert played["pulse_ms"] == [100.0] * 4 and played["gap_ms"] == [300.0] * 3
        assert played["ends_at_rest"] is True


class TestARequestWhileATrainRuns:
    """The legacy rig stops the running buffer and starts the new one.
    alhazen does not: the train on the line is never cut short, and the new
    delivery follows it, whole (QueuedReward)."""

    @pytest.mark.timing
    def test_the_running_train_finishes_and_the_second_follows_whole(self, ni):
        ni.hold = True
        worker = QueuedReward(NidaqReward(LEGACY))
        first = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=MAIN)
        second = RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=MAIN)
        worker.submit(RewardRequest(pulses=first, reason="correct", frame=0))
        assert ni.running.wait(5.0)
        worker.submit(RewardRequest(pulses=second, reason="correct", frame=1))
        time.sleep(0.05)
        # While the first runs: one buffer, nothing stopped, nothing zeroed.
        assert len(ni.buffers) == 1 and ni.ops("stop") == [] and ni.ops("write") == []
        ni.hold = False
        ni.release.set()
        worker.wait_idle()
        assert [b["data"] for b in ni.buffers] == [legacy_buffer(2, MAIN), legacy_buffer(1, MAIN)]
        assert [done.error for done in worker.completed()] == [None, None]
        worker.close()

    @pytest.mark.timing
    def test_the_manual_key_waits_for_the_running_train_too(self, ni):
        ni.hold = True
        worker = QueuedReward(NidaqReward(LEGACY))
        train = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=MAIN)
        worker.submit(RewardRequest(pulses=train, reason="correct", frame=0))
        assert ni.running.wait(5.0)
        worker.submit_manual(RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=MAIN))
        time.sleep(0.05)
        assert len(ni.buffers) == 1 and ni.ops("stop") == []
        ni.hold = False
        ni.release.set()
        worker.wait_idle()
        assert [b["data"] for b in ni.buffers] == [legacy_buffer(2, MAIN), legacy_buffer(1, MAIN)]
        worker.close()


class TestAnalogSafety:
    def test_an_interrupt_mid_train_leaves_zero_volts_and_is_uncertain(self, ni):
        ni.fail["done"] = KeyboardInterrupt()
        reward = NidaqReward(LEGACY)
        with pytest.raises(RewardUncertainError) as caught:
            reward.deliver(RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=MAIN))
        assert caught.value.safe_write_succeeded is True
        assert ni.level["Dev1/ao0"] == 0.0 and reward.last_output["final_level"] == "0 V"

    def test_a_lost_device_is_uncertain_and_the_level_is_unknown(self, ni):
        reward = NidaqReward(LEGACY)
        ni.fail["done"] = DaqError("device removed")
        ni.fail["safe"] = DaqError("device removed")
        with pytest.raises(RewardUncertainError) as caught:
            reward.deliver(RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=MAIN))
        assert caught.value.safe_write_succeeded is False
        assert reward.last_output["final_level"] == LEVEL_UNKNOWN

    def test_an_uncertain_train_latches_and_is_never_played_again(self, ni):
        ni.fail["done"] = DaqError("device removed")
        worker = QueuedReward(NidaqReward(LEGACY))
        train = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=MAIN)
        with pytest.raises(RewardUncertainError):
            worker.deliver(train)
        assert worker.latched
        del ni.fail["done"]
        with pytest.raises(RewardLatchedError):
            worker.deliver(train)
        assert len(ni.buffers) == 1
        worker.close()


# ----------------------------------------------------------------------
# The digital line: configuration
# ----------------------------------------------------------------------


class TestDigitalConfig:
    def test_a_complete_line_loads(self):
        cfg = digital()
        assert cfg.digital and cfg.line == LINE and cfg.active_level == "low"

    @pytest.mark.parametrize(
        "missing", ["active_level", "pulse_ms", "inter_pulse_ms", "rearm_ms", "device", "channel"]
    )
    def test_every_field_is_required_and_none_has_a_default(self, missing):
        with pytest.raises(ValidationError, match=f"needs {missing}"):
            digital(**{missing: ...})

    def test_the_active_level_is_high_or_low_only(self):
        with pytest.raises(ValidationError):
            digital(active_level="active_low")

    @pytest.mark.parametrize("channel", ["ao0", "port0", "line3", "port0/line0:7", "dout3"])
    def test_the_channel_is_one_digital_line(self, channel):
        with pytest.raises(ValidationError, match="port<N>/line<M>"):
            digital(channel=channel)

    def test_the_rest_after_a_pulse_cannot_be_shorter_than_the_rearm_time(self):
        with pytest.raises(ValidationError, match="at least rearm_ms"):
            digital(inter_pulse_ms=50, rearm_ms=100)

    def test_a_zero_width_pulse_and_a_negative_rearm_are_refused(self):
        with pytest.raises(ValidationError, match="pulse_ms must be >= 1"):
            digital(pulse_ms=0)
        with pytest.raises(ValidationError, match="rearm_ms must be >= 0"):
            digital(rearm_ms=-1)

    def test_a_voltage_is_refused(self):
        with pytest.raises(ValidationError, match="no voltage setting"):
            digital(voltage=10.0)

    def test_its_fields_are_refused_on_an_analog_line(self):
        with pytest.raises(ValidationError, match="active_level belongs to an NI-DAQ digital"):
            RewardHwConfig(backend="nidaq", active_level="high")
        with pytest.raises(ValidationError, match="pulse_ms, rearm_ms belong to"):
            RewardHwConfig(backend="nidaq", pulse_ms=50, rearm_ms=100)

    def test_digital_is_refused_on_a_datapixx_gate(self):
        with pytest.raises(ValidationError, match="backend 'datapixx' has no such output"):
            RewardHwConfig(
                backend="datapixx",
                channel="dout0",
                polarity="active_low",
                pump={"model": "pump", "syringe_diameter_mm": 14.5, "rate_ul_per_min": 3000.0},
                output="digital",
            )

    def test_a_simulated_stand_in_keeps_the_line(self):
        stood_down = digital().model_copy(update={"backend": "simulated"})
        again = RewardHwConfig(**stood_down.model_dump())
        assert again.digital and isinstance(make_reward(again), SimulatedReward)

    def test_a_dumped_line_loads_again(self):
        assert RewardHwConfig(**digital().model_dump()) == digital()


class TestExistingRigsAreUnchanged:
    def test_an_analog_line_is_what_it_was(self, ni):
        old = RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0", voltage=5.0)
        assert old.output == "analog" and not old.digital
        assert old.calibration_identity() == {"backend": None, "polarity": None, "pump": None}
        assert RewardHwConfig(**old.model_dump()) == old
        assert type(make_reward(old)) is NidaqReward

    def test_the_default_line_is_what_it_was(self):
        cfg = RewardHwConfig(backend="nidaq")
        assert (cfg.device, cfg.channel, cfg.voltage, cfg.output) == ("Dev1", "ao0", 5.0, "analog")

    def test_every_shipped_rig_still_loads(self):
        root = Path(alhazen.__file__).resolve().parents[2]
        rigs = sorted(Path(alhazen.__file__).parent.glob("rigs/rig-*.yaml"))
        rigs += sorted((root / "examples").rglob("rig-*.yaml"))
        assert rigs
        for path in rigs:
            reward = load_rig(path).devices.reward
            assert reward is None or reward.output == "analog"

    def test_an_analog_calibration_still_matches_its_line(self, tmp_path):
        old = RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0", voltage=5.0)
        rig_file = tmp_path / "rig-test.yaml"
        record_reward_calibration(
            rig_file,
            {"pulse_ms": 200, "ul_per_pulse": 100.0, "line": "Dev1/ao0", "voltage": 5.0},
        )
        stored = load_reward_calibration(rig_file)
        assert ul_per_pulse_on(stored, pulse_ms=200, hardware=old) is not None


# ----------------------------------------------------------------------
# The digital line: arming, trains, idle
# ----------------------------------------------------------------------


class TestDigitalArming:
    def test_it_is_not_armed_without_an_active_level(self, ni, exits):
        bare = RewardHwConfig.model_construct(**(digital().model_dump() | {"active_level": None}))
        with pytest.raises(RewardError, match="not armed without active_level"):
            NidaqDigitalReward(bare)
        assert ni.calls == [] and exits == []

    @pytest.mark.parametrize("name", ["pulse_ms", "inter_pulse_ms", "rearm_ms"])
    def test_it_is_not_armed_without_its_timing(self, ni, exits, name):
        bare = RewardHwConfig.model_construct(**(digital().model_dump() | {name: None}))
        with pytest.raises(RewardError, match=f"not armed without {name}"):
            NidaqDigitalReward(bare)
        assert ni.calls == []

    @pytest.mark.parametrize(("active", "idle"), [("high", False), ("low", True)])
    def test_opening_drives_the_idle_level_first(self, ni, exits, active, idle):
        reward = make_reward(digital(active_level=active))
        assert isinstance(reward, NidaqDigitalReward)
        assert ni.calls[:2] == [("channel", LINE), ("write", idle)]
        assert ni.ops("write") == [idle] and ni.level[LINE] is idle
        assert reward.final_level == f"idle ({'HIGH' if idle else 'LOW'})"

    def test_a_line_that_cannot_be_driven_idle_is_not_opened(self, ni, exits):
        ni.fail["safe"] = DaqError("no such line")
        with pytest.raises(RewardError, match="could not be driven to its idle level"):
            make_reward(digital())
        assert exits == []

    def test_without_the_driver_it_says_so(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "nidaqmx", None)
        with pytest.raises(RewardError, match="nidaqmx is not installed"):
            make_reward(digital())


class TestDigitalBuilder:
    def test_active_low_rests_high(self):
        levels = build_digital_levels("low", RewardPulses(n_pulses=2, pulse_ms=3, inter_pulse_ms=2))
        assert levels == [False] * 3 + [True] * 2 + [False] * 3 + [True] * 2

    def test_active_high_rests_low(self):
        levels = build_digital_levels(
            "high", RewardPulses(n_pulses=1, pulse_ms=2, inter_pulse_ms=3)
        )
        assert levels == [True, True, False, False, False]

    @pytest.mark.parametrize("active", ["high", "low"])
    def test_a_train_with_no_gap_still_ends_at_rest(self, active):
        levels = build_digital_levels(
            active, RewardPulses(n_pulses=2, pulse_ms=2, inter_pulse_ms=0)
        )
        assert levels[-1] is (active == "low") and len(levels) == 5

    def test_a_buffer_reads_back_as_its_pulses(self):
        assert describe_train([True, True, False, False, False, True, True, False]) == {
            "n_pulses": 2,
            "pulse_ms": [2.0, 2.0],
            "gap_ms": [3.0],
            "samples": 8,
            "rate_hz": 1000,
            "ends_at_rest": True,
        }
        assert describe_train([True])["ends_at_rest"] is False


class TestDigitalHardwareTimed:
    @pytest.mark.parametrize(("active", "on"), [("high", True), ("low", False)])
    def test_the_train_is_one_finite_clocked_buffer_ending_idle(self, ni, exits, active, on):
        reward = make_reward(digital(active_level=active))
        assert reward.timing == "hardware"
        reward.deliver(TTL)
        (train,) = ni.buffers
        assert train["data"] == ([on] * 5 + [not on] * 10) * 2
        assert train["clock"] == {"rate": 1000, "mode": "FINITE", "samples": 30}
        assert train["channel"] == LINE and ni.level[LINE] is (not on)
        played = reward.last_output
        assert played["timing"] == "hardware" and played["n_pulses"] == 2
        assert played["pulse_ms"] == [5.0, 5.0] and played["gap_ms"] == [10.0]
        assert played["final_level"] == reward.final_level == f"idle ({'LOW' if on else 'HIGH'})"

    def test_the_probe_writes_nothing(self, ni, exits):
        make_reward(digital())
        assert ni.buffers == [] and ni.ops("write") == [True]  # the idle write alone


class TestDigitalSoftwareTimed:
    @pytest.fixture
    def soft(self, ni, exits) -> NidaqDigitalReward:
        ni.clocked = False
        reward = make_reward(digital())
        assert isinstance(reward, NidaqDigitalReward) and reward.timing == "software"
        return reward

    def test_each_edge_is_a_write_and_the_train_ends_idle(self, ni, soft):
        soft.deliver(TTL)
        # idle at open, then low/high per pulse (active low).
        assert ni.ops("write") == [True, False, True, False, True]
        assert ni.buffers == [] and ni.level[LINE] is True
        assert soft.final_level == "idle (HIGH)"

    @pytest.mark.timing
    def test_the_edges_are_measured_and_the_widths_are_at_least_commanded(self, ni, soft):
        soft.deliver(TTL)
        played = soft.last_output
        assert played["timing"] == "software" and played["n_pulses"] == 2
        assert len(played["pulses"]) == 2
        for edge in played["pulses"]:
            assert edge["rise"]["not_before"] <= edge["rise"]["not_after"]
            assert edge["rise"]["not_after"] <= edge["fall"]["not_before"]
            assert edge["fall"]["not_before"] <= edge["fall"]["not_after"]
        assert all(width >= 5.0 for width in played["pulse_ms"])
        assert all(gap >= 10.0 for gap in played["gap_ms"]) and len(played["gap_ms"]) == 1

    def test_the_trace_says_software_with_rise_and_fall_times(self, ni, soft):
        worker = QueuedReward(soft)
        worker.deliver(TTL)
        output = worker.last_record.timing["output"]
        assert output["timing"] == "software" and output["final_level"] == "idle (HIGH)"
        start = worker.last_record.timing["hardware_start"]
        first = output["pulses"][0]
        # On the session clock, like the rest of the trace.
        assert first["rise"]["not_before"] == pytest.approx(start["not_before"])
        assert set(first) == {"rise", "fall"}
        assert worker.last_record.timing["hardware_end"] is not None
        worker.close()

    def test_a_hardware_timed_trace_says_hardware(self, ni, exits):
        worker = QueuedReward(make_reward(digital()))
        worker.deliver(TTL)
        output = worker.last_record.timing["output"]
        assert output["timing"] == "hardware" and "pulses" not in output
        worker.close()

    def test_a_backend_that_describes_nothing_adds_nothing_to_the_trace(self):
        worker = QueuedReward(SimulatedReward())
        worker.deliver(TTL)
        assert "output" not in worker.last_record.timing
        worker.close()

    def test_another_pulse_than_the_rigs_is_refused_before_any_write(self, ni, soft):
        before = list(ni.calls)
        for other in (
            RewardPulses(n_pulses=1, pulse_ms=6, inter_pulse_ms=10),
            RewardPulses(n_pulses=1, pulse_ms=5, inter_pulse_ms=11),
        ):
            with pytest.raises(RewardError, match="nothing was written") as caught:
                soft.deliver(other)
            assert not isinstance(caught.value, RewardUncertainError)
        assert ni.calls == before

    @pytest.mark.timing
    def test_a_delivery_waits_out_the_rearm_time(self, ni, exits):
        ni.clocked = False
        reward = make_reward(digital(pulse_ms=2, inter_pulse_ms=30, rearm_ms=30))
        one = RewardPulses(n_pulses=1, pulse_ms=2, inter_pulse_ms=30)
        reward.deliver(one)
        fall = reward.last_output["pulses"][0]["fall"]["not_after"]
        reward.deliver(one)
        assert reward.last_output["pulses"][0]["rise"]["not_before"] - fall >= 0.030

    def test_an_empty_delivery_writes_nothing(self, ni, soft):
        before = list(ni.calls)
        soft.deliver(RewardPulses(n_pulses=0, pulse_ms=5, inter_pulse_ms=10))
        assert ni.calls == before


# ----------------------------------------------------------------------
# The digital line: faults, abort, close, exit
# ----------------------------------------------------------------------


class TestDigitalSafety:
    @pytest.fixture(params=["hardware", "software"])
    def reward(self, request, ni, exits) -> NidaqDigitalReward:
        ni.clocked = request.param == "hardware"
        made = make_reward(digital())
        assert isinstance(made, NidaqDigitalReward) and made.timing == request.param
        return made

    def _break(self, ni: FakeDaq, reward: NidaqDigitalReward, error: BaseException) -> None:
        """Fail the train once it is on the line."""
        if reward.timing == "hardware":
            ni.fail["done"] = error
        else:
            ni.fail[("edge", ni.edges + 2)] = error  # the first pulse's falling write

    def test_a_fault_mid_train_leaves_the_line_idle_and_is_uncertain(self, ni, reward):
        self._break(ni, reward, DaqError("write failed"))
        with pytest.raises(RewardUncertainError, match="commanded idle") as caught:
            reward.deliver(TTL)
        assert caught.value.safe_write_succeeded is True
        assert ni.level[LINE] is True and ni.calls[-1] == ("write", True)
        assert reward.final_level == reward.last_output["final_level"] == "idle (HIGH)"

    def test_an_interrupt_mid_train_leaves_the_line_idle(self, ni, reward):
        self._break(ni, reward, KeyboardInterrupt())
        with pytest.raises(RewardUncertainError):
            reward.deliver(TTL)
        assert ni.level[LINE] is True

    def test_a_lost_device_is_uncertain_and_the_level_is_unknown(self, ni, reward):
        self._break(ni, reward, DaqError("device removed"))
        ni.fail["safe"] = DaqError("device removed")
        with pytest.raises(RewardUncertainError, match="safe write FAILED") as caught:
            reward.deliver(TTL)
        assert caught.value.safe_write_succeeded is False
        assert reward.final_level == reward.last_output["final_level"] == LEVEL_UNKNOWN

    def test_a_device_lost_before_the_train_is_a_plain_failure(self, ni, reward):
        ni.lost = True
        with pytest.raises(RewardError) as caught:
            reward.deliver(TTL)
        assert not isinstance(caught.value, RewardUncertainError)
        assert ni.buffers == [] and reward.final_level == LEVEL_UNKNOWN

    def test_an_uncertain_train_latches_the_queue_and_is_never_retried(self, ni, reward):
        self._break(ni, reward, DaqError("write failed"))
        worker = QueuedReward(reward)
        with pytest.raises(RewardUncertainError):
            worker.deliver(TTL)
        assert worker.latched and "RewardUncertainError" in worker.fault
        ni.fail.clear()
        before = list(ni.calls)
        with pytest.raises(RewardLatchedError):
            worker.deliver(TTL)
        worker.submit(RewardRequest(pulses=TTL, reason="hold", frame=3))
        worker.wait_idle()
        assert ni.calls == before  # refused without touching the line
        assert worker.last_record.timing["hardware_end"] is None
        # Only the operator's reset lets the next one through.
        assert worker.reset_fault() is True
        worker.deliver(TTL)
        assert ni.level[LINE] is True
        worker.close()

    @pytest.mark.timing
    def test_an_abort_mid_train_leaves_the_line_idle(self, ni, exits):
        ni.clocked = False
        reward = make_reward(digital(pulse_ms=400, inter_pulse_ms=400, rearm_ms=100))
        long = RewardPulses(n_pulses=3, pulse_ms=400, inter_pulse_ms=400)
        caught: list[BaseException] = []

        def deliver() -> None:
            try:
                reward.deliver(long)
            except BaseException as error:
                caught.append(error)

        thread = threading.Thread(target=deliver)
        thread.start()
        while ni.level[LINE] is not False:  # the first pulse is on the line
            time.sleep(0.001)
        started = time.monotonic()
        reward.abort()
        thread.join(5.0)
        assert not thread.is_alive() and time.monotonic() - started < 0.3
        assert isinstance(caught[0], RewardUncertainError) and "aborted" in str(caught[0])
        assert ni.level[LINE] is True and reward.final_level == "idle (HIGH)"
        assert reward.last_output["n_pulses"] == 0  # no pulse was completed

    def test_an_abort_of_a_clocked_train_stops_waiting_and_leaves_idle(self, ni, exits):
        ni.hold = True
        reward = make_reward(digital())
        caught: list[BaseException] = []

        def deliver() -> None:
            try:
                reward.deliver(TTL)
            except BaseException as error:
                caught.append(error)

        thread = threading.Thread(target=deliver)
        thread.start()
        assert ni.running.wait(5.0)
        reward.abort()
        thread.join(5.0)
        assert not thread.is_alive() and isinstance(caught[0], RewardUncertainError)
        assert ni.calls[-1] == ("write", True) and ni.level[LINE] is True

    def test_an_abort_with_nothing_running_does_not_spoil_the_next_delivery(self, ni, reward):
        reward.abort()
        reward.deliver(TTL)
        assert ni.level[LINE] is True and reward.last_output["final_level"] == "idle (HIGH)"

    def test_close_drives_idle_once_and_refuses_what_follows(self, ni, reward, exits):
        reward.deliver(TTL)
        before = len(ni.ops("write"))
        reward.close()
        reward.close()
        assert len(ni.ops("write")) == before + 1 and ni.calls[-1] == ("write", True)
        assert exits == []  # nothing left to run at exit
        with pytest.raises(RewardError, match="is closed"):
            reward.deliver(TTL)

    def test_interpreter_exit_without_close_drives_idle(self, ni, reward, exits):
        reward.deliver(TTL)
        ni.level[LINE] = False  # whatever the line was left at
        (at_exit,) = exits
        at_exit()
        assert ni.level[LINE] is True and ni.calls[-1] == ("write", True)
        before = list(ni.calls)
        at_exit()
        reward.close()
        assert ni.calls == before

    @pytest.mark.timing
    def test_two_requests_at_once_are_played_one_after_the_other(self, ni, exits):
        ni.hold = True
        worker = QueuedReward(make_reward(digital()))
        worker.submit(RewardRequest(pulses=TTL, reason="first", frame=0))
        assert ni.running.wait(5.0)
        worker.submit(RewardRequest(pulses=TTL, reason="second", frame=1))
        time.sleep(0.05)
        assert len(ni.buffers) == 1  # the second waits; the first is not cut short
        ni.hold = False
        ni.release.set()
        worker.wait_idle()
        assert len(ni.buffers) == 2 and ni.level[LINE] is True
        assert [done.error for done in worker.completed()] == [None, None]
        worker.close()

    @pytest.mark.timing
    @pytest.mark.parametrize("clocked", [True, False])
    def test_a_pause_between_deliveries_touches_nothing(self, ni, exits, clocked):
        ni.clocked = clocked
        worker = QueuedReward(make_reward(digital()))
        worker.deliver(TTL)
        worker.wait_idle()
        paused = list(ni.calls)
        time.sleep(0.05)  # the session is paused: no trial, no request
        assert ni.calls == paused and ni.level[LINE] is True
        worker.deliver(TTL)  # resumed
        assert ni.level[LINE] is True and not worker.latched
        assert worker.last_record.timing["output"]["n_pulses"] == 2
        worker.close()
        assert ni.calls[-1] == ("write", True)


FAKE_DRIVER = """
import sys, types
module = types.ModuleType("nidaqmx")
constants = types.ModuleType("nidaqmx.constants")
ns = types.SimpleNamespace
constants.AcquisitionType = ns(FINITE=1)
constants.LineGrouping = ns(CHAN_PER_LINE=1)
constants.TaskMode = ns(TASK_VERIFY=1)
class DaqError(Exception): pass
class Task:
    def __init__(self):
        self.do_channels = ns(add_do_chan=lambda name, line_grouping: None)
        self.timing = ns(cfg_samp_clk_timing=lambda **kw: None)
    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def control(self, mode): raise DaqError("not clocked")
    def write(self, data, auto_start=False): print("write", data, flush=True)
module.Task, module.DaqError, module.constants = Task, DaqError, constants
sys.modules["nidaqmx"], sys.modules["nidaqmx.constants"] = module, constants
"""


class TestProcessExit:
    """A real interpreter, a fake driver: what reaches the line on the way
    out. A killed process, a lost link or power loss runs none of it."""

    def _run(self, body: str) -> list[str]:
        script = (
            FAKE_DRIVER
            + textwrap.dedent(
                """
            from alhazen.config.models import RewardHwConfig
            from alhazen.devices.reward import make_reward
            cfg = RewardHwConfig(backend="nidaq", output="digital", device="Dev1",
                                 channel="port0/line3", active_level="low", pulse_ms=5,
                                 inter_pulse_ms=10, rearm_ms=10)
            reward = make_reward(cfg)
            """
            )
            + textwrap.dedent(body)
        )
        done = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
        )
        return [line for line in done.stdout.splitlines() if line.startswith("write")]

    def test_exit_without_close_ends_idle(self):
        writes = self._run("print('write False (left active)', flush=True)\n")
        assert writes[0] == "write True" and writes[-1] == "write True" and len(writes) == 3

    def test_an_unhandled_exception_still_ends_idle(self):
        writes = self._run("raise SystemExit(3)\n")
        assert writes == ["write True", "write True"]

    def test_a_closed_line_is_not_written_again_at_exit(self):
        writes = self._run("reward.close()\n")
        assert writes == ["write True", "write True"]


# ----------------------------------------------------------------------
# Calibration, sessions that pay nothing
# ----------------------------------------------------------------------


class TestDigitalCalibration:
    def _stored(self, tmp_path, line: RewardHwConfig) -> dict[str, Any]:
        rig_file = tmp_path / "rig-test.yaml"
        record_reward_calibration(
            rig_file,
            {
                "pulse_ms": 5,
                "ul_per_pulse": 60.0,
                "line": line.line,
                "voltage": line.voltage,
                "inter_pulse_ms": 10,
                "pulses_per_train": 10,
                **line.calibration_identity(),
            },
        )
        stored = load_reward_calibration(rig_file)
        assert stored is not None
        return stored

    def test_a_measurement_on_the_line_gives_its_volume(self, tmp_path):
        stored = self._stored(tmp_path, digital())
        entry = ul_per_pulse_on(stored, pulse_ms=5, hardware=digital(), inter_pulse_ms=10)
        assert entry is not None and entry["ul_per_pulse"] == 60.0
        assert entry["backend"] == "nidaq_digital" and entry["active_level"] == "low"

    def test_the_other_polarity_or_rearm_time_was_never_measured(self, tmp_path):
        stored = self._stored(tmp_path, digital())
        assert ul_per_pulse_on(stored, pulse_ms=5, hardware=digital(active_level="high")) is None
        other = digital(inter_pulse_ms=20, rearm_ms=20)
        assert ul_per_pulse_on(stored, pulse_ms=5, hardware=other) is None

    def test_an_analog_measurement_is_not_one_of_a_digital_line(self, tmp_path):
        rig_file = tmp_path / "rig-test.yaml"
        record_reward_calibration(
            rig_file, {"pulse_ms": 5, "ul_per_pulse": 60.0, "line": LINE, "voltage": 5.0}
        )
        stored = load_reward_calibration(rig_file)
        assert ul_per_pulse_on(stored, pulse_ms=5, hardware=digital()) is None

    def test_the_simulated_stand_in_reads_the_same_volume(self, tmp_path):
        stored = self._stored(tmp_path, digital())
        stand_in = digital().model_copy(update={"backend": "simulated"})
        assert ul_per_pulse_on(stored, pulse_ms=5, hardware=stand_in) is not None


class TestASessionThatPaysNothing:
    def test_a_human_session_never_opens_a_digital_line(self, tmp_path, ni, exits):
        runner = build(tmp_path, OutcomeTask(human()), reward_line=digital())
        runner.run()
        assert ni.calls == [] and ni.buffers == [] and exits == []


# ----------------------------------------------------------------------
# The bench job
# ----------------------------------------------------------------------


@pytest.fixture
def no_waits(monkeypatch):
    monkeypatch.setattr("alhazen.modes.measure_builtin.INTER_TRAIN_S", 0.0)


class TestBenchReport:
    def _run(self, tmp_path, reward_cfg, operator, wrap=True):
        made: list[Any] = []

        def open_reward(stack):
            dispenser = make_reward(reward_cfg)
            made.append(dispenser)
            stack.callback(dispenser.close)
            return dispenser

        report = run(
            [builtin_job("reward.volume")],
            tmp_path,
            devices=Devices({"reward": open_reward}),
            operator=operator,
            rig_cfg=rig(reward=reward_cfg),
        )
        return report, made

    def test_an_analog_run_reports_counts_trains_level_and_volume(self, tmp_path, ni, no_waits):
        operator = Operator([3, 2, 100, 300, 0.36], [True])
        report, _ = self._run(tmp_path, LEGACY, operator)
        record = report.records[0]
        assert record.state == MEASURED
        detail = record.detail
        assert detail["counts"] == {"requested": 3, "started": 3, "completed": 3}
        assert len(detail["deliveries"]) == 3
        for delivery in detail["deliveries"]:
            assert delivery["completed"] and delivery["timing"] == "hardware"
            assert delivery["commanded"] == {"n_pulses": 2, "pulse_ms": 100, "inter_pulse_ms": 300}
            assert delivery["n_pulses"] == 2 and delivery["pulse_ms"] == [100.0, 100.0]
            assert delivery["gap_ms"] == [300.0]
        assert detail["final_level"] == "0 V" and detail["volume_ml"] == 0.36
        assert [b["data"] for b in ni.buffers] == [legacy_buffer(2, MAIN)] * 3
        # ...and the saved report carries it.
        saved = report.save(tmp_path / "report.json").read_text(encoding="utf-8")
        assert '"counts"' in saved and '"final_level": "0 V"' in saved

    def test_nothing_is_written_before_the_operator_arms(self, tmp_path, ni, no_waits, exits):
        operator = Operator([3, 2], [False])
        report, made = self._run(tmp_path, digital(), operator)
        assert report.records[0].state != MEASURED
        assert made == [] and ni.calls == []

    @pytest.mark.parametrize("clocked", [True, False])
    def test_a_digital_run_uses_the_rigs_pulse_and_reports_it(
        self, tmp_path, ni, no_waits, exits, clocked
    ):
        ni.clocked = clocked
        operator = Operator([2, 3, 0.36], [True])  # trains, pulses, then the volume
        report, _ = self._run(tmp_path, digital(), operator)
        record = report.records[0]
        assert record.state == MEASURED
        assert "reward.volume.pulse_ms" not in operator.asked
        assert "active low" in operator.prompts["reward.volume.arm"]
        detail = record.detail
        assert detail["counts"] == {"requested": 2, "started": 2, "completed": 2}
        assert detail["final_level"] == "idle (HIGH)" and ni.level[LINE] is True
        for delivery in detail["deliveries"]:
            assert delivery["timing"] == ("hardware" if clocked else "software")
            assert delivery["n_pulses"] == 3 and len(delivery["pulse_ms"]) == 3
            assert (delivery["edges"] is None) is clocked
        entry = load_reward_calibration(tmp_path / "rig-test.yaml")["widths"][5]
        assert entry["backend"] == "nidaq_digital" and entry["active_level"] == "low"
        assert entry["rearm_ms"] == 10 and entry["line"] == LINE
        assert ul_per_pulse_on(
            load_reward_calibration(tmp_path / "rig-test.yaml"),
            pulse_ms=5,
            hardware=digital(),
            inter_pulse_ms=10,
        )

    def test_a_run_that_faults_says_how_far_it_got_and_asks_for_no_volume(
        self, tmp_path, ni, no_waits, exits
    ):
        ni.clocked = False
        # 2 pulses a train: the falling write of the second train's first pulse.
        ni.fail[("edge", 6)] = DaqError("device removed")
        operator = Operator([3, 2], [True])
        report, _ = self._run(tmp_path, digital(), operator)
        record = report.records[0]
        assert record.state == FAILED
        detail = record.detail
        assert detail["counts"] == {"requested": 3, "started": 2, "completed": 1}
        assert [d["completed"] for d in detail["deliveries"]] == [True, False]
        assert "RewardUncertainError" in detail["deliveries"][1]["error"]
        assert detail["final_level"] == "idle (HIGH)" and detail["volume_ml"] is None
        assert "reward.volume.volume_ml" not in operator.asked
        assert not (tmp_path / "rig-test.reward.yaml").exists()
        assert ni.level[LINE] is True


class TestDigitalConnection:
    def _fake(self, monkeypatch, lines):
        device = SimpleNamespace(
            name="Dev1",
            product_type="a DAQ",
            ao_physical_chans=SimpleNamespace(channel_names=["Dev1/ao0"]),
            do_lines=SimpleNamespace(channel_names=lines),
        )
        system = SimpleNamespace(
            driver_version=SimpleNamespace(major_version=23, minor_version=8, update_version=0),
            devices=[device],
        )
        module = types.ModuleType("nidaqmx")
        module.system = SimpleNamespace(System=SimpleNamespace(local=lambda: system))  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "nidaqmx", module)
        monkeypatch.setitem(sys.modules, "nidaqmx.system", module.system)

    def test_the_line_is_found_read_only(self, tmp_path, monkeypatch):
        self._fake(monkeypatch, ["Dev1/port0/line3", "Dev1/port0/line4"])
        report = run([builtin_job("reward.connection")], tmp_path, rig_cfg=rig(reward=digital()))
        assert report.records[0].state == PASSED and "active low" in report.records[0].summary

    def test_a_line_the_device_lacks_fails(self, tmp_path, monkeypatch):
        self._fake(monkeypatch, ["Dev1/port1/line0"])
        report = run([builtin_job("reward.connection")], tmp_path, rig_cfg=rig(reward=digital()))
        assert report.records[0].state == FAILED
        assert "no digital output line" in report.records[0].summary
