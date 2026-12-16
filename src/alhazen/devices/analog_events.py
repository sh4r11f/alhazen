"""Analog event pulses: short voltage pulses on one NI-DAQ analog-output
channel, as backup trial markers for a recording system
(docs/analog-events.md, ``devices.analog_events``).

Each pulse is one finite, hardware-timed buffer: a 0 V sample, the pulse,
five 0 V samples (:func:`build_pulse_waveform`). A worker thread plays them,
so asking for one never waits for the device.

The device's analog outputs share one timing engine on the NI boards this
was written for, so a marker buffer and an analog reward train cannot run at
once: the second task to start is refused by the driver. Every use of the
analog output therefore goes through one :class:`AoGate`, which one side
holds at a time, and the marker side gives it back only after the driver
has returned from closing every task the marker opened:

- a reward asked for while a marker is queued or playing waits for it for
  ``reward_wait_ms`` (0 by default: not at all), then has it stopped and
  the channel written to 0 V, and starts once the marker's tasks are closed;
- the reward never starts while a marker call is still in the driver. If
  the marker has not closed its tasks ``REWARD_STOP_BOUND_S`` after it was
  told to stop, or a close failed, the state of the device is not known:
  the gate is faulted, this reward and every later one is refused with
  :class:`~alhazen.errors.AnalogOutputFaultError` before anything is
  written, and the session stops on it. Nothing is retried;
- a marker asked for while a reward plays starts when the reward ends, or
  is not played once it would start more than ``max_start_delay_ms`` late.

A marker that fails is logged, recorded (``ANALOG_EVENT_OUTPUT`` with
``status: failed``) and counted; it is never raised into the session.

Nothing here was run on a device.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from alhazen.config.models import (
    ANALOG_EVENT_OUTPUT_EVENT,
    ANALOG_OUTPUT_MAX_V,
    AnalogEventsConfig,
)
from alhazen.core.clock import Clock, MonotonicClock
from alhazen.core.events import Event
from alhazen.errors import AnalogEventError, AnalogOutputFaultError

log = logging.getLogger(__name__)

# The 0 V samples written before and after every pulse.
LEAD_SAMPLES = 1
TRAIL_SAMPLES = 5

# How long a marker has, once a reward tells it to stop, to stop its buffer,
# write 0 V and close its tasks (a few short driver calls). Past this the
# device's state is not known and the reward is refused (AoGate).
REWARD_STOP_BOUND_S = 0.25

# How often a playing pulse is checked for its end and for a reward's stop.
_POLL_S = 0.001
# How long past its own length a buffer may take before it counts as failed.
_DONE_MARGIN_S = 1.0
# Requests held for the worker. Far more than a trial asks for; a full queue
# means the worker is stuck, and the request is recorded as not played.
_QUEUE_SIZE = 64

_NOT_CLOSED = (
    "a marker task could not be closed, so the device's analog output may still be reserved"
)

COMPLETED = "completed"
STOPPED_FOR_REWARD = "stopped_for_reward"
SKIPPED = "skipped"
FAILED = "failed"

LEVEL_REST = "0 V"
LEVEL_UNKNOWN = "unknown"


def build_pulse_waveform(voltage: float, samples: int) -> list[float]:
    """``[0, voltage x samples, 0, 0, 0, 0, 0]``: the buffer of one pulse."""
    if samples < 1:
        raise ValueError(f"a pulse of {samples} samples is not a pulse")
    return [0.0] * LEAD_SAMPLES + [float(voltage)] * samples + [0.0] * TRAIL_SAMPLES


# ----------------------------------------------------------------------
# One owner at a time for a device's analog-output timing
# ----------------------------------------------------------------------


class AoGate:
    """Who may use a device's analog-output timing: the marker worker or a
    reward, never both.

    Holding the gate is a claim about the device, so it is given back only
    on evidence: the marker side calls ``exit_marker(released)`` after its
    driver calls returned, saying whether every task it opened is closed.
    A reward (``reward()``) waits ``wait_s`` for queued and playing markers
    to finish, then tells the marker to stop and waits ``stop_bound_s`` for
    the gate. It never takes the gate from a marker that still holds it:
    when the bound passes, or the marker could not close a task, ``fault``
    is set for good and the reward, and every later one, is refused with
    :class:`AnalogOutputFaultError` before it touches the device. So is
    every other use of the device through the gate, a 0 V write included:
    on a faulted gate nothing new is opened or written.

    Markers asked for before a reward told them to stop are not played
    after it (``cut_before``): the worker drops them.
    """

    def __init__(self, wait_s: float = 0.0, stop_bound_s: float = REWARD_STOP_BOUND_S) -> None:
        self.wait_s = wait_s
        self.stop_bound_s = stop_bound_s
        # The longest a reward is held before it starts or is refused.
        self.bound_s = wait_s + stop_bound_s
        self._cond = threading.Condition()
        self._rewards = threading.Lock()  # one reward at a time
        self._owner: str | None = None
        self._pending = 0  # markers asked for and not yet finished
        self._demand = False  # a reward has told the marker to stop
        # Why the device's analog output is no longer used, once that is so.
        self.fault: str | None = None
        # Seconds rewards waited for markers: the last one, and the longest.
        self.last_reward_wait_s = 0.0
        self.max_reward_wait_s = 0.0
        self.n_rewards = 0
        # time.monotonic() when a reward last told the markers to stop: a
        # marker asked for before it is cut, not played after the reward.
        self.cut_before = float("-inf")

    def set_fault(self, why: str) -> None:
        """Stop using the device's analog outputs, for good. The first
        reason is kept."""
        with self._cond:
            self._set_fault(why)
            self._cond.notify_all()

    def _set_fault(self, why: str) -> None:
        if self.fault is not None:
            return
        self.fault = why
        log.error(
            "analog output fault: %s. Nothing more is opened or written on this device's "
            "analog outputs in this session, not even 0 V: the levels of the marker line "
            "and of the reward line are NOT verified. Check both by hand; only a hardware "
            "cut-off on the valve covers this",
            why,
        )

    def marker_pending(self, change: int) -> None:
        """A marker was asked for (+1) or finished (-1)."""
        with self._cond:
            self._pending += change
            self._cond.notify_all()

    def reward_demands(self) -> bool:
        """Whether a reward has told the playing marker to stop."""
        with self._cond:
            return self._demand

    def enter_marker(self, timeout_s: float) -> bool:
        """Take the output for a marker. False when a reward kept it for
        longer than ``timeout_s``, or the gate is faulted."""
        with self._cond:
            self._cond.wait_for(
                lambda: self.fault is not None or (self._owner is None and not self._demand),
                timeout_s,
            )
            if self.fault is not None or self._owner is not None or self._demand:
                return False
            self._owner = "marker"
            return True

    def exit_marker(self, released: bool, why: str = "") -> None:
        """Give the output back after a marker's driver calls returned.
        ``released`` False (a task could not be closed) faults the gate."""
        with self._cond:
            if not released:
                self._set_fault(why or "a marker task could not be closed")
            if self._owner == "marker":
                self._owner = None
            self._cond.notify_all()

    @contextlib.contextmanager
    def reward(self, *, pays: bool = True) -> Iterator[None]:
        """Hold the output for a reward. Raises AnalogOutputFaultError,
        before anything is written, when the marker has not given the output
        back in time or the gate is already faulted.

        ``pays`` False is for the reward's own 0 V writes: the same wait and
        the same refusal, since a write on a device another call may still
        be using is not a safeguard. The caller reports the line unverified."""
        with self._rewards:
            began = time.monotonic()
            with self._cond:
                if self.fault is None:
                    free = self._cond.wait_for(
                        lambda: (
                            self.fault is not None or (self._owner is None and self._pending == 0)
                        ),
                        self.wait_s,
                    )
                    if not free:
                        # Whatever was asked for up to now is cut: stopped
                        # if it plays, dropped if it has not started.
                        self.cut_before = time.monotonic()
                        self._demand = True
                        self._cond.notify_all()
                        self._cond.wait_for(
                            lambda: self.fault is not None or self._owner is None,
                            self.stop_bound_s,
                        )
                        self._demand = False
                    if self.fault is None and self._owner is not None:
                        self._set_fault(
                            f"a marker had not closed its tasks {self.stop_bound_s:g} s after "
                            f"a reward told it to stop"
                        )
                fault = self.fault
                waited = time.monotonic() - began
                if fault is None:
                    self._owner = "reward"
                    if pays:
                        self.n_rewards += 1
                        self.last_reward_wait_s = waited
                        self.max_reward_wait_s = max(self.max_reward_wait_s, waited)
                self._cond.notify_all()
            if fault is not None:
                what = "reward not started" if pays else "0 V not written"
                raise AnalogOutputFaultError(
                    f"{what}, nothing was written: the state of the analog "
                    f"output it shares with the analog event pulses is not known "
                    f"({fault}). Not retried; check the device before the next session"
                )
            try:
                yield
            finally:
                with self._cond:
                    self._owner = None
                    self._cond.notify_all()


# ----------------------------------------------------------------------
# The output: a real channel, or none
# ----------------------------------------------------------------------


class AnalogOutput(Protocol):
    """One analog-output channel, as the worker drives it."""

    is_stand_in: bool

    def play(self, waveform: list[float], rate_hz: int) -> None:
        """Preload a finite buffer and start it. Returns once it started."""

    def done(self) -> bool:
        """Whether the buffer started last has played out."""

    def stop(self) -> None:
        """Stop the buffer, played out or not, and release its task."""

    def rest(self) -> None:
        """Write 0 V to the channel."""

    def release(self) -> bool:
        """Close the task this output still has, if any. True when every
        task it ever opened was closed without error, so the device's
        timing is free; False, for good, once a close has failed."""

    def close(self) -> None: ...


class NidaqAnalogOutput:
    """The channel on an NI-DAQ. One task per pulse, as the analog reward
    does it, so nothing is held on the device between pulses."""

    is_stand_in = False

    def __init__(self, channel: str) -> None:
        try:
            import nidaqmx  # noqa: F401  (rig-only dependency: imported lazily)
        except ImportError as e:
            raise AnalogEventError(
                "nidaqmx is not installed — install alhazen's [nidaq] extra on the rig, or "
                "use analog_events backend 'simulated'"
            ) from e
        self.channel = channel
        self._task: Any = None
        # Why this output is not used again, once a task's close has raised.
        # nidaqmx's Task.close drops its handle even when the driver's clear
        # failed, and a second close on the object only warns and returns:
        # a failed close is therefore never retried and never taken back.
        # What the task had reserved on the device may stay reserved.
        self.unreleased: str | None = None

    def _usable(self) -> None:
        if self.unreleased is not None:
            raise AnalogEventError(f"{self.channel} is not used again: {self.unreleased}")

    def _open(self) -> Any:
        import nidaqmx
        from nidaqmx.constants import VoltageUnits

        self._usable()
        task = nidaqmx.Task()
        try:
            task.ao_channels.add_ao_voltage_chan(
                self.channel, min_val=0.0, max_val=ANALOG_OUTPUT_MAX_V, units=VoltageUnits.VOLTS
            )
        except BaseException:
            with contextlib.suppress(Exception):
                self._close(task)
            raise
        return task

    def _close(self, task: Any) -> None:
        """The one close a task gets."""
        try:
            task.close()
        except BaseException as e:
            if self.unreleased is None:
                self.unreleased = f"closing a task failed ({type(e).__name__}: {e})"
                log.error("analog events: on %s, %s", self.channel, self.unreleased)
            raise

    def play(self, waveform: list[float], rate_hz: int) -> None:
        from nidaqmx.constants import AcquisitionType

        self.stop()
        task = self._task = self._open()
        task.timing.cfg_samp_clk_timing(
            rate=rate_hz, sample_mode=AcquisitionType.FINITE, samps_per_chan=len(waveform)
        )
        task.write(waveform, auto_start=True)

    def done(self) -> bool:
        return self._task is None or bool(self._task.is_task_done())

    def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        try:
            task.stop()
        finally:
            self._close(task)

    def rest(self) -> None:
        self.stop()
        task = self._open()
        try:
            task.write(0.0, auto_start=True)
        finally:
            self._close(task)

    def release(self) -> bool:
        try:
            self.stop()
        except Exception as e:
            log.error(
                "analog events: stopping the task on %s failed (%s: %s)",
                self.channel,
                type(e).__name__,
                e,
            )
        return self.unreleased is None

    def close(self) -> None:
        self.stop()


class SimulatedAnalogOutput:
    """No device: the same calls, played against the wall clock. ``level``
    is what the channel would be commanded to now, and ``history`` every
    call in order, for tests and simulated sessions."""

    is_stand_in = True

    def __init__(self, channel: str = "simulated") -> None:
        self.channel = channel
        self.history: list[tuple[str, Any]] = []
        self._waveform: list[float] = []
        self._rate = 1
        self._began: float | None = None
        self._held = 0.0

    @property
    def level(self) -> float:
        if self._began is None:
            return self._held
        index = int((time.monotonic() - self._began) * self._rate)
        return self._waveform[min(index, len(self._waveform) - 1)]

    def play(self, waveform: list[float], rate_hz: int) -> None:
        self.stop()
        self._waveform, self._rate = list(waveform), rate_hz
        self._began = time.monotonic()
        self.history.append(("play", {"waveform": list(waveform), "rate_hz": rate_hz}))

    def done(self) -> bool:
        if self._began is None:
            return True
        return time.monotonic() - self._began >= len(self._waveform) / self._rate

    def stop(self) -> None:
        if self._began is None:
            return
        # A stopped analog output holds the sample it had reached.
        self._held = self.level
        self._began = None
        self.history.append(("stop", self._held))

    def rest(self) -> None:
        self.stop()
        self._held = 0.0
        self.history.append(("rest", 0.0))

    def release(self) -> bool:
        self.stop()
        return True

    def close(self) -> None:
        self.stop()
        self.history.append(("close", None))


# ----------------------------------------------------------------------
# The device
# ----------------------------------------------------------------------


@dataclass
class AnalogEventRecord:
    """One pulse that was asked for, and what is known of when it played.

    Times are on the session clock. ``requested`` is the event's own time;
    ``queued`` when the request was handed to the worker; ``write_started``
    the reads either side of the call that started the buffer
    (``{not_before, not_after}``), None when it never started; ``completed``
    the read after the buffer was seen played out or was stopped. They are
    times of commands and driver reports, never a measurement of the channel.
    """

    name: str
    event: str
    trial_index: int
    samples: int
    requested: float
    queued: float
    status: str = SKIPPED
    write_started: dict[str, float] | None = None
    completed: float | None = None
    final_level: str = LEVEL_UNKNOWN
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    # time.monotonic() at the request, for ordering against a reward.
    asked: float = field(default_factory=time.monotonic)

    def payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "event": self.event,
            "status": self.status,
            "samples": self.samples,
            "timing": {
                "requested": self.requested,
                "queued": self.queued,
                "write_started": self.write_started,
                "completed": self.completed,
            },
            "final_level": self.final_level,
            "note": self.note,
            **self.extra,
        }


class AnalogEvents:
    """The marker channel: named pulses, played one at a time by a worker.

    ``request`` never blocks and never raises. Every request ends as one
    :class:`AnalogEventRecord` (``take_done``), played or not. ``gate`` is
    what an analog reward on the same device must hold while it uses the
    output (:class:`AoGate`); the worker gives it back only once every task
    it opened is closed.
    """

    def __init__(
        self,
        cfg: AnalogEventsConfig,
        output: AnalogOutput,
        clock: Clock | None = None,
    ) -> None:
        self.cfg = cfg
        self.is_stand_in = output.is_stand_in
        self.channel = f"{cfg.device}/{cfg.channel}"
        self.gate = AoGate(cfg.reward_wait_ms / 1000.0)
        self._output = output
        self._clock: Clock = clock if clock is not None else MonotonicClock()
        self._samples = cfg.pulse_samples()
        self._events = {name: pulse.event for name, pulse in cfg.pulses.items()}
        self._jobs: queue.Queue[AnalogEventRecord | None] = queue.Queue(_QUEUE_SIZE)
        self._done: list[AnalogEventRecord] = []
        self._lock = threading.Lock()
        self._pending = 0
        self._idle = threading.Condition(self._lock)
        self._abort = threading.Event()
        self._closed = False
        self.counts = {COMPLETED: 0, STOPPED_FOR_REWARD: 0, SKIPPED: 0, FAILED: 0}
        # The channel rests at 0 V before the first pulse. A device that
        # refuses this refuses the session: nobody is in the chair yet.
        try:
            output.rest()
            if not output.release():
                raise AnalogEventError("a task was left open on the device")
        except Exception as e:
            with contextlib.suppress(Exception):
                output.close()
            raise AnalogEventError(
                f"analog events: {self.channel} could not be written to 0 V at start "
                f"({type(e).__name__}: {e})"
            ) from e
        log.info("analog events: %s rests at 0 V; pulses %s", self.channel, self._samples)
        self._worker = threading.Thread(target=self._run, name="analog-events", daemon=True)
        self._worker.start()
        # An interpreter that exits without close() still writes 0 V. A
        # killed process runs nothing: see docs/analog-events.md.
        atexit.register(self._at_exit)

    def use_clock(self, clock: Clock) -> None:
        self._clock = clock

    @property
    def fault(self) -> str | None:
        """Why no further pulse is played (and no reward on the shared
        output is started), once that is so."""
        return self.gate.fault

    @property
    def pulse_names(self) -> tuple[str, ...]:
        return tuple(self._samples)

    def request(self, name: str, *, event_t: float | None = None, trial_index: int = -1) -> None:
        """Ask for the pulse ``name``. Returns at once."""
        now = self._clock.now()
        record = AnalogEventRecord(
            name=name,
            event=self._events.get(name, ""),
            trial_index=trial_index,
            samples=self._samples.get(name, 0),
            requested=now if event_t is None else event_t,
            queued=now,
        )
        refusal = None
        if name not in self._samples:
            refusal, record.status = f"no pulse is named {name!r}", FAILED
        elif self._closed:
            refusal = "the output is closed"
        elif self.fault is not None:
            refusal = f"the output is switched off: {self.fault}"
        if refusal is None:
            with self._lock:
                self._pending += 1
            # Counted before this returns, so a reward asked for next knows
            # of the pulse even if the worker has not picked it up yet.
            self.gate.marker_pending(+1)
            try:
                self._jobs.put_nowait(record)
                return
            except queue.Full:
                with self._lock:
                    self._pending -= 1
                self.gate.marker_pending(-1)
                refusal, record.status = "the worker's queue is full", FAILED
        record.note = refusal
        self._finish(record, queued=False)

    def take_done(self) -> list[AnalogEventRecord]:
        with self._lock:
            done, self._done = self._done, []
        return done

    def drain(self, timeout_s: float) -> bool:
        """Wait for every request so far to be played or given up."""
        with self._idle:
            return self._idle.wait_for(lambda: self._pending == 0, timeout_s)

    def abort(self) -> None:
        """Stop the pulse that is playing, drop what is queued, rest at 0 V."""
        if self.fault is not None:
            # Nothing is played or written any more; nothing to wait for.
            self._rest("on abort")
            return
        self._abort.set()
        self.drain(REWARD_STOP_BOUND_S + _DONE_MARGIN_S)
        self._abort.clear()
        self._rest("on abort")

    def close(self) -> None:
        """Stop, write 0 V, release the device. Never raises."""
        if self._closed:
            return
        self._closed = True
        self._abort.set()
        with contextlib.suppress(queue.Full):
            self._jobs.put_nowait(None)
        self._worker.join(REWARD_STOP_BOUND_S + _DONE_MARGIN_S)
        if self._worker.is_alive():
            # A call that never came back from the driver: nothing more is
            # asked of the device from here while it is in there.
            self.gate.set_fault(f"a call on {self.channel} had not returned at close")
            log.error(
                "analog events: a call on %s has not returned; the channel was NOT "
                "written to 0 V at close, its level is not verified and it may be left "
                "high. Check it by hand",
                self.channel,
            )
        else:
            self._rest("at close")
            try:
                self._output.close()
            except Exception as e:
                log.error(
                    "analog events: closing %s failed (%s: %s)", self.channel, type(e).__name__, e
                )
        atexit.unregister(self._at_exit)

    def summary(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "fault": self.fault,
            "rewards": self.gate.n_rewards,
            "max_reward_wait_s": self.gate.max_reward_wait_s,
            **self.counts,
        }

    # -- worker --------------------------------------------------------

    def _run(self) -> None:
        while True:
            record = self._jobs.get()
            if record is None:
                return
            try:
                self._play(record)
            except BaseException as e:  # the worker outlives any one pulse
                record.status, record.note = FAILED, f"{type(e).__name__}: {e}"
            self._finish(record, queued=True)

    def _play(self, record: AnalogEventRecord) -> None:
        if self._abort.is_set():
            record.note = "dropped: the output was aborted or closed"
            record.final_level = LEVEL_REST
            return
        if self.fault is not None:
            record.note = f"the output is switched off: {self.fault}"
            return
        cfg = self.cfg
        waited_from = time.monotonic()
        cut = record.asked <= self.gate.cut_before
        entered = not cut and self.gate.enter_marker(cfg.max_start_delay_ms / 1000.0)
        if cut or record.asked <= self.gate.cut_before:
            # Asked for before a reward that did not wait for it: as a pulse
            # stopped for a reward, it is over. Playing it after the train
            # would put a stale marker on the line.
            if entered:
                self.gate.exit_marker(True)
            record.status = STOPPED_FOR_REWARD
            record.note = "not started: a reward was asked for first; not played after it"
            record.final_level = LEVEL_REST
            return
        if not entered:
            if self.fault is not None:
                record.note = f"the output is switched off: {self.fault}"
                return
            record.note = (
                f"not played: a reward held the analog output for more than "
                f"{cfg.max_start_delay_ms} ms after the request"
            )
            record.final_level = LEVEL_REST
            return
        record.extra["waited_s"] = time.monotonic() - waited_from
        waveform = build_pulse_waveform(cfg.voltage, record.samples)
        length_s = len(waveform) / cfg.rate_hz
        stopped_for: str | None = None
        try:
            before = self._clock.now()
            self._output.play(waveform, cfg.rate_hz)
            record.write_started = {"not_before": before, "not_after": self._clock.now()}
            give_up = time.monotonic() + length_s + _DONE_MARGIN_S
            while not self._output.done():
                if self.gate.reward_demands():
                    stopped_for = "a reward"
                    break
                if self._abort.is_set():
                    stopped_for = "an abort"
                    break
                if time.monotonic() > give_up:
                    raise AnalogEventError(
                        f"the buffer had not played out {_DONE_MARGIN_S:g} s after its end"
                    )
                time.sleep(_POLL_S)
            self._output.stop()
            if stopped_for is not None:
                if self.fault is not None:
                    # The stop came back after the output was given up.
                    raise AnalogEventError("stopped; not written to 0 V after the fault")
                # A stopped output holds the sample it had reached.
                self._output.rest()
            record.completed = self._clock.now()
            record.final_level = LEVEL_REST
            if stopped_for is None:
                record.status = COMPLETED
            else:
                record.status = STOPPED_FOR_REWARD if stopped_for == "a reward" else SKIPPED
                record.note = f"stopped before its end for {stopped_for}"
        except Exception as e:
            record.status = FAILED
            record.note = f"{type(e).__name__}: {e}"
            record.completed = self._clock.now()
            record.final_level = LEVEL_REST if self._safe_rest() else LEVEL_UNKNOWN
        finally:
            # The gate goes back only now, after every driver call above has
            # returned, and says whether the marker's tasks are closed.
            released = self._release()
            self.gate.exit_marker(released, _NOT_CLOSED)
            if not released:
                record.status = FAILED
                record.note = (record.note + "; " if record.note else "") + _NOT_CLOSED
                record.final_level = LEVEL_UNKNOWN

    def _release(self) -> bool:
        try:
            return bool(self._output.release())
        except Exception as e:
            log.error(
                "analog events: releasing %s failed (%s: %s)", self.channel, type(e).__name__, e
            )
            return False

    def _safe_rest(self) -> bool:
        if self.fault is not None:
            return False  # nothing more is written on a faulted output
        try:
            self._output.rest()
        except Exception as e:
            log.error(
                "analog events: the 0 V write on %s FAILED (%s: %s) — the channel may be "
                "left high; check it",
                self.channel,
                type(e).__name__,
                e,
            )
            return False
        return True

    def _rest(self, when: str) -> None:
        """0 V, holding the output so a reward is never cut across."""
        if not self.gate.enter_marker(REWARD_STOP_BOUND_S + _DONE_MARGIN_S):
            log.error(
                "analog events: %s NOT written to 0 V %s (%s): its level is not verified "
                "and it may be left high. Check it by hand",
                self.channel,
                when,
                self.fault or "a reward holds the output",
            )
            return
        try:
            if self._safe_rest():
                log.info("analog events: %s written to 0 V %s", self.channel, when)
        finally:
            self.gate.exit_marker(self._release(), _NOT_CLOSED)

    def _finish(self, record: AnalogEventRecord, *, queued: bool) -> None:
        self.counts[record.status] += 1
        if record.status == FAILED:
            log.error(
                "analog events: pulse %s (trial %d) FAILED on %s: %s",
                record.name,
                record.trial_index,
                self.channel,
                record.note,
            )
        elif record.status != COMPLETED:
            log.warning(
                "analog events: pulse %s (trial %d) on %s %s: %s",
                record.name,
                record.trial_index,
                self.channel,
                record.status,
                record.note,
            )
        with self._idle:
            self._done.append(record)
            if queued:
                self._pending -= 1
            self._idle.notify_all()
        if queued:
            self.gate.marker_pending(-1)

    def _at_exit(self) -> None:
        with contextlib.suppress(BaseException):
            # Only on an output nobody is using and nothing has faulted.
            if self.gate.enter_marker(0.0):
                try:
                    self._output.rest()
                finally:
                    self.gate.exit_marker(self._release(), _NOT_CLOSED)


def make_analog_events(
    cfg: AnalogEventsConfig | None, clock: Clock | None = None
) -> AnalogEvents | None:
    """The device a rig config names, or None when it names none or leaves
    it off (``enabled: false``, the default)."""
    if cfg is None or not cfg.enabled:
        return None
    output: AnalogOutput
    if cfg.backend == "simulated":
        output = SimulatedAnalogOutput(f"{cfg.device}/{cfg.channel}")
    else:
        output = NidaqAnalogOutput(f"{cfg.device}/{cfg.channel}")
    return AnalogEvents(cfg, output, clock)


def shares_analog_output(events: AnalogEvents, reward_cfg: Any) -> bool:
    """Whether the rig's reward uses the analog-output timing the markers
    use: an analog NI-DAQ reward on the same device."""
    return (
        not events.is_stand_in
        and reward_cfg is not None
        and getattr(reward_cfg, "backend", None) == "nidaq"
        and getattr(reward_cfg, "output", "analog") == "analog"
        and str(getattr(reward_cfg, "device", "")).lower() == events.cfg.device.lower()
    )


def share_analog_output(events: AnalogEvents, reward: object, reward_cfg: Any) -> bool:
    """Make ``reward`` take ``events``' gate around its use of the device,
    when the two share one: an analog reward on the same NI-DAQ device, or
    two stand-ins. True when the gate was handed over.

    A reward that shares the device and cannot take the gate (an object
    without ``ao_gate``) raises AnalogEventError: the two outputs would be
    free to collide, so neither is enabled."""
    # A reward handed in already wrapped in its queue: the device inside.
    reward = getattr(reward, "dispenser", reward)
    shares = shares_analog_output(events, reward_cfg)
    if not hasattr(reward, "ao_gate"):
        if shares:
            raise AnalogEventError(
                f"analog events and the reward are both on {events.cfg.device}'s analog "
                f"outputs, and this reward ({type(reward).__name__}) cannot be kept from "
                f"running at the same time as a pulse. Use the built-in NI-DAQ reward, "
                f"another device, or switch analog_events off"
            )
        return False
    if not shares and not events.is_stand_in:
        return False
    reward.ao_gate = events.gate
    return True


# ----------------------------------------------------------------------
# Session wiring
# ----------------------------------------------------------------------


class AnalogEventSubscriber:
    """Bus subscriber: asks for a pulse when its event is emitted, and puts
    every finished request on the record as an ``ANALOG_EVENT_OUTPUT`` row
    (through ``emit``, on the session thread, the next time this is called).
    It never raises a pulse's failure and never waits for a pulse: a pulse
    and the reward that follows it are ordered by the gate
    (``reward_wait_ms``), nowhere else. A row is therefore written on an
    event after its pulse ended, and carries the pulse's own trial index."""

    def __init__(
        self,
        events: AnalogEvents,
        *,
        clock: Clock,
        emit: Callable[[Event], None] | None = None,
    ) -> None:
        self._events = events
        self._by_event = {pulse.event: name for name, pulse in events.cfg.pulses.items()}
        self._clock = clock
        self._emit = emit

    def __call__(self, event: Event) -> None:
        if event.name == ANALOG_EVENT_OUTPUT_EVENT:
            return
        name = self._by_event.get(event.name)
        if name is not None:
            self._events.request(name, event_t=event.t, trial_index=event.trial_index)
        self.report()

    def report(self) -> None:
        for record in self._events.take_done():
            if self._emit is not None:
                self._emit(
                    Event(
                        name=ANALOG_EVENT_OUTPUT_EVENT,
                        t=self._clock.now(),
                        trial_index=record.trial_index,
                        payload={"channel": self._events.channel, **record.payload()},
                    )
                )

    def settle(self, timeout: float = 5.0) -> None:
        """After the last trial: wait for what is queued and record it."""
        if not self._events.drain(timeout):
            log.error("analog events: pulses were still queued %g s after the end", timeout)
        self.report()

    def flush(self, timeout: float = 5.0) -> None:
        """At teardown: record what is left and say how it went."""
        self.settle(timeout)
        summary = self._events.summary()
        not_played = summary[FAILED] + summary[SKIPPED] + summary[STOPPED_FOR_REWARD]
        (log.warning if not_played or summary["fault"] else log.info)(
            "analog events on %s: %d completed, %d stopped for a reward, %d skipped, "
            "%d failed; %d rewards waited at most %.1f ms for a pulse%s",
            summary["channel"],
            summary[COMPLETED],
            summary[STOPPED_FOR_REWARD],
            summary[SKIPPED],
            summary[FAILED],
            summary["rewards"],
            summary["max_reward_wait_s"] * 1000.0,
            f"; switched off: {summary['fault']}" if summary["fault"] else "",
        )
