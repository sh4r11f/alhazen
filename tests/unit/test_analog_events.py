"""Analog event pulses (devices/analog_events.py, docs/analog-events.md).

Everything here runs against a fake ``nidaqmx`` or the simulated output: it
proves what alhazen asks the driver for (the buffer, the clock, the order
of calls, the level last commanded), never what a device does with it.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import types
import warnings
from typing import Any

import pytest
from pydantic import ValidationError

from alhazen import RewardPulses
from alhazen.config.models import (
    ANALOG_EVENT_OUTPUT_EVENT,
    AnalogEventsConfig,
    DevicesConfig,
    RewardHwConfig,
)
from alhazen.core.events import RESERVED_EVENTS, Event
from alhazen.devices.analog_events import (
    COMPLETED,
    FAILED,
    LEVEL_REST,
    LEVEL_UNKNOWN,
    REWARD_STOP_BOUND_S,
    SKIPPED,
    STOPPED_FOR_REWARD,
    AnalogEvents,
    AnalogEventSubscriber,
    AoGate,
    NidaqAnalogOutput,
    SimulatedAnalogOutput,
    build_pulse_waveform,
    make_analog_events,
    share_analog_output,
)
from alhazen.devices.reward import NidaqReward, QueuedReward, SimulatedReward
from alhazen.errors import AnalogEventError, AnalogOutputFaultError, RewardError

# A legacy rig's values: reward on ao0, markers on ao1, both at 1000 Hz and
# 10 V; 30 samples at trial start, 20 at trial end.
MARKER = "dev2/ao1"
REWARD = "dev2/ao0"


def config(**changes: Any) -> AnalogEventsConfig:
    fields: dict[str, Any] = {
        "enabled": True,
        "device": "dev2",
        "channel": "ao1",
        "rate_hz": 1000,
        "voltage": 10.0,
        "pulses": {
            "trial_start": {"event": "FIRST_DISPLAY", "samples": 30},
            "trial_end": {"event": "LOOP_OVER", "samples": 20},
        },
    }
    fields.update(changes)
    return AnalogEventsConfig(**fields)


REWARD_CFG = RewardHwConfig(backend="nidaq", device="dev2", channel="ao0", voltage=10.0)
# 100 samples high, 300 low.
ONE_PULSE = RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=300)


# ----------------------------------------------------------------------
# The fake NI-DAQ driver: one analog-output timing engine per device
# ----------------------------------------------------------------------


class DaqError(Exception):
    pass


class DaqResourceWarning(ResourceWarning):
    pass


class FakeDaq:
    """A fake ``nidaqmx`` for a board with one analog-output timing engine.

    The engine is reserved explicitly: by the task that starts a buffer or
    makes an on-demand write, until that task's ``stop`` or ``close`` has
    returned without error. A buffer that has played out still holds it
    (as a finite task does until it is stopped). Any other task that
    touches the analog outputs meanwhile is refused with -50103 and counted
    in ``overlaps``, whatever its channel.

    A buffer plays in real time unless ``instant``. ``fail`` maps a step on
    a channel (``"channel"``, ``"timing"``, ``"write"``, ``"zero"``,
    ``"stop"``, ``"close"``) to an exception raised there; ``block`` maps
    one to an Event the call waits on (a call stuck in the driver).

    ``close`` behaves as ``nidaqmx.Task.close`` (1.6.0) does: a close that
    fails raises once and keeps the reservation, but the task object has
    dropped its handle, so every later ``close`` on it only warns
    (``DaqResourceWarning``) and returns, releasing nothing. ``tasks`` is
    every task object constructed, by the channel it was opened for."""

    def __init__(self) -> None:
        self.instant = False
        self.fail: dict[tuple[str, str], BaseException] = {}
        self.block: dict[tuple[str, str], threading.Event] = {}
        self.level: dict[str, float] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.reserved_by: FakeTask | None = None
        self.overlaps = 0
        self.tasks: list[FakeTask] = []
        # (channel, n): the n-th close on that channel from now fails.
        self.fail_nth_close: tuple[str, int] | None = None
        self.lock = threading.Lock()

    def ops(self, name: str, channel: str) -> list[Any]:
        return [detail for op, where, detail in self.calls if op == name and where == channel]

    def check(self, step: str, channel: str) -> None:
        gate = self.block.get((step, channel))
        if gate is not None:
            gate.wait(10.0)
        error = self.fail.get((step, channel))
        if error is not None:
            raise error

    def reserve(self, task: FakeTask) -> None:
        with self.lock:
            if self.reserved_by is not None and self.reserved_by is not task:
                self.overlaps += 1
                raise DaqError("-50103: the specified resource is reserved")
            self.reserved_by = task

    def unreserve(self, task: FakeTask) -> None:
        with self.lock:
            if self.reserved_by is task:
                self.reserved_by = None


class FakeTask:
    def __init__(self, daq: FakeDaq) -> None:
        self.daq = daq
        self.channel = ""
        self.clock: dict[str, Any] | None = None
        self.buffer: list[float] = []
        self.began: float | None = None
        self.handle: object | None = object()
        daq.tasks.append(self)
        outer = self

        class _Ao:
            def add_ao_voltage_chan(self, name, min_val, max_val, units):
                daq.check("channel", name)
                outer.channel = name
                daq.calls.append(("open", name, (min_val, max_val)))

        class _Timing:
            def cfg_samp_clk_timing(self, rate, sample_mode, samps_per_chan):
                daq.check("timing", outer.channel)
                outer.clock = {"rate": rate, "mode": sample_mode, "samples": samps_per_chan}

        self.ao_channels = _Ao()
        self.timing = _Timing()

    def __enter__(self) -> FakeTask:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _length(self) -> float:
        assert self.clock is not None
        return len(self.buffer) / self.clock["rate"]

    def _settle(self) -> None:
        """Where the buffer has got to: the level it leaves on the channel."""
        if self.began is None:
            return
        elapsed = time.monotonic() - self.began
        if self.daq.instant or elapsed >= self._length():
            index = len(self.buffer) - 1
        else:
            assert self.clock is not None
            index = int(elapsed * self.clock["rate"])
        self.daq.level[self.channel] = self.buffer[index]
        self.began = None

    def write(self, data, auto_start=False, timeout=10.0):
        daq = self.daq
        if self.clock is None:
            daq.check("zero", self.channel)
            daq.reserve(self)
            daq.level[self.channel] = float(data)
            daq.calls.append(("zero", self.channel, float(data)))
            return
        daq.check("write", self.channel)
        daq.reserve(self)
        self.buffer = list(data)
        self.began = time.monotonic()
        daq.calls.append(("play", self.channel, {"buffer": list(data), **self.clock}))

    def is_task_done(self) -> bool:
        if self.began is None:
            return True
        return self.daq.instant or time.monotonic() - self.began >= self._length()

    def wait_until_done(self, timeout=10.0):
        while not self.is_task_done():
            time.sleep(0.0005)

    def stop(self):
        self.daq.check("stop", self.channel)
        if self.began is not None:
            self._settle()
            self.daq.calls.append(("stop", self.channel, self.daq.level[self.channel]))
        self.daq.unreserve(self)

    def close(self):
        if self.handle is None:
            warnings.warn("task was already closed", DaqResourceWarning, stacklevel=2)
            return
        self.handle = None  # dropped whether or not the clear below works
        nth = self.daq.fail_nth_close
        if nth is not None and nth[0] == self.channel:
            self.daq.fail_nth_close = (nth[0], nth[1] - 1) if nth[1] > 1 else None
            if nth[1] == 1:
                raise DaqError("clear failed")
        self.daq.check("close", self.channel)
        self._settle()
        self.daq.unreserve(self)
        self.daq.calls.append(("close", self.channel, None))


@pytest.fixture
def daq(monkeypatch: pytest.MonkeyPatch) -> FakeDaq:
    fake = FakeDaq()
    module = types.ModuleType("nidaqmx")
    module.Task = lambda: FakeTask(fake)  # type: ignore[attr-defined]
    module.DaqError = DaqError  # type: ignore[attr-defined]
    constants = types.ModuleType("nidaqmx.constants")
    constants.AcquisitionType = types.SimpleNamespace(FINITE="finite")  # type: ignore[attr-defined]
    constants.VoltageUnits = types.SimpleNamespace(VOLTS="volts")  # type: ignore[attr-defined]
    module.constants = constants  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nidaqmx", module)
    monkeypatch.setitem(sys.modules, "nidaqmx.constants", constants)
    return fake


@pytest.fixture
def opened():
    """Devices a test opened, closed whatever the test did."""
    made: list[AnalogEvents] = []
    yield made
    for device in made:
        device.close()


def real(opened: list[AnalogEvents], **changes: Any) -> AnalogEvents:
    device = make_analog_events(config(**changes))
    assert device is not None
    opened.append(device)
    return device


def simulated(opened: list[AnalogEvents], **changes: Any) -> AnalogEvents:
    return real(opened, backend="simulated", **changes)


def one(device: AnalogEvents) -> Any:
    assert device.drain(5.0)
    (record,) = device.take_done()
    return record


# ----------------------------------------------------------------------
# Waveform
# ----------------------------------------------------------------------


def test_the_waveform_is_one_zero_the_pulse_and_five_zeros() -> None:
    assert build_pulse_waveform(10.0, 30) == [0.0] + [10.0] * 30 + [0.0] * 5
    assert build_pulse_waveform(10.0, 20) == [0.0] + [10.0] * 20 + [0.0] * 5
    with pytest.raises(ValueError):
        build_pulse_waveform(10.0, 0)


def test_each_named_pulse_is_written_as_one_finite_buffer_at_the_channel_rate(daq, opened) -> None:
    daq.instant = True
    device = real(opened)
    device.request("trial_start", event_t=1.0, trial_index=3)
    start = one(device)
    device.request("trial_end", event_t=2.0, trial_index=3)
    end = one(device)

    first, second = daq.ops("play", MARKER)
    assert first == {
        "buffer": [0.0] + [10.0] * 30 + [0.0] * 5,
        "rate": 1000,
        "mode": "finite",
        "samples": 36,
    }
    assert second["buffer"] == [0.0] + [10.0] * 20 + [0.0] * 5
    assert second["samples"] == 26
    # Opened for 0 to 10 V, the reward channel's range.
    assert set(daq.ops("open", MARKER)) == {(0.0, 10.0)}
    assert (start.status, end.status) == (COMPLETED, COMPLETED)
    assert (start.samples, end.samples) == (30, 20)
    assert (start.event, end.event) == ("FIRST_DISPLAY", "LOOP_OVER")
    assert start.trial_index == 3


def test_a_length_in_ms_is_the_same_pulse_as_its_samples(daq, opened) -> None:
    daq.instant = True
    device = real(
        opened,
        rate_hz=2000,
        pulses={"start": {"event": "A", "ms": 30}, "end": {"event": "B", "ms": 0.5}},
    )
    device.request("start")
    device.request("end")
    assert device.drain(5.0)
    first, second = daq.ops("play", MARKER)
    assert first["buffer"] == [0.0] + [10.0] * 60 + [0.0] * 5
    assert second["buffer"] == [0.0] + [10.0] * 1 + [0.0] * 5
    assert first["rate"] == 2000


# ----------------------------------------------------------------------
# Timing record
# ----------------------------------------------------------------------


@pytest.mark.timing
def test_a_pulse_records_when_it_was_asked_for_started_and_ended(daq, opened) -> None:
    device = real(opened)
    before = time.monotonic()
    device.request("trial_start", event_t=-5.0, trial_index=7)
    record = one(device)
    took = time.monotonic() - before

    timing = record.payload()["timing"]
    assert timing["requested"] == -5.0  # the event's own time, as given
    started = timing["write_started"]
    assert timing["queued"] <= started["not_before"] <= started["not_after"] <= timing["completed"]
    # 36 samples at 1000 Hz: the end is seen no sooner than the buffer is long.
    assert timing["completed"] - started["not_before"] >= 0.036
    assert took < 1.0
    assert record.payload()["status"] == COMPLETED
    assert record.payload()["final_level"] == LEVEL_REST


@pytest.mark.timing
def test_a_request_returns_without_waiting_for_the_pulse(daq, opened) -> None:
    device = real(opened)
    began = time.monotonic()
    device.request("trial_start")
    assert time.monotonic() - began < 0.02
    assert one(device).status == COMPLETED


def test_the_subscriber_plays_a_pulse_on_its_event_and_records_the_output(opened) -> None:
    device = simulated(opened)
    rows: list[Event] = []
    subscriber = AnalogEventSubscriber(device, clock=device._clock, emit=rows.append)

    subscriber(Event(name="SOMETHING_ELSE", t=0.5, trial_index=1))
    subscriber(Event(name="FIRST_DISPLAY", t=1.25, trial_index=1))
    subscriber.flush()

    (row,) = rows
    assert row.name == ANALOG_EVENT_OUTPUT_EVENT
    assert ANALOG_EVENT_OUTPUT_EVENT in RESERVED_EVENTS
    assert row.trial_index == 1
    assert row.payload["name"] == "trial_start"
    assert row.payload["event"] == "FIRST_DISPLAY"
    assert row.payload["channel"] == MARKER
    assert row.payload["timing"]["requested"] == 1.25
    assert row.payload["status"] == COMPLETED
    # Its own record never asks for a pulse.
    subscriber(row)
    subscriber.flush()
    assert len(rows) == 1


# ----------------------------------------------------------------------
# Rest at 0 V
# ----------------------------------------------------------------------


def test_the_channel_is_written_to_zero_at_start_and_at_close(daq, opened) -> None:
    device = real(opened)
    assert daq.ops("zero", MARKER) == [0.0]
    assert daq.level[MARKER] == 0.0
    device.close()
    assert daq.ops("zero", MARKER) == [0.0, 0.0]
    device.close()  # once
    assert daq.ops("zero", MARKER) == [0.0, 0.0]


def test_a_finished_pulse_leaves_the_channel_at_zero(daq, opened) -> None:
    device = real(opened)
    device.request("trial_start")
    assert one(device).final_level == LEVEL_REST
    assert daq.level[MARKER] == 0.0


@pytest.mark.timing
def test_an_abort_mid_pulse_stops_it_and_writes_zero(daq, opened) -> None:
    device = real(opened, pulses={"long": {"event": "A", "samples": 400}})
    device.request("long")
    time.sleep(0.05)
    device.abort()
    record = one(device)
    assert record.status == SKIPPED
    assert "abort" in record.note
    assert daq.ops("stop", MARKER) == [10.0]  # stopped while high
    assert daq.level[MARKER] == 0.0
    # And it still plays afterwards.
    daq.instant = True
    device.request("long")
    assert one(device).status == COMPLETED


@pytest.mark.timing
def test_a_close_mid_pulse_stops_it_and_writes_zero(daq, opened) -> None:
    device = real(opened, pulses={"long": {"event": "A", "samples": 400}})
    device.request("long")
    time.sleep(0.05)
    began = time.monotonic()
    device.close()
    assert time.monotonic() - began < 0.3
    assert daq.level[MARKER] == 0.0
    device.request("long")
    assert [r.note for r in device.take_done()][-1] == "the output is closed"


def test_an_interpreter_exit_without_close_writes_zero(daq, opened) -> None:
    device = real(opened)
    daq.level[MARKER] = 10.0
    device._at_exit()
    assert daq.level[MARKER] == 0.0


def test_a_channel_that_cannot_be_zeroed_at_start_refuses_the_session(daq) -> None:
    daq.fail[("zero", MARKER)] = DaqError("device not found")
    with pytest.raises(AnalogEventError, match="could not be written to 0 V at start"):
        make_analog_events(config())


def test_without_nidaqmx_the_real_backend_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "nidaqmx", None)
    with pytest.raises(AnalogEventError, match="nidaqmx is not installed"):
        NidaqAnalogOutput(MARKER)


# ----------------------------------------------------------------------
# Contention with the reward
# ----------------------------------------------------------------------


def reward_on(device: AnalogEvents) -> NidaqReward:
    reward = NidaqReward(REWARD_CFG)
    assert share_analog_output(device, reward, REWARD_CFG)
    return reward


@pytest.mark.timing
def test_two_ungated_tasks_on_the_fake_board_collide(daq, opened) -> None:
    """The fault the gate exists for: without it the reward is refused."""
    device = real(opened, pulses={"long": {"event": "A", "samples": 300}})
    reward = NidaqReward(REWARD_CFG)  # no gate
    device.request("long")
    time.sleep(0.03)
    with pytest.raises(RewardError, match="50103"):
        reward.deliver(ONE_PULSE)
    assert daq.overlaps >= 1  # the train, and the 0 V write after it


@pytest.mark.timing
def test_a_reward_during_a_marker_stops_the_marker_and_is_delivered_once(daq, opened) -> None:
    device = real(opened, pulses={"long": {"event": "A", "samples": 300}})
    reward = reward_on(device)
    device.request("long")
    time.sleep(0.03)

    asked = time.monotonic()
    reward.deliver(ONE_PULSE)
    assert reward.last_timing is not None
    waited = reward.last_timing["start_not_before"] - asked

    record = one(device)
    assert record.status == STOPPED_FOR_REWARD
    assert record.final_level == LEVEL_REST
    assert daq.overlaps == 0
    # The marker was stopped high, written to 0 V and its tasks closed
    # before the train began.
    order = [(op, where) for op, where, _ in daq.calls if op in ("play", "stop", "zero", "close")]
    cut = order.index(("stop", MARKER))
    assert order[cut + 1 : cut + 4] == [("close", MARKER), ("zero", MARKER), ("close", MARKER)]
    assert order.index(("play", REWARD)) > cut + 3
    # One train, whole, and well inside the bound.
    (train,) = daq.ops("play", REWARD)
    assert train["buffer"] == [10.0] * 100 + [0.0] * 300
    assert waited < REWARD_STOP_BOUND_S
    assert device.fault is None
    assert daq.level[MARKER] == 0.0


def reward_right_after(device: AnalogEvents, reward: NidaqReward, name: str) -> float:
    """Ask for a pulse and, with no wait at all, for a reward (an end-of-
    trial pulse and the trial's reward). Seconds the reward was held."""
    device.request(name)
    asked = time.monotonic()
    reward.deliver(ONE_PULSE)
    assert reward.last_timing is not None
    return reward.last_timing["start_not_before"] - asked


@pytest.mark.timing
def test_an_end_pulse_plays_out_before_its_reward_when_the_reward_waits(daq, opened) -> None:
    """``reward_wait_ms`` at least one pulse long: the pulse is whole, the
    reward follows it, and the reward is later by the pulse (26 samples at
    1000 Hz) and the driver calls around it, never by the whole allowance."""
    device = real(opened, reward_wait_ms=100)
    reward = reward_on(device)
    held = reward_right_after(device, reward, "trial_end")

    assert one(device).status == COMPLETED
    assert daq.overlaps == 0
    plays = [where for op, where, _ in daq.calls if op == "play"]
    assert plays == [MARKER, REWARD]
    assert 0.026 <= held < 0.1
    assert device.gate.last_reward_wait_s == pytest.approx(held, abs=0.02)
    assert device.summary()["max_reward_wait_s"] >= 0.026
    assert device.summary()["rewards"] == 1


@pytest.mark.timing
def test_a_reward_that_does_not_wait_goes_first_and_the_end_pulse_follows(daq, opened) -> None:
    """``reward_wait_ms: 0`` (the default): the reward is not held for the
    pulse. The pulse plays after the train, or not at all if that is later
    than ``max_start_delay_ms``; its record says which."""
    device = real(opened, max_start_delay_ms=2000)
    reward = reward_on(device)
    held = reward_right_after(device, reward, "trial_end")

    assert held < 0.02
    record = one(device)
    assert daq.overlaps == 0
    assert len(daq.ops("play", REWARD)) == 1
    if record.status == COMPLETED:  # the worker had not started it: it followed the train
        assert record.payload()["waited_s"] > 0.3
        assert [where for op, where, _ in daq.calls if op == "play"] == [REWARD, MARKER]
    else:  # the worker had: it was cut
        assert record.status == STOPPED_FOR_REWARD

    late = real(opened, max_start_delay_ms=50)
    late_reward = reward_on(late)
    plays_before = len(daq.ops("play", MARKER))
    reward_right_after(late, late_reward, "trial_end")
    assert one(late).status in (SKIPPED, STOPPED_FOR_REWARD)
    assert len(daq.ops("play", MARKER)) <= plays_before + 1
    assert daq.overlaps == 0


@pytest.mark.timing
def test_a_reward_waits_no_longer_than_reward_wait_ms_for_a_long_pulse(daq, opened) -> None:
    device = real(opened, reward_wait_ms=50, pulses={"long": {"event": "A", "samples": 300}})
    reward = reward_on(device)
    held = reward_right_after(device, reward, "long")

    assert one(device).status == STOPPED_FOR_REWARD
    assert 0.05 <= held < 0.05 + REWARD_STOP_BOUND_S
    assert held < 0.15
    assert daq.overlaps == 0
    assert len(daq.ops("play", REWARD)) == 1


@pytest.mark.timing
def test_a_marker_asked_for_during_a_reward_waits_and_plays_after_it(daq, opened) -> None:
    device = real(opened, max_start_delay_ms=2000)
    reward = reward_on(device)
    delivering = threading.Thread(target=reward.deliver, args=(ONE_PULSE,))
    delivering.start()
    while not daq.ops("play", REWARD):
        time.sleep(0.001)
    device.request("trial_start")
    delivering.join()
    record = one(device)

    assert record.status == COMPLETED
    assert daq.overlaps == 0
    plays = [where for op, where, _ in daq.calls if op == "play"]
    assert plays == [REWARD, MARKER]
    assert len(daq.ops("play", REWARD)) == 1
    # It says how late it started: most of the 400 ms train.
    timing = record.payload()["timing"]
    assert timing["write_started"]["not_before"] - timing["queued"] > 0.2
    assert record.payload()["waited_s"] > 0.2


@pytest.mark.timing
def test_a_marker_that_would_start_too_late_after_a_reward_is_not_played(daq, opened) -> None:
    device = real(opened, max_start_delay_ms=50)
    reward = reward_on(device)
    delivering = threading.Thread(target=reward.deliver, args=(ONE_PULSE,))
    delivering.start()
    while not daq.ops("play", REWARD):
        time.sleep(0.001)
    device.request("trial_start")
    record = one(device)
    delivering.join()

    assert record.status == SKIPPED
    assert "50 ms" in record.note
    assert daq.ops("play", MARKER) == []
    assert len(daq.ops("play", REWARD)) == 1


# -- a marker call that is slow, stuck or fails while a reward is due ----


def long_marker_playing(daq: FakeDaq, opened: list[AnalogEvents]) -> tuple[AnalogEvents, Any]:
    device = real(opened, pulses={"long": {"event": "A", "samples": 300}})
    reward = reward_on(device)
    device.request("long")
    while not daq.ops("play", MARKER):
        time.sleep(0.001)
    return device, reward


@pytest.mark.timing
@pytest.mark.parametrize("step", ["stop", "zero", "close"])
def test_a_slow_marker_call_holds_the_reward_until_it_returns(daq, opened, step) -> None:
    """Recoverable: the call returns inside the bound. The reward starts
    after it, once, and never while the marker has the device."""
    device, reward = long_marker_playing(daq, opened)
    slow = daq.block[(step, MARKER)] = threading.Event()
    threading.Timer(0.1, slow.set).start()

    began = time.monotonic()
    reward.deliver(ONE_PULSE)
    assert reward.last_timing is not None
    held = reward.last_timing["start_not_before"] - began

    assert 0.09 <= held < REWARD_STOP_BOUND_S
    assert daq.overlaps == 0
    assert len(daq.ops("play", REWARD)) == 1
    assert device.fault is None
    assert one(device).status == STOPPED_FOR_REWARD


@pytest.mark.timing
@pytest.mark.parametrize("step", ["stop", "zero", "close"])
def test_a_stuck_marker_call_refuses_the_reward_and_never_races_it(daq, opened, step) -> None:
    """A marker call that does not come back: the reward is not started on
    the device at all. It is refused at the bound with an explicit fault,
    and so is every later one, also after the call does come back."""
    device, reward = long_marker_playing(daq, opened)
    stuck = daq.block[(step, MARKER)] = threading.Event()

    began = time.monotonic()
    with pytest.raises(AnalogOutputFaultError, match="nothing was written"):
        reward.deliver(ONE_PULSE)
    waited = time.monotonic() - began
    assert REWARD_STOP_BOUND_S <= waited < REWARD_STOP_BOUND_S + 0.2
    assert device.fault is not None
    # Refused again, at once, while the call is still in the driver.
    began = time.monotonic()
    with pytest.raises(AnalogOutputFaultError):
        reward.deliver(ONE_PULSE)
    assert time.monotonic() - began < 0.05

    stuck.set()
    one(device)
    with pytest.raises(AnalogOutputFaultError):
        reward.deliver(ONE_PULSE)
    # Nothing of the reward ever reached the device, and nothing collided.
    assert [where for _, where, _ in daq.calls if where == REWARD] == []
    assert daq.overlaps == 0
    # No further pulse either.
    device.request("long")
    assert "switched off" in one(device).note
    assert len(daq.ops("play", MARKER)) == 1


def daq_work_since(daq: FakeDaq, n_calls: int, n_tasks: int) -> tuple[list[Any], int]:
    """Driver calls made, and tasks constructed, since a mark."""
    return daq.calls[n_calls:], len(daq.tasks) - n_tasks


@pytest.mark.parametrize("also", [None, "stop"])
def test_a_failed_close_is_latched_and_no_second_close_clears_it(daq, opened, also, caplog) -> None:
    """The driver's clear fails: the Python task drops its handle all the
    same, and a second close on it would warn and return. That return is
    not taken as a release. The fault stays for the session, no reward
    task is constructed, and nothing is written on the device again."""
    daq.instant = True
    device = real(opened)
    reward = reward_on(device)
    daq.fail = {("close", MARKER): DaqError("clear failed")}
    if also:
        daq.fail[(also, MARKER)] = DaqError(also)
    device.request("trial_end")
    record = one(device)
    daq.fail = {}  # every later driver call would succeed

    assert record.status == FAILED
    assert record.final_level == LEVEL_UNKNOWN
    assert "could not be closed" in record.note
    if also:  # the stop failed as well: the fake board is still reserved
        assert daq.reserved_by is not None
    assert "closing a task failed" in device.fault or "could not be closed" in device.fault
    calls, tasks = len(daq.calls), len(daq.tasks)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DaqResourceWarning)  # no second close anywhere
        for _ in range(2):
            with pytest.raises(AnalogOutputFaultError, match="nothing was written"):
                reward.deliver(ONE_PULSE)
        device.request("trial_start")
        assert "switched off" in one(device).note
        device.abort()
        began = time.monotonic()
        device.close()
        reward.close()
        assert time.monotonic() - began < 1.0
    assert daq_work_since(daq, calls, tasks) == ([], 0)
    assert daq.overlaps == 0
    assert "levels of the marker line and of the reward line are NOT verified" in caplog.text
    assert f"reward line {REWARD}: NOT written to 0 V at close" in caplog.text
    assert f"{MARKER} NOT written to 0 V at close" in caplog.text


def test_a_failed_close_of_the_resting_write_is_latched_too(daq, opened) -> None:
    device, reward = long_marker_playing(daq, opened)
    # The pulse's own task closes; the 0 V task after the stop does not.
    daq.fail_nth_close = (MARKER, 2)
    with pytest.raises(AnalogOutputFaultError):
        reward.deliver(ONE_PULSE)
    assert one(device).final_level == LEVEL_UNKNOWN
    calls, tasks = len(daq.calls), len(daq.tasks)
    with pytest.raises(AnalogOutputFaultError):
        reward.deliver(ONE_PULSE)
    device.close()
    reward.close()
    assert daq_work_since(daq, calls, tasks) == ([], 0)
    assert [where for _, where, _ in daq.calls if where == REWARD] == []


@pytest.mark.parametrize("step", ["stop", "zero", "close"])
def test_shutdown_is_bounded_and_writes_nothing_while_a_marker_call_is_stuck(
    daq, opened, step, caplog
) -> None:
    device, reward = long_marker_playing(daq, opened)
    stuck = daq.block[(step, MARKER)] = threading.Event()
    with pytest.raises(AnalogOutputFaultError):
        reward.deliver(ONE_PULSE)
    calls, tasks = len(daq.calls), len(daq.tasks)

    began = time.monotonic()
    device.abort()
    device.close()
    reward.close()
    device._at_exit()
    assert time.monotonic() - began < 2.0
    assert daq_work_since(daq, calls, tasks) == ([], 0)
    assert f"reward line {REWARD}: NOT written to 0 V at close" in caplog.text
    assert "not verified" in caplog.text

    # The call comes back: the marker finishes what it was in, and still
    # writes nothing new. No new task, no 0 V write, on either line.
    writes = len(daq.ops("zero", MARKER)) + (1 if step == "zero" else 0)
    stuck.set()
    device._worker.join(2.0)
    assert not device._worker.is_alive()
    assert len(daq.ops("zero", MARKER)) == writes
    assert len(daq.tasks) - tasks == 0
    assert [where for _, where, _ in daq.calls if where == REWARD] == []
    assert daq.overlaps == 0


def test_a_healthy_session_still_ends_with_both_lines_written_to_zero(daq, opened) -> None:
    daq.instant = True
    device = real(opened)
    reward = reward_on(device)
    device.request("trial_end")
    one(device)
    reward.deliver(ONE_PULSE)
    marker_zeros, reward_zeros = len(daq.ops("zero", MARKER)), len(daq.ops("zero", REWARD))
    device.close()
    reward.close()
    assert len(daq.ops("zero", MARKER)) == marker_zeros + 1
    assert len(daq.ops("zero", REWARD)) == reward_zeros + 1
    assert daq.level == {MARKER: 0.0, REWARD: 0.0}
    assert daq.reserved_by is None and daq.overlaps == 0


@pytest.mark.timing
def test_an_end_pulse_cut_by_its_reward_is_not_replayed_after_it(daq, opened) -> None:
    """``reward_wait_ms: 0``: a pulse asked for before the reward is over
    once the reward has it stopped, whether its buffer had started or not.
    A pulse asked for while the train plays is another matter: it plays."""
    device = real(opened)
    reward = reward_on(device)
    plays = len(daq.ops("play", MARKER))
    # Two asked for before the reward: one playing, one still queued.
    device.request("trial_end", trial_index=1)
    device.request("trial_end", trial_index=1)
    late = threading.Timer(0.05, lambda: device.request("trial_start", trial_index=2))
    late.start()
    reward.deliver(ONE_PULSE)  # 400 ms; the third request arrives during it
    late.join()
    assert device.drain(5.0)
    first, second, third = device.take_done()

    assert (first.status, second.status) == (STOPPED_FOR_REWARD, STOPPED_FOR_REWARD)
    assert second.write_started is None and "not played after it" in second.note
    assert third.status == COMPLETED and third.extra["waited_s"] > 0.2
    # On the device: at most the cut pulse before the train, one after it.
    order = [where for op, where, _ in daq.calls if op == "play"]
    assert order[plays:] in ([MARKER, REWARD, MARKER], [REWARD, MARKER])
    assert len(daq.ops("play", REWARD)) == 1
    assert daq.overlaps == 0


@pytest.mark.parametrize("step", ["channel", "timing", "write", "stop", "zero"])
def test_a_marker_failure_that_releases_the_device_costs_no_reward(daq, opened, step) -> None:
    """Recoverable: the call fails and the marker's tasks still close. The
    reward that follows is delivered exactly once."""
    device, reward = long_marker_playing(daq, opened)
    daq.fail = {(step, MARKER): DaqError(step)}
    reward.deliver(ONE_PULSE)
    one(device)
    daq.fail = {(step, MARKER): DaqError(step)}
    device.request("long")
    # (The 0 V write is only made for a pulse that was stopped.)
    assert one(device).status == (COMPLETED if step == "zero" else FAILED)
    reward.deliver(ONE_PULSE)

    assert len(daq.ops("play", REWARD)) == 2
    assert daq.overlaps == 0
    assert daq.reserved_by is None
    assert device.fault is None


def test_a_reward_that_shares_the_device_and_cannot_take_the_gate_is_refused(daq, opened) -> None:
    device = real(opened)
    with pytest.raises(AnalogEventError, match="cannot be kept from running"):
        share_analog_output(device, object(), REWARD_CFG)


def test_the_gate_is_shared_only_with_an_analog_reward_on_the_same_device(daq, opened) -> None:
    device = real(opened)
    same = NidaqReward(REWARD_CFG)
    other = NidaqReward(REWARD_CFG.model_copy(update={"device": "Dev3"}))
    assert share_analog_output(device, same, REWARD_CFG)
    assert not share_analog_output(device, other, REWARD_CFG.model_copy(update={"device": "Dev3"}))
    assert same.ao_gate is device.gate
    assert other.ao_gate is None
    assert not share_analog_output(device, SimulatedReward(), None)
    assert not share_analog_output(device, object(), None)
    # A reward already wrapped in its queue: the device inside takes the gate.
    inner = NidaqReward(REWARD_CFG)
    queued = QueuedReward(inner)
    try:
        assert share_analog_output(device, queued, REWARD_CFG)
        assert inner.ao_gate is device.gate
    finally:
        queued.close()


def test_the_gate_is_never_taken_from_a_marker_that_holds_it() -> None:
    gate = AoGate(stop_bound_s=0.05)
    assert gate.enter_marker(0.0)
    with pytest.raises(AnalogOutputFaultError), gate.reward():
        raise AssertionError("the reward went ahead")  # pragma: no cover
    gate.exit_marker(True)  # the marker lets go, too late: the fault stays
    assert gate.fault is not None
    assert not gate.enter_marker(0.0)
    with pytest.raises(AnalogOutputFaultError), gate.reward():
        raise AssertionError("the reward went ahead")  # pragma: no cover
    with pytest.raises(AnalogOutputFaultError, match="0 V not written"), gate.reward(pays=False):
        raise AssertionError("a write went ahead")  # pragma: no cover

    gate = AoGate()
    assert gate.enter_marker(0.0)
    gate.exit_marker(True)
    with gate.reward():
        assert not gate.enter_marker(0.0)
    assert gate.enter_marker(0.0)
    gate.exit_marker(False, "left open")
    with pytest.raises(AnalogOutputFaultError, match="left open"), gate.reward():
        raise AssertionError("the reward went ahead")  # pragma: no cover


# ----------------------------------------------------------------------
# Failure isolation
# ----------------------------------------------------------------------


def test_a_failed_pulse_is_recorded_and_the_next_one_plays(daq, opened, caplog) -> None:
    daq.instant = True
    device = real(opened)
    daq.fail[("write", MARKER)] = DaqError("device unplugged")
    device.request("trial_start", trial_index=4)  # never raises
    failed = one(device)
    assert failed.status == FAILED
    assert "device unplugged" in failed.note
    assert failed.payload()["timing"]["write_started"] is None
    assert failed.final_level == LEVEL_REST  # the 0 V write after it went through
    assert "FAILED" in caplog.text

    del daq.fail[("write", MARKER)]
    device.request("trial_end", trial_index=4)
    assert one(device).status == COMPLETED
    assert device.summary()[FAILED] == 1
    assert device.summary()[COMPLETED] == 1


def test_a_failed_pulse_whose_zero_write_also_fails_says_the_level_is_unknown(daq, opened) -> None:
    device = real(opened)
    daq.fail[("write", MARKER)] = DaqError("lost")
    daq.fail[("zero", MARKER)] = DaqError("lost")
    device.request("trial_start")
    assert one(device).final_level == LEVEL_UNKNOWN
    device.close()  # does not raise either


def test_a_failing_marker_never_costs_a_reward(daq, opened) -> None:
    daq.instant = True
    device = real(opened)
    reward = reward_on(device)
    for step in ("channel", "timing", "write", "stop"):
        daq.fail = {(step, MARKER): DaqError(step)}
        device.request("trial_end")
        assert one(device).status == FAILED
        reward.deliver(ONE_PULSE)
    assert len(daq.ops("play", REWARD)) == 4
    assert daq.overlaps == 0
    assert device.fault is None


def test_an_unknown_pulse_name_is_recorded_not_raised(opened) -> None:
    device = simulated(opened)
    device.request("no_such_pulse")
    record = one(device)
    assert record.status == FAILED
    assert "no_such_pulse" in record.note


def test_the_subscriber_does_not_raise_a_failed_pulse(daq, opened) -> None:
    daq.instant = True
    device = real(opened)
    daq.fail[("write", MARKER)] = DaqError("lost")
    rows: list[Event] = []
    subscriber = AnalogEventSubscriber(device, clock=device._clock, emit=rows.append)
    subscriber(Event(name="FIRST_DISPLAY", t=0.0, trial_index=0))
    subscriber.flush()
    assert [row.payload["status"] for row in rows] == [FAILED]


# ----------------------------------------------------------------------
# The simulated backend mirrors the real one
# ----------------------------------------------------------------------


@pytest.mark.timing
def test_the_simulated_output_plays_the_same_buffers(opened) -> None:
    device = simulated(opened)
    output = device._output
    assert isinstance(output, SimulatedAnalogOutput)
    assert device.is_stand_in
    assert output.history == [("rest", 0.0)]
    device.request("trial_start")
    device.request("trial_end")
    assert device.drain(5.0)
    records = device.take_done()
    assert [r.status for r in records] == [COMPLETED, COMPLETED]
    plays = [detail for op, detail in output.history if op == "play"]
    assert [p["waveform"] for p in plays] == [
        [0.0] + [10.0] * 30 + [0.0] * 5,
        [0.0] + [10.0] * 20 + [0.0] * 5,
    ]
    assert {p["rate_hz"] for p in plays} == {1000}
    assert output.level == 0.0
    timing = records[0].payload()["timing"]
    assert timing["completed"] - timing["write_started"]["not_before"] >= 0.036


@pytest.mark.timing
def test_a_simulated_reward_stops_a_simulated_marker(opened) -> None:
    device = simulated(opened, pulses={"long": {"event": "A", "samples": 300}})
    reward = SimulatedReward()
    assert share_analog_output(device, reward, None)
    device.request("long")
    time.sleep(0.03)
    reward.deliver(ONE_PULSE)
    record = one(device)
    assert record.status == STOPPED_FOR_REWARD
    assert reward.deliveries == [ONE_PULSE]
    output = device._output
    assert isinstance(output, SimulatedAnalogOutput)
    assert ("stop", 10.0) in output.history
    assert output.level == 0.0


# ----------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------


def test_off_by_default() -> None:
    assert DevicesConfig().analog_events is None
    assert make_analog_events(None) is None
    fields = config().model_dump()
    del fields["enabled"]
    unset = AnalogEventsConfig(**fields)
    assert unset.enabled is False
    # Not enabled: no device is opened (nidaqmx is not even importable here).
    assert make_analog_events(unset) is None


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"voltage": 10.5}, "outside what the channel is opened for"),
        ({"voltage": 0.0}, "outside what the channel is opened for"),
        ({"voltage": -1.0}, "outside what the channel is opened for"),
        ({"voltage": float("nan")}, "outside what the channel is opened for"),
        ({"channel": "port0/line1"}, "must be an analog output"),
        ({"channel": "dev2/ao1"}, "must be an analog output"),
        ({"device": "dev2/ao1"}, "device name alone"),
        ({"rate_hz": 0}, "greater than 0"),
        ({"pulses": {}}, "names no pulse"),
        ({"pulses": {"a": {"event": "A", "samples": 0}}}, "greater than 0"),
        ({"pulses": {"a": {"event": "A", "samples": -3}}}, "greater than 0"),
        ({"pulses": {"a": {"event": "A", "ms": 0}}}, "greater than 0"),
        ({"pulses": {"a": {"event": "A"}}}, "exactly one of samples and ms"),
        ({"pulses": {"a": {"event": "A", "samples": 3, "ms": 3}}}, "exactly one of samples"),
        ({"pulses": {"a": {"event": "A", "ms": 2.5}}}, "not a whole number of samples"),
        (
            {"pulses": {"a": {"event": "A", "samples": 3}, "b": {"event": "A", "samples": 4}}},
            "one event plays one pulse",
        ),
        (
            {"pulses": {"a": {"event": ANALOG_EVENT_OUTPUT_EVENT, "samples": 3}}},
            "cannot ask for a pulse",
        ),
        ({"reward_wait_ms": -1}, "greater than or equal to 0"),
        ({"backend": "datapixx"}, "nidaq"),
        ({"volts": 5}, "Extra inputs"),
    ],
)
def test_config_limits(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        config(**changes)


@pytest.mark.parametrize("missing", ["device", "channel", "rate_hz", "voltage", "pulses"])
def test_nothing_about_the_output_has_a_default(missing: str) -> None:
    fields = config().model_dump()
    del fields[missing]
    with pytest.raises(ValidationError, match="Field required"):
        AnalogEventsConfig(**fields)


def test_the_marker_channel_is_never_the_reward_channel() -> None:
    with pytest.raises(ValidationError, match="would open the valve"):
        DevicesConfig(reward=REWARD_CFG, analog_events=config(channel="ao0"))
    # Refused when off as well, and whatever the case of the names.
    with pytest.raises(ValidationError, match="would open the valve"):
        DevicesConfig(
            reward=REWARD_CFG, analog_events=config(channel="ao0", device="DEV2", enabled=False)
        )
    DevicesConfig(reward=REWARD_CFG, analog_events=config())
    DevicesConfig(reward=REWARD_CFG, analog_events=config(channel="ao0", device="Dev3"))
    # A digital reward line shares no analog output.
    line = RewardHwConfig(
        backend="nidaq",
        output="digital",
        device="dev2",
        channel="port0/line3",
        active_level="high",
        pulse_ms=5,
        inter_pulse_ms=10,
        rearm_ms=10,
    )
    DevicesConfig(reward=line, analog_events=config(channel="ao0"))


# ----------------------------------------------------------------------
# In a session
# ----------------------------------------------------------------------


def test_a_session_records_every_marker_and_pays_every_reward(tmp_path) -> None:
    from tests.unit.test_subject_kind import PLAN, OutcomeTask, events, monkey

    from alhazen.config.models import DisplayConfig, Duration, RigConfig
    from alhazen.session.builder import build_session
    from support import MONITOR

    def run(root, analog_events, task=OutcomeTask):
        rig = RigConfig(
            monitor=MONITOR,
            display=DisplayConfig(backend="simulated"),
            devices=DevicesConfig(
                reward=RewardHwConfig(backend="simulated"), analog_events=analog_events
            ),
            data_root=root,
        )
        build_session(
            rig=rig,
            subject="t01",
            session=1,
            run=1,
            task=task(monkey()),
            seed=1,
            iti=Duration(ms=0),
            simulated_frame_period_s=0.0,
            date_yyyymmdd="20261008",
        ).run()
        return events(root, ANALOG_EVENT_OUTPUT_EVENT), events(root, "REWARD")

    pulses = {
        "trial_start": {"event": "TRIAL_START", "samples": 30},
        "trial_end": {"event": "TRIAL_END", "samples": 20},
    }
    # The reward waits for the pulses asked for before it, so every pulse
    # plays out, also the one asked for as the trial ends. (These trials
    # take no time, so several pulses can be queued ahead of one reward.)
    waiting = config(backend="simulated", pulses=pulses, reward_wait_ms=1000)
    marks, rewards = run(tmp_path / "on", waiting)
    assert len(marks) == 2 * len(PLAN)
    assert {json.loads(m["payload_json"])["status"] for m in marks} == {COMPLETED}
    # A row is written after its pulse ended and carries the pulse's trial.
    assert sorted(int(m["trial_index"]) for m in marks) == [i for i in range(1, 8) for _ in "se"]
    assert len(rewards) == PLAN.count("HIT")
    # With no wait (the default) the reward is never held: the same rewards,
    # and every pulse on the record, some cut or late.
    cut, same = run(tmp_path / "nowait", config(backend="simulated", pulses=pulses))
    assert len(cut) == 2 * len(PLAN)
    assert len(same) == len(rewards)
    # The same session with the device configured but left off: no rows,
    # and the same rewards.
    off = config(backend="simulated", pulses=pulses, enabled=False)
    no_marks, same_rewards = run(tmp_path / "off", off)
    assert no_marks == []
    assert len(same_rewards) == len(rewards)
    none, _ = run(tmp_path / "none", None)
    assert none == []

    # A task that declines the pulses gets none on the same rig file, and
    # the same rewards.
    class Declining(OutcomeTask):
        analog_event_pulses = False

    declined, paid = run(tmp_path / "declined", waiting, Declining)
    assert declined == []
    assert len(paid) == len(rewards)


def test_a_pulse_on_an_event_the_task_never_emits_refuses_the_session(tmp_path) -> None:
    from tests.unit.test_subject_kind import OutcomeTask, monkey

    from alhazen.config.models import DisplayConfig, Duration, RigConfig
    from alhazen.errors import ConfigError
    from alhazen.session.builder import build_session
    from support import MONITOR

    rig = RigConfig(
        monitor=MONITOR,
        display=DisplayConfig(backend="simulated"),
        devices=DevicesConfig(
            reward=RewardHwConfig(backend="simulated"),
            analog_events=config(backend="simulated"),  # FIRST_DISPLAY, LOOP_OVER
        ),
        data_root=tmp_path,
    )
    with pytest.raises(ConfigError, match="analog_events.pulses"):
        build_session(
            rig=rig,
            subject="t01",
            session=1,
            run=1,
            task=OutcomeTask(monkey()),
            seed=1,
            iti=Duration(ms=0),
            simulated_frame_period_s=0.0,
            date_yyyymmdd="20261008",
        )
