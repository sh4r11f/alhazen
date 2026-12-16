"""Reward delivery: pure waveform builders plus simulated, NI-DAQ and
DATAPixx3 backends.

A rig drives its juice/water line one of three ways. An NI-DAQ analog output
drives a solenoid (or a pump's driver) with an active-high waveform:
:func:`build_reward_waveform`. A DATAPixx3 digital output drives a pump's
own TTL gate — a WPI SP220i runs while its Gate input is held LOW — with a
hardware-timed DOUT schedule: :func:`build_gate_words`. An NI-DAQ digital
line drives a pump's TTL input at the polarity its rig declares:
:func:`build_digital_levels` (:class:`NidaqDigitalReward`, opt-in with
``output: digital``; docs/nidaq-reward.md). The builders are
pure, so the timing that controls how much the subject receives is testable
on any machine, and the backends only play it out.

Reward *policy* (which outcome earns what) is not here: it lives in
``alhazen.task.reward_policy``, so a backend never decides what a trial
earned — it only plays out the pulse train it is handed.

:class:`QueuedReward` wraps a backend for a task that asks for reward while a
trial runs: it serialises every delivery onto one worker thread, so a
mid-trial drop never blocks the frame loop and never overlaps another
delivery on the valve. The experimenter's manual reward overrides the queue
(``QueuedReward.deliver_manual``): it cancels every drop still waiting and is
delivered once, as soon as the pulse train already on the valve finishes —
which is never cut short.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import math
import queue
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

import numpy as np

from alhazen.config.models import (
    DATAPIXX_DOUT_BUFFER_BYTES,
    DATAPIXX_SCHEDULE_BITS,
    GATE_HIGH_MAX_V,
    GATE_HIGH_MIN_V,
    GATE_LOW_MAX_V,
    TRACKPIXX_IMAGE_BASE,
    TRACKPIXX_IMAGE_SIZE,
    RewardHwConfig,
    RewardPulses,
    dac_channel_of,
    dout_bit_of,
)
from alhazen.core.trial import CANCELLED_BY_LINE_FAULT, RewardCompletion, RewardRequest
from alhazen.devices.vpixx import (
    HOST_DEVICE,
    PYPIXXLIB_HELP,
    DpxFault,
    backlight_pulse,
    dpx_fault,
    dpx_link,
    load_libdpx,
    missing_calls,
    pixel_mode_b,
    pypixxlib_missing_message,
)
from alhazen.errors import (
    AnalogOutputFaultError,
    RewardError,
    RewardLatchedError,
    RewardUncertainError,
)

log = logging.getLogger(__name__)

# The DAQ plays the buffer out on its own hardware clock at this rate, so
# pulse widths are exact regardless of Python-side scheduling jitter — and
# pulse width is exactly what sets the delivered volume.
SAMPLE_RATE_HZ = 1000


# What cancelled a delivery the fault latch refused: the ``cancelled_by`` of
# its RewardCompletion and REWARD_CANCELLED event (QueuedReward.latched).
LINE_FAULTED = CANCELLED_BY_LINE_FAULT


ZERO_WIDTH = "zero_width"

# How a delivery's hardware times were obtained, and what they are times
# of. They are of the output: the device call that starts the train on the
# reward line, and the device's own report that the train's output ended.
# They say nothing of the pump moving or of fluid at the spout. And no
# backend alhazen drives latches that onset in hardware, so they are not
# hardware timestamps either: each is a pair of software clock reads the
# event lies between. A backend that cannot give those reads (the simulated
# one, which has no line; any dispenser that only returns from deliver())
# has no hardware times at all: a call that returned does not establish
# when, or that, an output happened.
TIMING_OUTPUT_COMMAND = (
    "the output command, not pump movement or fluid delivery: software clock reads just "
    "before and just after the device call that starts the train on the reward line; the "
    "end is no earlier than that start plus the train's own length and no later than the "
    "read at which the device reported its output finished"
)


def delivers_nothing(pulses: RewardPulses) -> bool:
    """A zero-width or zero-count train: the line is never opened. Such a
    reward is never sent to a device and never recorded as paid."""
    return pulses.n_pulses < 1 or pulses.pulse_ms < 1


@dataclass(frozen=True)
class RewardTrace:
    """One delivery's identity and what is known of when it happened.

    ``timing`` is on the session clock: ``requested`` (the task or the
    operator asked), ``queued`` (it joined the reward worker's line; None
    for a request refused before it did), ``dispatched`` and ``returned``
    (the worker called the dispenser, and the call came back), and
    ``hardware_start`` / ``hardware_end``, each ``{not_before, not_after,
    source}`` or None. Those two are of the output command and the device's
    report that the output ended (TIMING_OUTPUT_COMMAND), never of pump
    flow; they are intervals because they are bounded by software reads,
    never latched by the device; and they are None, unknown, when the
    delivery never reached the device or the backend reports no such reads
    (the simulated dispenser, or any that only returns from ``deliver``).

    A backend that describes the train it played (``last_output``: the NI-DAQ
    backends) adds ``output``: what timed it (``timing``: ``"hardware"``, the
    device's sample clock, or ``"software"``, this process's own writes and
    waits), the pulses in it (count, widths and gaps), the level the line
    was last commanded to, and, for a software-timed train, each pulse's
    ``rise`` and ``fall`` as ``{not_before, not_after}``: the reads either
    side of the write that made the edge. Absent for every other backend.
    """

    request_id: str
    timing: dict[str, Any]
    delivered_nothing: bool = False

    def payload(self) -> dict[str, Any]:
        return {"request_id": self.request_id, "timing": self.timing}


def reward_trace(device: object) -> RewardTrace | None:
    """The trace of the synchronous delivery ``device`` last made on this
    thread, or None for a dispenser that keeps none (a bare device)."""
    trace = getattr(device, "last_record", None)
    return trace if isinstance(trace, RewardTrace) else None


def trace_payload(device: object) -> dict[str, Any]:
    trace = reward_trace(device)
    return {} if trace is None else trace.payload()


@runtime_checkable
class RewardDispenser(Protocol):
    def deliver(self, pulses: RewardPulses) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class RewardFaultLatch(Protocol):
    """What the session needs of a dispenser that latches on an uncertain
    fault (``QueuedReward``): whether it is latched, why, and the operator's
    reset."""

    @property
    def latched(self) -> bool: ...

    @property
    def fault(self) -> str | None: ...

    def reset_fault(self) -> bool: ...


def build_reward_waveform(
    voltage: float, pulses: RewardPulses, rate_hz: int = SAMPLE_RATE_HZ
) -> np.ndarray:
    """The analog-output buffer for one reward delivery, one sample per
    ``1/rate_hz`` seconds.

    Always ends at 0 V. A finite NI analog-output task *latches* its last
    written sample on the physical line after the task ends, so a waveform
    ending high (``inter_pulse_ms=0``, whose final sample belongs to the
    pulse) would leave the valve open indefinitely once delivery is "done".
    """
    if pulses.pulse_ms < 1 or pulses.n_pulses < 1:
        raise ValueError(
            f"cannot build a reward waveform from {pulses!r}: n_pulses and pulse_ms must be "
            f">= 1 (a zero-length or zero-count delivery never opens the valve)"
        )
    on = np.full(round(pulses.pulse_ms * rate_hz / 1000), float(voltage))
    off = np.zeros(round(pulses.inter_pulse_ms * rate_hz / 1000))
    waveform = np.tile(np.concatenate([on, off]), pulses.n_pulses)
    if waveform[-1] != 0.0:
        waveform = np.append(waveform, 0.0)
    return waveform


# The longest train the DATAPixx3 gate plays: its schedule buffer
# (DATAPIXX_DOUT_BUFFER_BYTES from dout_buffer_address) holds this many
# one-millisecond words, a little over 8.7 minutes. Checked arithmetically,
# before any list is built, so a pulse count of any size costs nothing.
def describe_train(active: Sequence[bool], rate_hz: int = SAMPLE_RATE_HZ) -> dict[str, Any]:
    """The pulses in a sample buffer, read back from the buffer itself:
    ``active`` says, sample by sample, whether the line is at its active
    level. Returns the pulse count, each pulse's width and each gap between
    two pulses (ms), and whether the last sample is at rest. It is what was
    written, not what a pump did with it."""
    widths: list[float] = []
    gaps: list[float] = []
    run = 0
    previous: bool | None = None
    for sample in [*active, None]:
        if sample is not None and sample == previous:
            run += 1
            continue
        if previous is True:
            widths.append(run * 1000.0 / rate_hz)
        elif previous is False and widths and sample is True:
            gaps.append(run * 1000.0 / rate_hz)
        previous = sample
        run = 1
    return {
        "n_pulses": len(widths),
        "pulse_ms": widths,
        "gap_ms": gaps,
        "samples": len(active),
        "rate_hz": rate_hz,
        "ends_at_rest": bool(len(active)) and not active[-1],
    }


def build_digital_levels(
    active_level: Literal["high", "low"], pulses: RewardPulses, rate_hz: int = SAMPLE_RATE_HZ
) -> list[bool]:
    """The digital-output buffer for one delivery on an NI-DAQ digital line:
    one logic level per ``1/rate_hz`` seconds, True for HIGH.

    Each pulse is ``pulse_ms`` at the active level and ``inter_pulse_ms`` at
    rest, and the buffer always ends at rest (a finite task leaves its last
    sample on the line), whichever level that is: for ``active_level: low``
    the line rests HIGH and a pulse is LOW.
    """
    if pulses.pulse_ms < 1 or pulses.n_pulses < 1:
        raise ValueError(
            f"cannot build a reward train from {pulses!r}: n_pulses and pulse_ms must be >= 1"
        )
    active = active_level == "high"
    on = [active] * round(pulses.pulse_ms * rate_hz / 1000)
    off = [not active] * round(pulses.inter_pulse_ms * rate_hz / 1000)
    levels = (on + off) * pulses.n_pulses
    if levels[-1] == active:
        levels.append(not active)
    return levels


MAX_GATE_WORDS = DATAPIXX_DOUT_BUFFER_BYTES // 2


def gate_word_count(pulses: RewardPulses, rate_hz: int = SAMPLE_RATE_HZ) -> int:
    """How many schedule words :func:`build_gate_words` makes for ``pulses``,
    computed without building them."""
    on = round(pulses.pulse_ms * rate_hz / 1000)
    off = round(pulses.inter_pulse_ms * rate_hz / 1000)
    return 2 + pulses.n_pulses * (on + off)


def build_gate_words(
    pulses: RewardPulses,
    *,
    bit: int,
    polarity: Literal["active_high", "active_low"],
    port_value: int,
    rate_hz: int = SAMPLE_RATE_HZ,
) -> list[int]:
    """The DATAPixx3 DOUT schedule words for one reward train on ``bit``.

    One 16-bit word per ``1/rate_hz`` seconds. The device plays each word
    onto DOUT 0-15 *as a whole* for the length of the schedule (VPixx:
    DPxWriteDoutBuffer takes values 0-65535, one per sample), so every bit
    other than the gate carries ``port_value``'s level for that bit — the
    static register as read just before the train — and is left exactly as
    it was: the train never pulses, clears or resets another line.

    The words start with one word at rest, then hold the gate at its active
    level for ``pulse_ms`` and at rest for ``inter_pulse_ms``, ``n_pulses``
    times, and end with one more word at rest whatever came before it. VPixx
    documents that when a schedule ends the port returns to the static
    register "almost immediately", replacing the last word, and recommends
    one extra frame; the gate's static bit is held at rest (DatapixxReward),
    so the line rests after the train either way, and a train never ends on
    an active word (the reason build_reward_waveform ends at 0 V).

    A train longer than MAX_GATE_WORDS is refused (ValueError) before any
    word is made: never truncated.
    """
    if pulses.pulse_ms < 1 or pulses.n_pulses < 1:
        raise ValueError(
            f"cannot build reward gate words from {pulses!r}: n_pulses and pulse_ms must be "
            f">= 1 (a zero-length or zero-count delivery never opens the gate)"
        )
    if not 0 <= bit < DATAPIXX_SCHEDULE_BITS:
        raise ValueError(f"a DOUT schedule word carries bits 0-15, not bit {bit}")
    count = gate_word_count(pulses, rate_hz)
    if count > MAX_GATE_WORDS:
        raise ValueError(
            f"a reward train of {count} words ({count / rate_hz:g} s) is longer than the "
            f"{MAX_GATE_WORDS} words the gate's schedule buffer holds; it is refused, never "
            f"shortened"
        )
    mask = 1 << bit
    others = port_value & 0xFFFF & ~mask
    rest = others | (mask if polarity == "active_low" else 0)
    active = others | (0 if polarity == "active_low" else mask)
    on = round(pulses.pulse_ms * rate_hz / 1000)
    off = round(pulses.inter_pulse_ms * rate_hz / 1000)
    return [rest, *([active] * on + [rest] * off) * pulses.n_pulses, rest]


def _holding(gate: Any, *, pays: bool = True) -> Any:
    """The analog-output gate held for a reward (or, ``pays`` False, for a
    0 V write), or nothing to hold. It raises AnalogOutputFaultError,
    before the caller touches the device, when the gate cannot be had."""
    return contextlib.nullcontext() if gate is None else gate.reward(pays=pays)


class SimulatedReward:
    """Records deliveries instead of touching hardware — dev machines, tests,
    and any dry run that must exercise trial timing without rewarding."""

    # A fake implementation: a session on it measures nothing (devices/stand_ins.py).
    is_stand_in = True

    def __init__(self) -> None:
        self.deliveries: list[RewardPulses] = []
        # No line, so no output to time: a delivery here has no hardware
        # times, whatever clock is read around the call.
        self.last_timing: dict[str, float] | None = None
        # As NidaqReward.ao_gate, so a simulated session orders rewards and
        # analog event pulses as a real one does.
        self.ao_gate: Any = None

    def deliver(self, pulses: RewardPulses) -> None:
        with _holding(self.ao_gate):
            self.deliveries.append(pulses)
        # INFO, not DEBUG: a reward is a session-meaningful thing that whoever
        # is watching the console during a dry run wants to see by default.
        log.info("simulated reward: %s", pulses)

    def close(self) -> None:
        return  # nothing was opened


# The range the NI-DAQ analog-output channel is opened with (NidaqReward).
NIDAQ_AO_MIN_V = 0.0
NIDAQ_AO_MAX_V = 10.0

# A line whose last commanded level is not known (a safe write that failed).
LEVEL_UNKNOWN = "unknown"


class NidaqReward:
    """Delivers reward as a finite buffered analog-output waveform.

    A fault once the train may have started forces the line to 0 V in a
    fresh task and raises RewardUncertainError; a fault before that stays
    RewardError. ``close`` forces 0 V too. None of this runs when the process
    is killed or the host loses power: the valve driver still needs its own
    hardware cut-off (watchdog or interlock)."""

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(self, cfg: RewardHwConfig) -> None:
        try:
            # Lazy: nidaqmx is a rig-only dependency, and importing it at
            # module level would break `import alhazen` everywhere else.
            import nidaqmx  # noqa: F401  (imported only to prove the SDK is present)
        except ImportError as e:
            # Loud at construction, never a silent no-op backend: a session
            # that runs to completion without ever rewarding the subject
            # produces unusable behavior and nobody notices until afterwards.
            raise RewardError(
                "nidaqmx is not installed — install alhazen's [nidaq] extra on the rig, or "
                "use reward backend 'simulated'"
            ) from e
        if not (math.isfinite(cfg.voltage) and NIDAQ_AO_MIN_V < cfg.voltage <= NIDAQ_AO_MAX_V):
            # The channel is created with this range (deliver), so the driver
            # would refuse the write anyway — at the first reward, mid-session.
            # Said here instead, before anything is opened.
            raise RewardError(
                f"reward voltage {cfg.voltage:g} V is outside what the analog-output channel "
                f"is opened for (above {NIDAQ_AO_MIN_V:g} V, at most {NIDAQ_AO_MAX_V:g} V): "
                f"nothing was written to {cfg.device}/{cfg.channel}"
            )
        self._cfg = cfg
        self._closed = False
        # time.monotonic() reads around the last train (see deliver): a
        # caller that keeps times maps them onto its own clock.
        self.last_timing: dict[str, float] | None = None
        # The train last written, read back from its buffer (describe_train),
        # and the level the line was last commanded to (RewardTrace.output).
        self.last_output: dict[str, Any] | None = None
        # Set when analog event pulses share this device's analog-output
        # timing (devices/analog_events.py, AoGate): held around every use
        # of the device here, so a train starts only after the marker's
        # tasks are closed and no marker starts during one. A train waits
        # at most the gate's bound; if the marker has not let go by then
        # the train is refused unstarted (AnalogOutputFaultError).
        self.ao_gate: Any = None

    def deliver(self, pulses: RewardPulses) -> None:
        with _holding(self.ao_gate):
            self._deliver(pulses)

    def _deliver(self, pulses: RewardPulses) -> None:
        self.last_timing = None
        self.last_output = None
        if pulses.n_pulses == 0 or pulses.pulse_ms == 0:
            # A deliberately empty spec (a training stage that has not earned
            # juice yet) is a no-op, not an error — but it is logged, because
            # "the pump never fired" must never be silent.
            log.info("reward delivery skipped: %s delivers nothing", pulses)
            return

        import nidaqmx
        from nidaqmx.constants import AcquisitionType, VoltageUnits

        waveform = build_reward_waveform(self._cfg.voltage, pulses)
        channel = self._channel()
        self.last_output = {
            "timing": "hardware",
            **describe_train([bool(v) for v in waveform]),
            "final_level": LEVEL_UNKNOWN,
        }
        # Set just before the write that starts generation, never after it: a
        # write that raises may already have started the train, so from that
        # call on the line's state is unknown until it is forced to 0 V.
        may_have_started = False
        try:
            with nidaqmx.Task() as task:
                task.ao_channels.add_ao_voltage_chan(
                    channel, min_val=0.0, max_val=10.0, units=VoltageUnits.VOLTS
                )
                task.timing.cfg_samp_clk_timing(
                    rate=SAMPLE_RATE_HZ,
                    sample_mode=AcquisitionType.FINITE,
                    samps_per_chan=len(waveform),
                )
                may_have_started = True
                before_start = time.monotonic()
                task.write(waveform.tolist(), auto_start=True)
                # Kept from here, so a train that then faults still says
                # between which two reads it was started.
                self.last_timing = {
                    "start_not_before": before_start,
                    "start_not_after": time.monotonic(),
                    "train_s": len(waveform) / SAMPLE_RATE_HZ,
                }
                task.wait_until_done(timeout=10.0 + len(waveform) / SAMPLE_RATE_HZ)
                self.last_timing["end_seen_by"] = time.monotonic()
                task.stop()
                # The buffer's last sample, which a finished finite task
                # leaves on the line: commanded, not measured.
                self.last_output["final_level"] = "0 V"
        except BaseException as e:  # a DAQ fault, a bug, an interrupt
            if not may_have_started:
                # Nothing was played, so this stays a plain failure; the line
                # is still commanded to 0 V, best effort, on every way out.
                safe = self._force_zero(f"after a fault before a reward train ({type(e).__name__})")
                self.last_output["final_level"] = "0 V" if safe else LEVEL_UNKNOWN
                if isinstance(e, nidaqmx.DaqError):
                    # Chained so the nidaqmx traceback survives, while callers
                    # still only need one alhazen exception type to catch.
                    raise RewardError(f"reward output failed on {channel}: {e}") from e
                raise
            # The train may be on the line, in part or whole, and clearing
            # the task (the `with` above) is not a 0 V guarantee: an analog
            # output can hold its last value. Forced to 0 V in a fresh task,
            # whatever was raised — an interrupt included, which is why this
            # catches BaseException — and the delivery is reported uncertain,
            # never as nothing delivered.
            safe = self._force_zero(f"after a fault during a reward train ({type(e).__name__})")
            self.last_output["final_level"] = "0 V" if safe else LEVEL_UNKNOWN
            raise RewardUncertainError(
                f"reward output failed on {channel} after the train may have started "
                f"({type(e).__name__}: {e}). {_zero_outcome(safe)} Some, all or none of "
                f"{pulses} may have been delivered: inspect the valve and the line before "
                f"resetting the reward fault.",
                safe_write_succeeded=safe,
            ) from e

    def close(self) -> None:
        """Force the line to 0 V once, best effort and logged.

        Each delivery opens and closes its own task inside a ``with``, so no
        task is held between deliveries; but releasing a task does not prove
        the valve line inactive (an analog output can hold its last value),
        so the session's last act on the line is an explicit 0 V write.
        """
        if self._closed:
            return
        self._closed = True
        try:
            with _holding(self.ao_gate, pays=False):
                self._force_zero("at close")
        except AnalogOutputFaultError as e:
            # The device is shared with the analog event pulses and its
            # state is not known: a write now could run into a call still
            # in the driver, and would prove nothing about the line.
            log.error(
                "reward line %s: NOT written to 0 V at close (%s). Its level is not "
                "verified and the valve line may be active: check it by hand; only a "
                "hardware cut-off on the valve covers this",
                self._channel(),
                e,
            )

    def _channel(self) -> str:
        return f"{self._cfg.device}/{self._cfg.channel}"

    def _force_zero(self, when: str) -> bool:
        """Write 0 V to the reward channel in a fresh on-demand task; True
        when the write returned without error. Never raises: it runs in
        cleanup paths, where the fault being handled must not be replaced.

        A returned write is the DAQ accepting the command, not a measurement
        of the valve: only a hardware cut-off (a watchdog or interlock on the
        valve driver) covers a killed process, a lost USB link or power loss.
        """
        channel = self._channel()
        try:
            import nidaqmx
            from nidaqmx.constants import VoltageUnits

            with nidaqmx.Task() as task:
                task.ao_channels.add_ao_voltage_chan(
                    channel, min_val=0.0, max_val=10.0, units=VoltageUnits.VOLTS
                )
                task.write(0.0, auto_start=True)
        except BaseException as e:  # cleanup: reported, never raised over the fault
            log.error(
                "reward line %s: the 0 V safe write %s FAILED (%s: %s) — the valve line may "
                "still be active; check it by hand",
                channel,
                when,
                type(e).__name__,
                e,
            )
            return False
        log.info("reward line %s: forced to 0 V %s", channel, when)
        return True


def _zero_outcome(safe: bool) -> str:
    if safe:
        return "The line was then commanded to 0 V and the DAQ accepted the write."
    return "The 0 V safe write FAILED as well: the valve line may still be active."


# How often a running train is checked for an abort or for the device's
# report that its buffer has played out (NidaqDigitalReward).
_DIGITAL_POLL_S = 0.002


class _Aborted(Exception):
    """A train stopped by ``NidaqDigitalReward.abort``."""


class NidaqDigitalReward:
    """Delivers reward as TTL pulses on one NI-DAQ digital-output line.

    Opt-in (``backend: nidaq`` with ``output: digital``), for a pump whose
    trigger or gate input is wired to a digital line. Which level runs the
    pump is a fact of the pump and its wiring that alhazen cannot read, so
    the rig says it (``active_level``), with no default: the line rests at
    the other level, the *idle* level.

    The idle level is written:

    - when the line is opened, before anything else — and a line that cannot
      be driven idle is not opened at all;
    - at the end of every train (the last sample of a hardware-timed buffer;
      the last write of a software-timed one);
    - after any fault, abort or interrupt, in a fresh task (`_force_idle`),
      on every way out of ``deliver``;
    - at ``close``, and at interpreter exit if ``close`` never ran.

    None of that runs when the process is killed, the host loses power or
    the device is unplugged, and a returned write is the driver accepting a
    command, not a measurement of the pin: the pump needs its own hardware
    limit (a volume or time limit set on the pump, or an interlock).

    **Timing.** Asked of the device once, at open: a finite, sample-clocked
    digital-output task on this line is configured and verified, never
    started. If the driver accepts it, trains are played by the device's
    sample clock at SAMPLE_RATE_HZ (``timing == "hardware"``). Many NI
    devices clock only some of their ports and none of the lines on the
    others; then each edge is a write from this process and each width a
    wait in it (``timing == "software"``), and the reads either side of
    every edge are kept (``last_output["pulses"]``) so the record says what
    the widths were, to within those reads.

    **The pulse is the rig's.** ``pulse_ms`` and ``inter_pulse_ms`` are part
    of the line's configuration; a delivery asking for another width or gap
    is refused before anything is written, rather than played at a width the
    pump's input was not set up for. ``n_pulses`` is the delivery's own.
    The line rests ``inter_pulse_ms`` after every pulse, the last included,
    and ``inter_pulse_ms >= rearm_ms``; a delivery that follows another
    sooner than ``rearm_ms`` after its last pulse waits out the difference.

    A fault once a pulse may have started raises RewardUncertainError (the
    queue's fault latch, QueuedReward); one before that stays RewardError.
    Nothing is retried.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(self, cfg: RewardHwConfig) -> None:
        try:
            import nidaqmx  # noqa: F401  (imported only to prove the SDK is present)
        except ImportError as e:
            raise RewardError(
                "nidaqmx is not installed — install alhazen's [nidaq] extra on the rig, or "
                "use reward backend 'simulated'"
            ) from e
        # The config model refuses these too; a config built around its
        # validation (model_construct, a stand-in changed back) must not arm.
        if cfg.active_level not in ("high", "low"):
            raise RewardError(
                "an NI-DAQ digital reward line is not armed without active_level (high or "
                "low): the level that runs the pump has no default"
            )
        missing = [
            name
            for name in ("pulse_ms", "inter_pulse_ms", "rearm_ms")
            if getattr(cfg, name) is None
        ]
        if missing:
            raise RewardError(
                f"an NI-DAQ digital reward line is not armed without {', '.join(missing)}"
            )
        assert cfg.pulse_ms is not None and cfg.inter_pulse_ms is not None
        assert cfg.rearm_ms is not None
        self._cfg = cfg
        self._line = f"{cfg.device}/{cfg.channel}"
        self._active_level: Literal["high", "low"] = cfg.active_level
        self._active = cfg.active_level == "high"
        self._idle = not self._active
        self._pulse_ms = cfg.pulse_ms
        self._gap_ms = cfg.inter_pulse_ms
        self._rearm_s = cfg.rearm_ms / 1000.0
        self._closed = False
        self._abort = threading.Event()
        self._last_fall: float | None = None
        self.last_timing: dict[str, float] | None = None
        self.last_output: dict[str, Any] | None = None
        # What the line was last commanded to: "idle (HIGH)", or unknown.
        self.final_level = LEVEL_UNKNOWN
        # Idle first: a line that powers up, or was left, at the active level
        # runs the pump until something says otherwise.
        if not self._force_idle("at open"):
            raise RewardError(
                f"reward line {self._line} could not be driven to its idle level "
                f"({self._name(self._idle)}) at open: the line is not armed. Check the device "
                f"and line names, and the pump, by hand"
            )
        self.timing: Literal["hardware", "software"] = self._probe_timing()
        log.info(
            "reward line %s: digital, %s-timed, idle %s",
            self._line,
            self.timing,
            self._name(self._idle),
        )
        atexit.register(self._at_exit)

    # -- delivery ---------------------------------------------------------

    def deliver(self, pulses: RewardPulses) -> None:
        self.last_timing = None
        self.last_output = None
        if pulses.n_pulses == 0 or pulses.pulse_ms == 0:
            log.info("reward delivery skipped: %s delivers nothing", pulses)
            return
        if self._closed:
            raise RewardError(f"reward line {self._line} is closed: nothing was written")
        if pulses.pulse_ms != self._pulse_ms or pulses.inter_pulse_ms != self._gap_ms:
            raise RewardError(
                f"reward line {self._line} delivers {self._pulse_ms} ms pulses with "
                f"{self._gap_ms} ms between them (the rig's reward pulse_ms and "
                f"inter_pulse_ms), not {pulses.pulse_ms} ms with {pulses.inter_pulse_ms} ms: "
                f"nothing was written. Give the reward the rig's pulse, or change the rig"
            )
        self._abort.clear()
        self._wait_rearm()
        if self.timing == "hardware":
            self._deliver_hardware(pulses)
        else:
            self._deliver_software(pulses)

    def abort(self) -> None:
        """Stop the train on the line, from any thread: the delivering thread
        drives the line idle and its ``deliver`` raises RewardUncertainError
        (part of the train was played). With no train running, nothing."""
        self._abort.set()

    def close(self) -> None:
        """Drive the line idle once, best effort and logged; idempotent."""
        if self._closed:
            return
        self._closed = True
        self._abort.set()
        self._force_idle("at close")
        atexit.unregister(self._at_exit)

    # -- the two ways a train is timed ------------------------------------

    def _deliver_hardware(self, pulses: RewardPulses) -> None:
        import nidaqmx
        from nidaqmx.constants import AcquisitionType, LineGrouping

        levels = build_digital_levels(self._active_level, pulses)
        self.last_output = {
            "timing": "hardware",
            **describe_train([level == self._active for level in levels]),
            "final_level": LEVEL_UNKNOWN,
        }
        train_s = len(levels) / SAMPLE_RATE_HZ
        may_have_started = False
        try:
            with nidaqmx.Task() as task:
                task.do_channels.add_do_chan(self._line, line_grouping=LineGrouping.CHAN_PER_LINE)
                task.timing.cfg_samp_clk_timing(
                    rate=SAMPLE_RATE_HZ,
                    sample_mode=AcquisitionType.FINITE,
                    samps_per_chan=len(levels),
                )
                may_have_started = True
                before_start = time.monotonic()
                task.write(levels, auto_start=True)
                self.last_timing = {
                    "start_not_before": before_start,
                    "start_not_after": time.monotonic(),
                    "train_s": train_s,
                }
                deadline = before_start + 10.0 + train_s
                while not task.is_task_done():
                    if self._abort.wait(_DIGITAL_POLL_S):
                        raise _Aborted("the train was aborted")
                    if time.monotonic() > deadline:
                        raise TimeoutError(
                            f"the device did not report the train done within {10.0 + train_s:g} s"
                        )
                self.last_timing["end_seen_by"] = time.monotonic()
                task.stop()
            self._last_fall = time.monotonic()
            self._set_final(True)
        except BaseException as e:  # a DAQ fault, an abort, a bug, an interrupt
            self._fail(e, pulses, may_have_started)

    def _deliver_software(self, pulses: RewardPulses) -> None:
        import nidaqmx
        from nidaqmx.constants import LineGrouping

        pulse_s, gap_s = self._pulse_ms / 1000.0, self._gap_ms / 1000.0
        edges: list[dict[str, Any]] = []
        self.last_output = {
            "timing": "software",
            "n_pulses": 0,
            "pulse_ms": [],
            "gap_ms": [],
            "pulses": edges,
            "final_level": LEVEL_UNKNOWN,
        }
        may_have_started = False
        try:
            with nidaqmx.Task() as task:
                task.do_channels.add_do_chan(self._line, line_grouping=LineGrouping.CHAN_PER_LINE)
                for index in range(pulses.n_pulses):
                    may_have_started = True
                    rise_before = time.monotonic()
                    task.write(self._active)
                    rise_after = time.monotonic()
                    edge: dict[str, Any] = {
                        "rise": {"not_before": rise_before, "not_after": rise_after}
                    }
                    edges.append(edge)
                    if index == 0:
                        self.last_timing = {
                            "start_not_before": rise_before,
                            "start_not_after": rise_after,
                            "train_s": pulses.n_pulses * (pulse_s + gap_s),
                        }
                    self._wait_until(rise_after + pulse_s)
                    fall_before = time.monotonic()
                    task.write(self._idle)
                    fall_after = time.monotonic()
                    edge["fall"] = {"not_before": fall_before, "not_after": fall_after}
                    self._last_fall = fall_after
                    self._note_pulse(edges)
                    self._wait_until(fall_after + gap_s)
                assert self.last_timing is not None
                self.last_timing["end_seen_by"] = time.monotonic()
            self._set_final(True)
        except BaseException as e:  # a DAQ fault, an abort, a bug, an interrupt
            self._fail(e, pulses, may_have_started)

    def _note_pulse(self, edges: list[dict[str, Any]]) -> None:
        """Widths and gaps as measured: from the read after each rising
        write returned to the read before the falling write was made (the
        least the pulse can have been; the edge intervals bound the rest)."""
        assert self.last_output is not None
        last = edges[-1]
        self.last_output["n_pulses"] = len(edges)
        self.last_output["pulse_ms"].append(
            round(1000.0 * (last["fall"]["not_before"] - last["rise"]["not_after"]), 3)
        )
        if len(edges) > 1:
            self.last_output["gap_ms"].append(
                round(1000.0 * (last["rise"]["not_before"] - edges[-2]["fall"]["not_after"]), 3)
            )

    def _fail(self, error: BaseException, pulses: RewardPulses, may_have_started: bool) -> None:
        import nidaqmx

        when = "during" if may_have_started else "before"
        safe = self._force_idle(f"after a fault {when} a reward train ({type(error).__name__})")
        if self.last_output is not None:
            self.last_output["final_level"] = self.final_level
        if not may_have_started:
            if isinstance(error, nidaqmx.DaqError):
                raise RewardError(f"reward output failed on {self._line}: {error}") from error
            raise error
        raise RewardUncertainError(
            f"reward output failed on {self._line} after the train may have started "
            f"({type(error).__name__}: {error}). {self._idle_outcome(safe)} Some, all or none "
            f"of {pulses} may have been delivered: inspect the pump and the line before "
            f"resetting the reward fault.",
            safe_write_succeeded=safe,
        ) from error

    # -- waits ------------------------------------------------------------

    def _wait_until(self, deadline: float) -> None:
        """Wait for a time.monotonic() deadline; an abort ends it at once."""
        remaining = deadline - time.monotonic()
        if remaining > 0 and self._abort.wait(remaining):
            raise _Aborted("the train was aborted")
        if self._abort.is_set():
            raise _Aborted("the train was aborted")

    def _wait_rearm(self) -> None:
        if self._last_fall is None:
            return
        remaining = self._last_fall + self._rearm_s - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)

    # -- the line ---------------------------------------------------------

    def _probe_timing(self) -> Literal["hardware", "software"]:
        """Whether this line can be clocked by the device: a finite
        sample-clocked task is configured and verified, never started, and
        nothing is written. Any refusal means software timing."""
        try:
            import nidaqmx
            from nidaqmx.constants import AcquisitionType, LineGrouping, TaskMode

            with nidaqmx.Task() as task:
                task.do_channels.add_do_chan(self._line, line_grouping=LineGrouping.CHAN_PER_LINE)
                task.timing.cfg_samp_clk_timing(
                    rate=SAMPLE_RATE_HZ, sample_mode=AcquisitionType.FINITE, samps_per_chan=2
                )
                task.control(TaskMode.TASK_VERIFY)
        except Exception as e:  # the driver saying no, in whatever way it does
            log.warning(
                "reward line %s cannot be clocked by the device (%s: %s): its pulses are "
                "timed by software, and each edge's times are kept in the delivery's record",
                self._line,
                type(e).__name__,
                e,
            )
            return "software"
        return "hardware"

    def _force_idle(self, when: str) -> bool:
        """Write the idle level in a fresh on-demand task; True when the
        write returned without error. Never raises (cleanup paths). A
        returned write is the driver accepting it, not a reading of the pin."""
        try:
            import nidaqmx
            from nidaqmx.constants import LineGrouping

            with nidaqmx.Task() as task:
                task.do_channels.add_do_chan(self._line, line_grouping=LineGrouping.CHAN_PER_LINE)
                task.write(self._idle)
        except BaseException as e:  # cleanup: reported, never raised over the fault
            log.error(
                "reward line %s: the idle (%s) safe write %s FAILED (%s: %s) — the pump line "
                "may still be active; check it by hand",
                self._line,
                self._name(self._idle),
                when,
                type(e).__name__,
                e,
            )
            self._set_final(False)
            return False
        log.info("reward line %s: driven idle (%s) %s", self._line, self._name(self._idle), when)
        self._set_final(True)
        return True

    def _set_final(self, idle: bool) -> None:
        self.final_level = f"idle ({self._name(self._idle)})" if idle else LEVEL_UNKNOWN
        if self.last_output is not None:
            self.last_output["final_level"] = self.final_level

    def _idle_outcome(self, safe: bool) -> str:
        level = self._name(self._idle)
        if safe:
            return f"The line was then commanded idle ({level}) and the DAQ accepted the write."
        return f"The idle ({level}) safe write FAILED as well: the pump line may still be active."

    def _at_exit(self) -> None:
        # Interpreter exit without close(): the last chance to leave the
        # line idle. A killed process never gets here.
        if not self._closed:
            self._closed = True
            self._force_idle("at interpreter exit")

    @staticmethod
    def _name(level: bool) -> str:
        return "HIGH" if level else "LOW"


# How often the reward worker asks the DATAPixx3 whether a train's schedule
# has finished, once the train's own length has nearly passed. Detection
# only: the gate's length is the hardware schedule's, never this.
_SCHEDULE_POLL_S = 0.002
# How long before a train's own end the polling starts.
_SCHEDULE_POLL_LEAD_S = 0.005
# How long past its own length a schedule may still report running before
# the train counts as stuck: far past any USB delay, short enough that a
# stuck gate is stopped by hand quickly.
_SCHEDULE_SLACK_S = 1.0
# The most words handed to one DPxWriteRam (or asked of one DPxReadRam):
# VPixx's own DPxWriteDoutBuffer never passes more than 0xFFF0 // 4 words per
# call ("maximum allowable size of data per call to DPxWriteRam()"), and
# pypixxlib's DPxWriteRam packs its byte count as a ctypes.c_ushort, so a
# longer list is silently cut (32,768 words become 0 bytes).
VENDOR_RAM_CHUNK_WORDS = 0xFFF0 // 4
# Every libdpx call the gate makes, checked before the device is touched so a
# pypixxlib without one is a RewardError naming it, never an AttributeError
# half-way through. DPxIsDoutPixelModeB is optional (older pypixxlib; see
# pixel_mode_b).
GATE_CALLS = (
    "DPxOpen",
    "DPxClose",
    "DPxSelectDevice",
    "DPxGetError",
    "DPxGetErrorString",
    "DPxClearError",
    "DPxUpdateRegCache",
    "DPxGetFirmwareRev",
    "DPxIsDoutPixelMode",
    "DPxIsDoutPixelModeGB",
    "DPxIsDoutButtonSchedules",
    "DPxDetectDevice",
    "DPxIsDoutBacklightPulse",
    "DPxIsDoutSchedRunning",
    "DPxGetDoutValue",
    "DPxSetDoutValue",
    "DPxGetRamSize",
    "TPxGetBuffBaseAddr",
    "TPxGetBuffSize",
    "DPxWriteRam",
    "DPxReadRam",
    "DPxSetDoutBuff",
    "DPxSetDoutSched",
    "DPxStartDoutSched",
    "DPxStopDoutSched",
)

_UNCERTAIN = (
    "LINE STATE UNCERTAIN — the gate could not be confirmed at rest, so the pump may still be "
    "running: stop it at the pump (its front panel, or switch it off) and check the wiring "
    "before the next delivery"
)


def read_gate_state(lib: Any, cfg: RewardHwConfig) -> dict[str, Any]:
    """Read what decides whether a reward gate on ``cfg``'s line is safe to
    drive. No digital-output value is written; the one register-cache round
    trip (DPxUpdateRegCache: libdpx writes its local register cache back to
    the device, then reads the registers) is the only way pypixxlib offers to
    refresh them. The caller holds the DATAPixx3 link's lock with the
    DATAPixx3 selected. A device fault, or a call this pypixxlib lacks or
    rejects, raises RewardError."""
    bit = dout_bit_of(cfg.channel)
    mask = 1 << (bit if bit is not None else 0)
    try:
        lib.DPxUpdateRegCache()
        pixel_b, pixel_b_basis = pixel_mode_b(lib)
        base, size = int(lib.TPxGetBuffBaseAddr()), int(lib.TPxGetBuffSize())
        value = int(lib.DPxGetDoutValue())
        # None: not applicable, no VIEWPixx in the system (backlight_pulse).
        backlight, backlight_basis = backlight_pulse(lib)
        state: dict[str, Any] = {
            "pixel_mode": bool(lib.DPxIsDoutPixelMode()),
            "pixel_mode_gb": bool(lib.DPxIsDoutPixelModeGB()),
            "pixel_mode_b": pixel_b,
            "pixel_mode_b_basis": pixel_b_basis,
            "button_schedules": bool(lib.DPxIsDoutButtonSchedules()),
            "backlight_pulse": backlight,
            "backlight_pulse_basis": backlight_basis,
            "dout_schedule_running": bool(lib.DPxIsDoutSchedRunning()),
            # The static register as libdpx reads it back: register evidence,
            # not a measurement of the pins.
            "dout_value": value,
            "gate_level_before": "HIGH" if value & mask else "LOW",
            "ram_bytes": int(lib.DPxGetRamSize()),
            "trackpixx_ring": [base, size],
        }
    except (AttributeError, TypeError) as e:
        raise RewardError(
            f"reward gate {cfg.line}: this pypixxlib lacks or rejects a call alhazen needs "
            f"({type(e).__name__}: {e}); {PYPIXXLIB_HELP}"
        ) from e
    except DpxFault as e:
        raise RewardError(f"reward gate {cfg.line}: the {HOST_DEVICE} reported {e}") from e
    fault = dpx_fault(lib)
    if fault is not None:
        raise RewardError(f"reward gate {cfg.line}: the {HOST_DEVICE} reported {fault}")
    return state


def gate_refusal(state: dict[str, Any], cfg: RewardHwConfig) -> str | None:
    """Why a reward gate must not be driven in this device state, or None.

    Any other output mode that owns a bit the schedule writes (DOUT 0-15) or
    a bit VPixx does not document the schedule leaving alone (16-23) — or one
    whose state cannot be read — a DOUT schedule already running, and a
    buffer outside the RAM or on the TRACKPixx3's own regions."""
    address = cfg.dout_buffer_address
    end = address + DATAPIXX_DOUT_BUFFER_BYTES
    base, size = state["trackpixx_ring"]
    if state["pixel_mode"]:
        return (
            "Pixel Mode is on: every DOUT follows the screen's top-left pixel, so the gate "
            "would open and close with the stimulus"
        )
    if state["pixel_mode_gb"]:
        return (
            "Pixel Mode GB is on: DOUT 8-23 follow the screen's top-left pixel, and the "
            "reward schedule writes DOUT 0-15 as a whole while it plays"
        )
    if state["pixel_mode_b"] is None:
        return (
            f"whether Pixel Mode B (DOUT 16-23 from the screen) is on cannot be read: "
            f"{state['pixel_mode_b_basis']}. VPixx does not document whether a DOUT schedule "
            f"leaves DOUT 16-23 alone, so the gate is not driven blind; {PYPIXXLIB_HELP}"
        )
    if state["pixel_mode_b"]:
        return (
            "Pixel Mode B is on: DOUT 16-23 follow the screen's top-left pixel, and VPixx "
            "does not document whether a DOUT schedule leaves DOUT 16-23 alone"
        )
    if state["button_schedules"]:
        return (
            "DOUT button schedules are on: a button press would play a stored waveform "
            "onto the port, gate included"
        )
    if state["backlight_pulse"]:
        return (
            "the backlight pulse is on: DOUT 15 gates the display backlight, and the "
            "reward schedule writes DOUT 0-15 as a whole while it plays"
        )
    if state["dout_schedule_running"]:
        return "a DOUT schedule is already running (another program, or a train not ended)"
    if end > state["ram_bytes"]:
        return (
            f"the schedule buffer {address:#x}-{end:#x} runs past the device's RAM "
            f"({state['ram_bytes']:#x} bytes)"
        )
    for name, start, length in (
        ("sample ring", base, size),
        ("camera image", TRACKPIXX_IMAGE_BASE, TRACKPIXX_IMAGE_SIZE),
    ):
        if length > 0 and address < start + length and end > start:
            return (
                f"the schedule buffer {address:#x}-{end:#x} overlaps the TRACKPixx3 {name} "
                f"({start:#x}-{start + length:#x})"
            )
    return None


def write_schedule_words(lib: Any, address: int, words: list[int]) -> None:
    """Write ``words`` to DATAPixx3 RAM from ``address`` in chunks of at most
    VENDOR_RAM_CHUNK_WORDS, each at its own byte offset (two bytes a word),
    reading libdpx's sticky error after every chunk; then read the whole
    buffer back, chunk by chunk, and compare it word for word.

    RewardError, naming the chunk or the first differing word, when a chunk
    fails, a read-back is short, or a word differs. The caller holds the
    link's lock and has started nothing: a refusal here leaves no schedule
    to stop."""
    for start in range(0, len(words), VENDOR_RAM_CHUNK_WORDS):
        chunk = words[start : start + VENDOR_RAM_CHUNK_WORDS]
        lib.DPxWriteRam(address + 2 * start, chunk)
        fault = dpx_fault(lib)
        if fault is not None:
            raise RewardError(
                f"writing schedule words {start}-{start + len(chunk) - 1} to RAM at "
                f"{address + 2 * start:#x} failed: the {HOST_DEVICE} reported {fault}"
            )
    for start in range(0, len(words), VENDOR_RAM_CHUNK_WORDS):
        expected = words[start : start + VENDOR_RAM_CHUNK_WORDS]
        # DPxReadRam's length is in words; it returns a numpy array.
        found = [int(word) for word in lib.DPxReadRam(address + 2 * start, len(expected))]
        fault = dpx_fault(lib)
        if fault is not None:
            raise RewardError(
                f"reading schedule words {start}-{start + len(expected) - 1} back failed: "
                f"the {HOST_DEVICE} reported {fault}"
            )
        if len(found) != len(expected):
            raise RewardError(
                f"reading schedule words back from {address + 2 * start:#x} returned "
                f"{len(found)} words, not {len(expected)}"
            )
        for offset, (got, wanted) in enumerate(zip(found, expected, strict=True)):
            if got != wanted:
                raise RewardError(
                    f"schedule word {start + offset} read back {got:#06x}, not the "
                    f"{wanted:#06x} written: the buffer in RAM is not the train"
                )


DAC_GATE_CALLS = (
    "DPxOpen",
    "DPxClose",
    "DPxSelectDevice",
    "DPxGetError",
    "DPxGetErrorString",
    "DPxClearError",
    "DPxUpdateRegCache",
    "DPxGetDacNumChans",
    "DPxGetDacRange",
    "DPxIsDacSchedRunning",
    "DPxIsDacAdcLoopback",
    "DPxIsDacCalibRaw",
    "DPxIsDacBuffChan",
    "DPxEnableDacBuffChan",
    "DPxDisableDacBuffChan",
    "DPxGetDacValue",
    "DPxSetDacValue",
    "DPxGetRamSize",
    "TPxGetBuffBaseAddr",
    "TPxGetBuffSize",
    "TPxGetAllDACOutput",
    "DPxWriteRam",
    "DPxReadRam",
    "DPxSetDacBuff",
    "DPxSetDacSched",
    "DPxStartDacSched",
    "DPxStopDacSched",
)


def dac_code(volts: float, low: float, high: float) -> int:
    """The DATAPixx3 DAC's 16-bit two's-complement code for ``volts`` on a
    channel whose range is [low, high] (DPxGetDacRange): pypixxlib's own
    conversion (_libdpx.DPxWriteDacBuffer),
    ``floor((v - low) / (high - low) * 65536 - 32768 + 0.5)``, clamped to
    -32768..32767. On a ±10 V channel 0 V is 0 and 5 V is 16384, exactly;
    on ±5 V, 5 V clamps to 32767 (4.99985 V). The voltage each code comes
    to is checked against the pump's bands before anything is written
    (dac_refusal), so a rounding never puts a level outside them."""
    code = math.floor((volts - low) / (high - low) * 65536.0 - 32768.0 + 0.5)
    return max(-32768, min(32767, code))


# A DAC register read back may differ from the code written by one step:
# a ±5 V channel's 5 V clamps to 32767 (one code short of 32768), and VPixx
# documents no exact round trip for the static value. One code is 0.3 mV on
# a ±10 V channel, 0.15 mV on ±5 V. Schedule samples in RAM are compared
# exactly (write_schedule_words).
DAC_READBACK_TOLERANCE_CODES = 1


def dac_codes_match(found: int, wanted: int) -> bool:
    """Whether two unsigned 16-bit DAC codes agree within
    DAC_READBACK_TOLERANCE_CODES (as signed values)."""

    def signed(code: int) -> int:
        code &= 0xFFFF
        return code - 0x10000 if code >= 0x8000 else code

    return abs(signed(found) - signed(wanted)) <= DAC_READBACK_TOLERANCE_CODES


def dac_volts(code: int, low: float, high: float) -> float:
    """The voltage a DAC code stands for on a channel of range [low, high]."""
    signed = code - 0x10000 if code >= 0x8000 else code
    return (signed + 32768) / 65536.0 * (high - low) + low


def build_dac_words(pulses: RewardPulses, *, rest: int, active: int) -> list[int]:
    """The DAC schedule samples for one reward train on one channel: one
    16-bit word per millisecond, as the RAM holds them (two's complement,
    unsigned 0..65535), one word at rest first, ``n_pulses`` of ``pulse_ms``
    active and ``inter_pulse_ms`` at rest, one more word at rest last
    whatever came before. Longer than MAX_GATE_WORDS is refused (ValueError)
    before any word is made."""
    if pulses.pulse_ms < 1 or pulses.n_pulses < 1:
        raise ValueError(
            f"cannot build reward gate samples from {pulses!r}: n_pulses and pulse_ms must be "
            f">= 1 (a zero-length or zero-count delivery never opens the gate)"
        )
    count = gate_word_count(pulses)
    if count > MAX_GATE_WORDS:
        raise ValueError(
            f"a reward train of {count} samples is longer than the {MAX_GATE_WORDS} the gate's "
            f"schedule buffer holds; it is refused, never shortened"
        )
    rest_word, active_word = rest & 0xFFFF, active & 0xFFFF
    on = round(pulses.pulse_ms * SAMPLE_RATE_HZ / 1000)
    off = round(pulses.inter_pulse_ms * SAMPLE_RATE_HZ / 1000)
    return [rest_word, *([active_word] * on + [rest_word] * off) * pulses.n_pulses, rest_word]


def read_dac_state(lib: Any, cfg: RewardHwConfig) -> dict[str, Any]:
    """Read what decides whether a reward gate on ``cfg``'s analog output is
    safe to drive. No output value is written; one register-cache round trip
    (DPxUpdateRegCache writes libdpx's cache back, then reads). The caller
    holds the DATAPixx3 link's lock with the DATAPixx3 selected. A device
    fault, or a call this pypixxlib lacks or rejects, raises RewardError —
    except the TRACKPixx3 analog-output mode, which is recorded as unknown
    (``tracker_analog_mode`` None) for gate_refusal to refuse."""
    channel = dac_channel_of(cfg.channel)
    assert channel is not None  # config validates this
    try:
        lib.DPxUpdateRegCache()
        channels = int(lib.DPxGetDacNumChans())
        low, high = (float(v) for v in lib.DPxGetDacRange(channel))
        buffered = [c for c in range(channels) if lib.DPxIsDacBuffChan(c)]
        value = int(lib.DPxGetDacValue(channel)) & 0xFFFF
        base, size = int(lib.TPxGetBuffBaseAddr()), int(lib.TPxGetBuffSize())
        state: dict[str, Any] = {
            "dac_channels": channels,
            "dac_range_v": [low, high],
            "dac_schedule_running": bool(lib.DPxIsDacSchedRunning()),
            "dac_adc_loopback": bool(lib.DPxIsDacAdcLoopback()),
            "dac_calib_raw": bool(lib.DPxIsDacCalibRaw()),
            "dac_buffered_channels": buffered,
            # The static register as libdpx reads it back: register evidence,
            # not a measurement of the pin.
            "dac_value": value,
            "ram_bytes": int(lib.DPxGetRamSize()),
            "trackpixx_ring": [base, size],
        }
    except (AttributeError, TypeError) as e:
        raise RewardError(
            f"reward gate {cfg.line}: this pypixxlib lacks or rejects a call alhazen needs "
            f"({type(e).__name__}: {e}); {PYPIXXLIB_HELP}"
        ) from e
    # The TRACKPixx3 can drive the DACs with eye data. TPxGetAllDACOutput
    # returns its analog-output mode word; 0 means no DAC is driven by the
    # tracker. How the word maps to channels is not documented (one byte per
    # DAC is only inferred), so ANY non-zero word is treated as driving this
    # channel: the gate opens only when the tracker drives no DAC at all.
    # pypixxlib's wrapper as VPixx publishes it declares an argument the C
    # call does not take and raises TypeError; the lab's install (argtypes
    # None) calls it with none. A failure is an unknown mode, never 0.
    try:
        mode = int(lib.TPxGetAllDACOutput()) & 0xFFFFFFFF
        state["tracker_analog_mode"] = mode
        state["tracker_analog_basis"] = "read from the device"
    except (AttributeError, TypeError) as e:
        state["tracker_analog_mode"] = None
        state["tracker_analog_basis"] = f"unknown: TPxGetAllDACOutput failed ({e})"
    fault = dpx_fault(lib)
    if fault is not None:
        raise RewardError(f"reward gate {cfg.line}: the {HOST_DEVICE} reported {fault}")
    # The two levels the gate will drive, and what they come to on this
    # channel's range (dac_refusal holds them to the pump's bands).
    if high > low:
        high_code = dac_code(cfg.voltage, low, high)
        zero_code = dac_code(0.0, low, high)
        state["levels_v"] = {
            "high": dac_volts(high_code & 0xFFFF, low, high),
            "low": dac_volts(zero_code & 0xFFFF, low, high),
        }
        rest, active = (
            (high_code, zero_code) if cfg.polarity == "active_low" else (zero_code, high_code)
        )
        state["rest_code"], state["active_code"] = rest & 0xFFFF, active & 0xFFFF
        state["gate_level_before"] = (
            "at rest"
            if dac_codes_match(value, state["rest_code"])
            else "ACTIVE"
            if dac_codes_match(value, state["active_code"])
            else f"{dac_volts(value, low, high):.3f} V"
        )
    return state


def dac_refusal(state: dict[str, Any], cfg: RewardHwConfig) -> str | None:
    """Why a reward gate must not be driven on this analog output, or None."""
    channel = dac_channel_of(cfg.channel)
    assert channel is not None
    low, high = state["dac_range_v"]
    address = cfg.dac_buffer_address
    end = address + DATAPIXX_DOUT_BUFFER_BYTES
    base, size = state["trackpixx_ring"]
    if channel >= state["dac_channels"]:
        return f"this device has {state['dac_channels']} DAC channel(s), not DAC{channel}"
    if not (low <= 0.0 and high >= cfg.voltage and high > low):
        return (
            f"DAC{channel}'s range is {low:g} to {high:g} V, which does not hold 0 V and the "
            f"gate's {cfg.voltage:g} V"
        )
    levels = state["levels_v"]
    if not (0.0 <= levels["low"] < GATE_LOW_MAX_V):
        return f"0 V comes to {levels['low']:.4f} V on DAC{channel}, outside the pump's LOW band"
    if not (GATE_HIGH_MIN_V < levels["high"] <= GATE_HIGH_MAX_V):
        return (
            f"{cfg.voltage:g} V comes to {levels['high']:.4f} V on DAC{channel}, outside the "
            f"pump's HIGH band (above {GATE_HIGH_MIN_V:g}, at most {GATE_HIGH_MAX_V:g} V)"
        )
    if state["dac_calib_raw"]:
        return (
            "DAC raw mode is on: DAC data bypasses the hardware calibration, so the gate's "
            "voltages cannot be relied on to stay inside the pump's input bands"
        )
    if state["dac_adc_loopback"]:
        return "DAC-ADC loopback is on: the analog inputs are fed from the DAC outputs"
    if state["tracker_analog_mode"] is None:
        return (
            f"whether the TRACKPixx3 drives DAC{channel} with eye data cannot be read "
            f"({state['tracker_analog_basis']}). Not assumed off; {PYPIXXLIB_HELP}"
        )
    if state["tracker_analog_mode"] != 0:
        return (
            f"the TRACKPixx3 analog output is on (mode word "
            f"{state['tracker_analog_mode']:#010x}): it drives DAC outputs with eye data, and "
            f"which DACs it drives is not documented, so DAC{channel} is not assumed free (the "
            f"gate could follow the eye). Turn the tracker's analog output off, or use a "
            f"digital-output gate with separate sync hardware"
        )
    if state["dac_schedule_running"]:
        return "a DAC schedule is already running (another program, or a train not ended)"
    others = [c for c in state["dac_buffered_channels"] if c != channel]
    if others:
        return (
            f"DAC channel(s) {others} are set up for schedule buffering by someone else: a DAC "
            f"schedule would interleave their samples with the gate's"
        )
    if end > state["ram_bytes"]:
        return (
            f"the schedule buffer {address:#x}-{end:#x} runs past the device's RAM "
            f"({state['ram_bytes']:#x} bytes)"
        )
    for name, start, length in (
        ("sample ring", base, size),
        ("camera image", TRACKPIXX_IMAGE_BASE, TRACKPIXX_IMAGE_SIZE),
    ):
        if length > 0 and address < start + length and end > start:
            return (
                f"the schedule buffer {address:#x}-{end:#x} overlaps the TRACKPixx3 {name} "
                f"({start:#x}-{start + length:#x})"
            )
    return None


class _DoutOutput:
    """A gate on a Digital Out bit, timed by the DOUT schedule (the port's
    whole low 16 bits while it plays): read_gate_state / gate_refusal /
    build_gate_words, the DOUT static register for rest."""

    calls = GATE_CALLS
    noun = "digital-output"

    def __init__(self, cfg: RewardHwConfig) -> None:
        bit = dout_bit_of(cfg.channel)
        assert bit is not None  # config validates this
        self.bit = bit
        self.mask = 1 << bit
        self.rest = self.mask if cfg.polarity == "active_low" else 0
        self.address = cfg.dout_buffer_address
        self.rest_name = "HIGH" if self.rest else "LOW"

    def read(self, lib: Any, cfg: RewardHwConfig) -> tuple[dict[str, Any], str | None]:
        state = read_gate_state(lib, cfg)
        return state, gate_refusal(state, cfg)

    def resting_before(self, state: dict[str, Any]) -> bool:
        return state["gate_level_before"] == self.rest_name

    def reserve(self, link: Any, owner: object) -> None:
        link.reserve(owner, self.mask, schedules=True)

    def release_output(self, lib: Any) -> str | None:
        """Nothing to undo: a DOUT gate changes no mode on the device."""
        return None

    def write_rest(self, lib: Any) -> str | None:
        lib.DPxSetDoutValue(self.rest, self.mask)
        lib.DPxUpdateRegCache()
        level = int(lib.DPxGetDoutValue()) & self.mask
        fault = dpx_fault(lib)
        if fault is not None:
            return f"the {HOST_DEVICE} reported {fault}"
        if level != self.rest:
            return f"it reads {'HIGH' if level else 'LOW'} after being set {self.rest_name}"
        return None

    def words(self, pulses: RewardPulses, state: dict[str, Any], cfg: RewardHwConfig) -> list[int]:
        return build_gate_words(
            pulses,
            bit=self.bit,
            polarity=cfg.polarity or "active_low",
            port_value=state["dout_value"],
        )

    def prepare(self, lib: Any) -> None:
        return  # the DOUT schedule has no per-channel buffering to set

    def start(self, lib: Any, words: list[int]) -> None:
        # VPixx's documented DOUT schedule sequence (docs.vpixx.com, "Send a
        # digital output trigger on VSync"): DPxSetDoutBuff (exactly the
        # words: never wraps), DPxSetDoutSched with a count (countdown),
        # DPxStartDoutSched, DPxUpdateRegCache.
        lib.DPxSetDoutBuff(self.address, len(words) * 2)
        lib.DPxSetDoutSched(0, SAMPLE_RATE_HZ, "hz", len(words))
        lib.DPxStartDoutSched()
        lib.DPxUpdateRegCache()

    def running(self, lib: Any) -> bool:
        return bool(lib.DPxIsDoutSchedRunning())

    def stop(self, lib: Any) -> None:
        lib.DPxStopDoutSched()


class _DacOutput:
    """A gate on a DAC channel of the Analog I/O port, timed by the DAC
    schedule with only that channel buffered: read_dac_state / dac_refusal
    / build_dac_words, the DAC static value (DPxSetDacValue) for rest. Uses
    no digital output."""

    calls = DAC_GATE_CALLS
    noun = "analog-output"

    def __init__(self, cfg: RewardHwConfig) -> None:
        channel = dac_channel_of(cfg.channel)
        assert channel is not None  # config validates this
        self.channel = channel
        self.address = cfg.dac_buffer_address
        self.rest_name = f"{cfg.voltage:g} V" if cfg.polarity == "active_low" else "0 V"
        # Set from the channel's range by the first read (read_dac_state).
        self.rest_code: int | None = None
        self.active_code: int | None = None
        # True once prepare() switched this channel's buffering on (so close
        # switches it off again); a channel found buffered is left as found.
        self.buffering_enabled_here = False

    def read(self, lib: Any, cfg: RewardHwConfig) -> tuple[dict[str, Any], str | None]:
        state = read_dac_state(lib, cfg)
        refusal = dac_refusal(state, cfg)
        if refusal is None:
            self.rest_code, self.active_code = state["rest_code"], state["active_code"]
        return state, refusal

    def resting_before(self, state: dict[str, Any]) -> bool:
        return state.get("gate_level_before") == "at rest"

    def reserve(self, link: Any, owner: object) -> None:
        link.reserve_dac(owner, self.channel)

    def write_rest(self, lib: Any) -> str | None:
        if self.rest_code is None:
            return "the DAC channel's range was never read"
        lib.DPxSetDacValue(self._signed(self.rest_code), self.channel)
        lib.DPxUpdateRegCache()
        value = int(lib.DPxGetDacValue(self.channel)) & 0xFFFF
        fault = dpx_fault(lib)
        if fault is not None:
            return f"the {HOST_DEVICE} reported {fault}"
        if not dac_codes_match(value, self.rest_code):
            return (
                f"DAC{self.channel} reads code {value:#06x} after being set {self.rest_code:#06x}"
            )
        return None

    def words(self, pulses: RewardPulses, state: dict[str, Any], cfg: RewardHwConfig) -> list[int]:
        return build_dac_words(pulses, rest=state["rest_code"], active=state["active_code"])

    def prepare(self, lib: Any) -> None:
        """Buffer this channel, so the schedule reads one word per sample
        for it. Another buffered channel is refused before this (dac_refusal:
        it would interleave), never switched off; the result is read back."""
        channels = int(lib.DPxGetDacNumChans())
        was_buffered = bool(lib.DPxIsDacBuffChan(self.channel))
        lib.DPxEnableDacBuffChan(self.channel)
        lib.DPxUpdateRegCache()
        buffered = [c for c in range(channels) if lib.DPxIsDacBuffChan(c)]
        if not was_buffered:
            self.buffering_enabled_here = True
        fault = dpx_fault(lib)
        if fault is not None:
            raise RewardError(f"setting DAC buffering failed: the {HOST_DEVICE} reported {fault}")
        if buffered != [self.channel]:
            raise RewardError(
                f"DAC buffering reads back as channels {buffered}, not only DAC{self.channel}"
            )

    def start(self, lib: Any, words: list[int]) -> None:
        # pypixxlib's DPxSetDacSchedule does DPxSetDacSched(onset, rate,
        # units, count) and DPxSetDacBuff(address, frames * channels * 2);
        # with one buffered channel a frame is one word. Count > 0 enables
        # the countdown, and the buffer is exactly the words: never wraps.
        lib.DPxSetDacBuff(self.address, len(words) * 2)
        lib.DPxSetDacSched(0, SAMPLE_RATE_HZ, "hz", len(words))
        lib.DPxStartDacSched()
        lib.DPxUpdateRegCache()

    def running(self, lib: Any) -> bool:
        return bool(lib.DPxIsDacSchedRunning())

    def stop(self, lib: Any) -> None:
        lib.DPxStopDacSched()

    def release_output(self, lib: Any) -> str | None:
        """Switch the channel's schedule buffering off again if prepare()
        switched it on, and read that back, so a later gate on another DAC
        channel (or another program's DAC schedule) is not refused because
        of this one. A channel found buffered when the gate opened is left
        as found. The caller has already written and read back rest."""
        if not self.buffering_enabled_here:
            return None
        lib.DPxDisableDacBuffChan(self.channel)
        lib.DPxUpdateRegCache()
        fault = dpx_fault(lib)
        if fault is not None:
            return f"the {HOST_DEVICE} reported {fault} while releasing DAC buffering"
        if lib.DPxIsDacBuffChan(self.channel):
            return f"DAC{self.channel} still reads as buffered after being released"
        self.buffering_enabled_here = False
        return None

    @staticmethod
    def _signed(code: int) -> int:
        """DPxSetDacValue takes the 16-bit value as a signed int."""
        return code - 0x10000 if code >= 0x8000 else code


def _output_for(cfg: RewardHwConfig) -> _DoutOutput | _DacOutput:
    return _DacOutput(cfg) if dac_channel_of(cfg.channel) is not None else _DoutOutput(cfg)


def probe_datapixx_gate(cfg: RewardHwConfig) -> dict[str, Any]:
    """The Measure rig's connection check for a DATAPixx3 gate (digital or
    analog output): open the DATAPixx3, read what decides whether the gate
    is safe, and release it. No output value is changed, not even the rest
    level; reading the registers takes one register-cache round trip.
    Returns the state read and ``refusal`` (None when a gate could be opened
    on it). Raises RewardError when pypixxlib, one of its calls or the
    device is missing."""
    try:
        libdpx = load_libdpx()
    except ImportError as e:
        raise RewardError(pypixxlib_missing_message()) from e
    output = _output_for(cfg)
    missing = missing_calls(libdpx, output.calls)
    if missing:
        raise RewardError(
            f"this pypixxlib lacks {', '.join(missing)}, which the DATAPixx3 reward gate "
            f"needs; {PYPIXXLIB_HELP}"
        )
    link = dpx_link(libdpx)
    probe = object()  # a holder of its own, so the link's count stays honest
    link.acquire(f"reading the {HOST_DEVICE}'s outputs", RewardError)
    try:
        try:
            link.connect(probe)
            state, refusal = output.read(libdpx, cfg)
        except RuntimeError as e:
            raise RewardError(f"reward gate {cfg.line}: {e}") from e
        finally:
            if link.release(probe):
                libdpx.DPxClose()
    finally:
        link.lock.release()
    return {**state, "refusal": refusal}


class _CompletionNotObserved(RewardError):
    """The schedule's end could not be asked about: the link stayed busy."""


class DatapixxReward:
    """Delivers reward by holding a pump's TTL gate from a DATAPixx3 output,
    timed by the device's own hardware schedule: a Digital Out bit (DOUT
    schedule, ``channel: dout<N>``) or an analog output on the Analog I/O
    port (DAC schedule, ``channel: dac<N>``, 0 V and ``voltage`` as its two
    levels), via _DoutOutput or _DacOutput respectively.

    A DAC gate uses no digital output: DATAPixx3 sync lines may share the
    device with it. A DOUT gate owns the whole digital-output port while
    open (its schedule writes DOUT 0-15 as a whole), so no DATAPixx3 sync
    line may share the device with it.

    Built for the WPI SP220i's Gate input (TTL I/O pin 4 against ground on
    pin 3): ``polarity: active_low`` rests the line HIGH and holds it LOW
    while dispensing. The pump runs at the rate and syringe set on its own
    panel for as long as the gate is held, so the dose is rate × gate time:
    the rig declares both (``RewardHwConfig.pump``) and a reward calibration
    is valid only for the settings it was measured at.

    What a delivery proves: the DATAPixx3 held the exact train in RAM (read
    back word for word), accepted and played the schedule, and the gate's
    static DOUT bit or DAC value read back at rest before and after it.
    A register read-back is not a measurement of the pin's voltage, and nothing here
    shows the pump ran or liquid flowed (the pump's Run output is not read):
    the delivery is *commanded*; the volume is the reward calibration's.

    Safety, in order of what can be promised:

    - **Refused before any output write.** Preflight checks the selected
      output. For DOUT gates (read_gate_state / gate_refusal): Pixel
      Mode (DOUT 0-23), Pixel Mode GB (8-23, inside the schedule's 0-15),
      Pixel Mode B (16-23: VPixx does not document whether a schedule leaves
      them alone), or a Pixel Mode B this pypixxlib cannot read on firmware
      that has it; DOUT button schedules (they play stored waveforms from
      this buffer region), the backlight pulse (DOUT 15, inside the schedule
      word), and another DOUT schedule already running are refused.
      For DAC gates (read_dac_state / dac_refusal): a missing channel,
      a range not containing 0 V and ``voltage``, quantized levels outside
      the pump's LOW/HIGH bands, raw calibration mode, DAC-ADC loopback,
      TRACKPixx3 analog output enabled or unreadable, a running DAC schedule,
      or another DAC channel buffered for scheduling are refused. Neither
      gate turns conflicting modes off. Both refuse a buffer overlapping
      the TRACKPixx3 sample ring or camera image or extending past RAM.
      Missing required SDK calls (GATE_CALLS for DOUT, DAC_GATE_CALLS for
      DAC) are rejected before opening the device.
    - **Only its own output.** DOUT static writes mask only the gate's bit;
      train words preserve the other low bits from the static register.
      DAC static writes use only the gate's channel; only that channel is
      buffered for the DAC schedule, and the buffering is read back.
    - **Rest first, the train exact.** Rest is written with DPxSetDoutValue
      and its masked bit read back, or DPxSetDacValue and its channel's code
      read back within one DAC code. The static output is set to rest
      and read back at open and before every train; the train is written in
      chunks pypixxlib transfers whole, read back word for word, and started
      only when it matches; rest is read back again after it.
    - **Hardware-timed and finite.** One schedule of fixed length with
      countdown, never wrapping; it ends on the device even if this process
      dies mid-train. Python only waits to ask whether it has ended, and
      says so when it could not ask (the shared link stayed busy) rather
      than calling the schedule stuck.
    - **Faults:** once a train is started, any fault stops the schedule
      (``DPxStopDoutSched`` for DOUT, ``DPxStopDacSched`` for DAC, never
      ``DPxStopAllScheds``), writes rest once
      and raises RewardUncertainError — the delivery is UNCERTAIN, never
      retried — with ``LINE STATE UNCERTAIN`` when rest could not be
      confirmed. A fault before the start (refusal, RAM write or read-back)
      raises RewardError with nothing played.
    - **What software cannot promise:** the line's level when the DATAPixx3
      powers up, resets, loses USB or power, or before this process first
      opens it. The bench protocol (docs/datapixx-reward.md) covers powering
      the pump only after rest is set, and the physical stop.

    Every libdpx call runs under the DATAPixx3 link's lock with the
    DATAPixx3 selected first (devices/vpixx.py), shared with a TRACKPixx3
    tracker; the lock is released between completion polls, and the device
    is closed only by the link's last holder. A TRACKPixx3 on the same
    DATAPixx3 must be connected first (the session
    builder does so): pypixxlib's TRACKPixx3() would otherwise open the
    device a second time, and the tracker refuses that.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(self, cfg: RewardHwConfig) -> None:
        if cfg.backend != "datapixx" or cfg.polarity is None:
            raise RewardError(f"not a DATAPixx3 reward line: {cfg!r}")  # config validates this
        if dout_bit_of(cfg.channel) is None and dac_channel_of(cfg.channel) is None:
            raise RewardError(f"not a DATAPixx3 reward channel: {cfg.channel!r}")
        try:
            libdpx = load_libdpx()
        except ImportError as e:
            # Loud at construction, never a silent no-op backend (NidaqReward).
            raise RewardError(
                pypixxlib_missing_message() + " Or use reward backend 'simulated'."
            ) from e
        self._out = _output_for(cfg)
        missing = missing_calls(libdpx, self._out.calls)
        if missing:
            raise RewardError(
                f"reward gate {cfg.line}: this pypixxlib lacks {', '.join(missing)}, which the "
                f"gate needs. Nothing was opened; {PYPIXXLIB_HELP}"
            )
        self._cfg = cfg
        self._lib = libdpx
        self._link = dpx_link(libdpx)
        self._closed = False
        # The last look at the device (check-rig's evidence) and the last
        # train's numbers (what was played, and when it was seen done).
        self.preflight: dict[str, Any] = {}
        self.last_train: dict[str, Any] | None = None
        self._link.acquire(f"opening the reward gate on {cfg.line}", RewardError)
        try:
            try:
                self._link.connect(self)
            except RuntimeError as e:
                raise RewardError(f"reward gate {cfg.line}: {e}") from e
            try:
                self.preflight = self._preflight()
                self._out.reserve(self._link, self)
                problem = self._out.write_rest(self._lib)
                if problem is not None:
                    raise RewardUncertainError(
                        f"reward gate {cfg.line}: could not set its rest level ({problem}). "
                        f"{_UNCERTAIN}"
                    )
            except ValueError as e:
                self._release()
                raise RewardError(f"reward gate {cfg.line}: {e}") from e
            except BaseException:
                self._release()
                raise
        finally:
            self._link.lock.release()
        before = self.preflight.get("gate_level_before")
        if not self._out.resting_before(self.preflight):
            log.warning(
                "reward gate %s read %s when opened — not its rest level (%s) for a %s gate: "
                "anything already wired to it may have been running. Its register now reads "
                "at rest.",
                cfg.line,
                before,
                self._out.rest_name,
                cfg.polarity,
            )
        log.info(
            "reward gate on %s %s (%s, rests %s); pump declared as %s",
            HOST_DEVICE,
            cfg.channel,
            cfg.polarity,
            self._out.rest_name,
            cfg.pump,
        )

    # ------------------------------------------------------------------

    def deliver(self, pulses: RewardPulses) -> None:
        self.last_timing = None
        if self._closed:
            raise RewardError("reward delivery requested after the reward gate was closed")
        if pulses.n_pulses == 0 or pulses.pulse_ms == 0:
            # As NidaqReward: deliberately empty, a logged no-op.
            log.info("reward delivery skipped: %s delivers nothing", pulses)
            return
        line = self._cfg.line
        count = gate_word_count(pulses)
        if count > MAX_GATE_WORDS:
            # Refused before anything is built or touched: never shortened.
            raise RewardError(
                f"a reward train of {count} ms on {line} is longer than the {MAX_GATE_WORDS} ms "
                f"the gate's schedule buffer holds; nothing was played"
            )
        words: list[int] = []
        start_error: BaseException | None = None
        self._link.acquire(f"starting a reward train on {line}", RewardError)
        try:
            # Refusals, a rest that will not read back and a buffer that will
            # not read back raise from here with nothing played.
            state = self._preflight()
            problem = self._out.write_rest(self._lib)
            if problem is not None:
                raise RewardUncertainError(
                    f"reward train on {line} not started: the gate's rest level could not be "
                    f"confirmed before it ({problem}). {_UNCERTAIN}"
                )
            words = self._out.words(pulses, state, self._cfg)
            try:
                self._out.prepare(self._lib)
                write_schedule_words(self._lib, self._out.address, words)
            except RewardError as e:
                raise RewardError(f"reward train on {line} not started: {e}") from e
            before_start = time.monotonic()
            try:
                self._start_schedule(words)
            except BaseException as e:  # reported below, with the line's state
                start_error = e
            # Software reads either side of the call that starts the
            # schedule: the gate opened between them, if it opened. Kept
            # even when the start then reports a fault.
            self.last_timing = {
                "start_not_before": before_start,
                "start_not_after": time.monotonic(),
                "train_s": len(words) / SAMPLE_RATE_HZ,
            }
        finally:
            self._link.lock.release()
        if start_error is not None:
            self._fail(f"starting the train on {line}", start_error)
        started = time.monotonic()
        length_s = len(words) / SAMPLE_RATE_HZ
        try:
            self._wait_for_schedule(length_s, started)
        except BaseException as e:  # a fault, a stuck or unobserved schedule, an interrupt
            self._fail(f"waiting for the train on {line} to finish", e)
        done_s = time.monotonic() - started
        self.last_timing["end_seen_by"] = time.monotonic()
        # The train has already played. A lock timeout or an SDK exception
        # in this last confirmation cannot become a definite no-delivery
        # failure just because it did not originate as RewardError.
        try:
            self._link.acquire(f"checking the reward gate on {line} after a train", RewardError)
            try:
                self._select()
                problem = self._out.write_rest(self._lib)
                if problem is not None:
                    raise RewardError(problem)
            finally:
                self._link.lock.release()
        except Exception as error:
            raise RewardUncertainError(
                f"the reward train on {line} finished, but the gate's register did not read "
                f"back at rest ({type(error).__name__}: {error}). {_UNCERTAIN}"
            ) from error
        self.last_train = {
            "samples": len(words),
            "train_s": length_s,
            "seen_done_after_s": round(done_s, 4),
        }

    def close(self) -> None:
        """Stop this gate's schedule if it runs, leave the gate at rest, read
        it back, and release the DATAPixx3 — closing it only as the link's
        last holder. Raises RewardError when the rest level could not be
        confirmed (after releasing).

        When the link cannot be had (another libdpx call is stuck), nothing
        is released and the gate stays closable: a later close() tries
        again. Its holder entry is never removed without the lock."""
        if self._closed:
            return
        if not self._link.lock.acquire(timeout=_LINK_TIMEOUT_S):
            raise RewardError(
                f"the reward gate on {self._cfg.line} could not be closed yet: another call into "
                f"the {HOST_DEVICE} has not returned. It is still open; close() may be called "
                f"again. {_UNCERTAIN}"
            )
        problem: str | None = None
        try:
            self._closed = True
            try:
                self._select()
                self._lib.DPxUpdateRegCache()
                if self._out.running(self._lib):
                    self._out.stop(self._lib)
                problem = self._out.write_rest(self._lib)
                if problem is None:
                    problem = self._out.release_output(self._lib)
            except Exception as e:  # pypixxlib's exception type cannot be named off the rig
                problem = f"{type(e).__name__}: {e}"
            finally:
                self._release()
        finally:
            self._link.lock.release()
        if problem is not None:
            raise RewardUncertainError(
                f"reward gate {self._cfg.line} at close: {problem}. {_UNCERTAIN}"
            )

    # ------------------------------------------------------------------
    # Under the link's lock
    # ------------------------------------------------------------------

    def _select(self) -> None:
        try:
            self._link.select()
        except RuntimeError as e:
            raise RewardError(f"reward gate {self._cfg.line}: {e}") from e

    def _preflight(self) -> dict[str, Any]:
        """Select the DATAPixx3, then read what decides whether a train is
        safe (no output value written); refuse (RewardError) with the reason
        if it is not. The caller holds the link's lock."""
        self._select()
        state, refusal = self._out.read(self._lib, self._cfg)
        if refusal is not None:
            before = state.get("gate_level_before")
            warning = ""
            if before is not None and not self._out.resting_before(state):
                warning = (
                    f" The gate currently reads {before}, not its rest level "
                    f"({self._out.rest_name}) for a {self._cfg.polarity} gate: whatever is wired "
                    f"to it (the pump) may be RUNNING now; alhazen wrote nothing to it."
                )
            raise RewardError(
                f"reward gate {self._cfg.line} refused before any {self._out.noun} write: "
                f"{refusal}. alhazen does not change this setting for you — another program or "
                f"the recording may rely on it.{warning}"
            )
        return state

    def _start_schedule(self, words: list[int]) -> None:
        """Start the finite schedule over the words already in RAM (written
        and read back by write_schedule_words). The caller holds the link's
        lock with the DATAPixx3 selected."""
        self._out.start(self._lib, words)
        fault = dpx_fault(self._lib)
        if fault is not None:
            raise RewardError(f"the {HOST_DEVICE} reported {fault}")

    def _wait_for_schedule(self, length_s: float, started: float) -> None:
        """Return once the device reports the schedule ended; raise if it
        reports a fault, if it still reports running long past its length
        (confirmed stuck), or if it could not be asked by then because the
        shared link stayed busy (_CompletionNotObserved: the schedule is
        finite and ends on the device by itself, but its end was not seen).
        Sleeps are for when to ask, never for how long the gate is held;
        the link's lock is taken for each question and released between
        them, and a busy link before the deadline means wait and ask again."""
        lead = length_s - _SCHEDULE_POLL_LEAD_S
        if lead > 0:
            time.sleep(lead)
        deadline = started + length_s + _SCHEDULE_SLACK_S
        while True:
            remaining = deadline - time.monotonic()
            if not self._link.lock.acquire(timeout=max(remaining, 0.0)):
                raise _CompletionNotObserved(
                    f"the schedule's end could not be observed: the {HOST_DEVICE} link stayed "
                    f"busy (another libdpx call held it) until {_SCHEDULE_SLACK_S:g} s past the "
                    f"train's own {length_s:g} s. The schedule is finite and ends on the device "
                    f"by itself, but its end was not seen"
                )
            try:
                self._select()
                self._lib.DPxUpdateRegCache()
                running = self._out.running(self._lib)
                fault = dpx_fault(self._lib)
            finally:
                self._link.lock.release()
            if fault is not None:
                raise RewardError(f"the {HOST_DEVICE} reported {fault}")
            if not running:
                return
            if time.monotonic() > deadline:
                raise RewardError(
                    f"the {HOST_DEVICE} still reported the schedule running {_SCHEDULE_SLACK_S:g} "
                    f"s after the train's own {length_s:g} s (confirmed stuck)"
                )
            time.sleep(_SCHEDULE_POLL_S)

    def _release(self) -> None:
        """Leave the link; close the device if this was its last holder. The
        caller holds the lock."""
        if self._link.release(self):
            self._lib.DPxClose()

    # ------------------------------------------------------------------

    def _fail(self, doing: str, error: BaseException) -> None:
        """Stop the started schedule once, write rest once, and raise
        RewardUncertainError saying what failed and whether the register
        read back at rest. The delivery is uncertain, never retried. A stop
        takes effect at the next register write (VPixx), which is the rest
        write itself (no register write in between); nothing documents the
        output returning to rest by itself, so rest is always written and
        read back."""
        settled: str | None
        if self._link.lock.acquire(timeout=_LINK_TIMEOUT_S):
            try:
                try:
                    self._select()
                    # One register write carries both: the stop and the rest
                    # level (write_rest does the DPxUpdateRegCache). A separate
                    # write for the stop would leave a train stopped on an
                    # active sample holding the gate for one more round trip.
                    self._out.stop(self._lib)
                    settled = self._out.write_rest(self._lib)
                except Exception as e:  # pypixxlib's exception type cannot be named off the rig
                    settled = f"{type(e).__name__}: {e}"
            finally:
                self._link.lock.release()
        else:
            settled = f"the {HOST_DEVICE} link stayed busy"
        outcome = (
            "the schedule was stopped and the gate's register read back at rest. The delivery "
            "is UNCERTAIN (some or all of the train may have run) and is NOT retried"
            if settled is None
            else f"stopping it failed too ({settled}). The delivery is UNCERTAIN. {_UNCERTAIN}"
        )
        message = f"reward failed while {doing}: {type(error).__name__}: {error}; {outcome}"
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            log.error(message)
            raise error
        raise RewardUncertainError(message) from error


# How long DatapixxReward waits for the DATAPixx3 link when it must reach the
# device to make the line safe (close, or after a failure): the link's own
# bound (devices/vpixx.py).
_LINK_TIMEOUT_S = 2.0


# How long a wait for the reward worker goes before it says so in the log.
# Not a timeout — a pump train has no business being cut short, and NidaqReward
# bounds its own hardware wait — but a session sitting silently on a stuck
# delivery must at least show up in the log as exactly that.
_WAIT_WARNING_S = 5.0


@dataclass
class _Job:
    """One delivery, waiting in the worker's line or on the valve.

    ``request`` is set for a mid-trial request (reported back through the
    completion queue, drained by the session thread). ``finished`` is set for
    a synchronous delivery (manual reward, end-of-trial pay), whose caller is
    blocked on it and gets any error re-raised on its own thread.
    """

    pulses: RewardPulses
    request: RewardRequest | None = None
    finished: threading.Event | None = None
    error: BaseException | None = None
    # The delivery's id and its times on the worker's clock (RewardTrace).
    request_id: str = ""
    requested: float | None = None
    queued: float | None = None
    dispatched: float | None = None
    returned: float | None = None
    hardware_start: dict[str, Any] | None = None
    hardware_end: dict[str, Any] | None = None
    # Why they are unknown, when the dispenser's own timing was unusable.
    hardware_timing_note: str | None = None
    # What the backend says of the train it played (RewardTrace.output);
    # None from a backend that says nothing, and then not in the trace.
    output: dict[str, Any] | None = None
    # A manual reward queued without a waiting caller (submit_manual).
    manual: bool = False
    delivered_nothing: bool = False

    def trace(self) -> RewardTrace:
        timing: dict[str, Any] = {
            "clock": "session",
            "requested": self.requested,
            "queued": self.queued,
            "dispatched": self.dispatched,
            "returned": self.returned,
            "hardware_start": self.hardware_start,
            "hardware_end": self.hardware_end,
            "hardware_timing_note": self.hardware_timing_note,
        }
        if self.output is not None:
            timing["output"] = self.output
        return RewardTrace(
            request_id=self.request_id,
            timing=timing,
            delivered_nothing=self.delivered_nothing,
        )

    def completion(self, **how: Any) -> RewardCompletion:
        assert self.request is not None
        trace = self.trace()
        return RewardCompletion(
            request=self.request,
            request_id=trace.request_id,
            timing=trace.timing,
            manual=self.manual,
            delivered_nothing=self.delivered_nothing,
            **how,
        )


class _MonotonicClock:
    def now(self) -> float:
        return time.monotonic()


class QueuedReward:
    """One dispenser, one valve, one delivery at a time — on a worker thread.

    Wraps the rig's dispenser for a task that asks for reward mid-trial
    (``Task.mid_trial_reward``). Every delivery the session makes goes through
    it, so none ever overlaps another on the valve:

    - ``submit(request)`` — a mid-trial drop, from the engine. Returns at once
      with how many deliveries are ahead of it, because an 8 s pursuit at
      120 Hz cannot absorb a 200 ms pulse train inside a frame. Its outcome
      comes back through ``completed()``. Requests that arrive while one is
      delivering wait their turn; none is dropped or merged.
    - ``deliver(pulses)`` — the end-of-trial pay. Waits behind whatever is
      queued, then for its own delivery, and re-raises a failure on the
      caller's thread — the same contract as any ``RewardDispenser``, which
      is why the runner need not know it holds this rather than the device.
      Never cancelled.
    - ``deliver_manual(pulses)`` — the experimenter's manual reward (the ``r``
      key during a trial, R in the pause menu). The same synchronous contract
      as ``deliver``, but it overrides the queue: every drop still waiting is
      cancelled (reported through ``completed()``, never delivered), and the
      manual reward is delivered once, as soon as the delivery already on the
      valve finishes. Drops asked for after it queue as usual.

    So the order at the valve is: the delivery on it finishes (it is never
    cut short — ``deliver_manual`` says why); then the oldest waiting manual
    reward; then the oldest of everything else — which, once a manual reward
    has emptied the queue of drops, is only what was asked for after it.

    The fault latch: a delivery that ends in RewardUncertainError — from any
    backend — leaves the line in a state nobody knows, so the queue stops.
    Everything waiting is cancelled with an explicit completion
    (``cancelled_by=LINE_FAULTED``), every new job is refused without
    touching the dispenser, and ``latched`` / ``fault`` say so until the
    operator calls ``reset_fault`` after inspecting the valve. A failure
    before anything was played (a plain RewardError) does not latch.

    Threading: the worker only calls the dispenser and puts plain-data
    completions on a thread-safe queue; a cancellation is put there by the
    thread that asked for the manual reward. Neither ever touches the event
    bus, the recorder or a trial record — the session thread drains the
    queue and emits the events (core/engine.py), so the one-writer rule the
    bus and recorder rely on holds.
    """

    def __init__(self, dispenser: RewardDispenser, clock: Any = None) -> None:
        self.dispenser = dispenser
        # What every delivery's times are read on: the session clock, once
        # the builder hands it over (configure). Read from the worker thread
        # too; a clock's now() is a plain read.
        self._clock: Any = clock if clock is not None else _MonotonicClock()
        # Request ids: one per delivery asked for, in the order asked,
        # whatever became of it. last_request_id is the newest one given
        # out (a submit's, for the engine's REWARD).
        self._next_id = 0
        self._id_lock = threading.Lock()
        self._timing_warned = False
        self.last_request_id: str | None = None
        # The trace of the last synchronous delivery (deliver,
        # deliver_manual), set before that call returns or raises.
        self.last_record: RewardTrace | None = None
        self._done: queue.Queue[RewardCompletion] = queue.Queue()
        # One lock guards everything the session thread and the worker share:
        # both lines below, _outstanding and _closed. One lock, not one per
        # structure, so a count taken while a job joins a line always agrees
        # with where the job was put, and a manual reward's cancellations and
        # its own place in line are one step: the worker cannot take a job,
        # or finish one, in between.
        self._lock = threading.Lock()
        # Two conditions on that one lock, each with its own kind of waiter:
        # the worker waits on _wakeup for a job to arrive (or for close()),
        # and wait_idle waits on _idle for the last delivery to finish.
        self._wakeup = threading.Condition(self._lock)
        self._idle = threading.Condition(self._lock)
        # The jobs waiting for the valve, in two lines, each first in, first
        # out. _manual holds manual rewards (deliver_manual); _queue holds the
        # mid-trial drops (submit) and the end-of-trial pay (deliver). The
        # worker empties _manual before it takes anything from _queue (_take).
        # A job leaves its line when the worker takes it, so neither line ever
        # holds the delivery that is on the valve — which is why a manual
        # reward, cancelling what is in _queue, can never cut that one short.
        self._manual: deque[_Job] = deque()
        self._queue: deque[_Job] = deque()
        # Deliveries asked for and not yet finished or cancelled: everything
        # in both lines plus the one on the valve. What a new drop reports as
        # queued_behind (all of it goes before a job joining _queue) and what
        # wait_idle waits to reach zero.
        self._outstanding = 0
        self._closed = False
        # The fault latch: the message of the uncertain delivery that set it,
        # or None. While set, nothing reaches the dispenser (see `latched`).
        self._fault: str | None = None
        # A daemon, so a process exiting after a crash is never held open by
        # a pump call that does not return. close() — a teardown step — is
        # what normally stops it, after the queue has been delivered.
        self._thread = threading.Thread(target=self._run, name="alhazen-reward", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------
    # The session thread's side
    # ------------------------------------------------------------------

    def configure(self, clock: Any) -> None:
        """Give the worker the session clock (anything with ``now()``), so
        every delivery's times are on the clock its events are stamped on."""
        self._clock = clock

    def submit_manual(self, pulses: RewardPulses) -> str:
        """The experimenter's manual reward, without waiting for the pump.

        The same place in line and the same override as ``deliver_manual``
        (every waiting drop is cancelled, it goes after the train on the
        valve), but this returns at once with the delivery's request id:
        the frame the key was pressed on is not held for the train. How it
        ended comes back through ``completed()`` with ``manual=True``, as a
        drop's does. Raises RewardLatchedError when the queue is latched,
        as ``deliver_manual`` does, with nothing queued; ``last_record``
        then carries the refused request's id.
        """
        request = RewardRequest(pulses=pulses, reason="manual", requested_t=self._clock.now())
        job = _Job(pulses=pulses, request=request, manual=True)
        if delivers_nothing(pulses):
            # Nothing to deliver, so nothing is cancelled for it and the
            # worker is not asked: reported as it is, never as a delivery.
            self._stamp(job)
            job.delivered_nothing = True
            self._done.put(job.completion())
            return job.request_id
        try:
            self._enqueue(job, manual=True)
        except RewardLatchedError:
            self.last_record = job.trace()
            raise
        return job.request_id

    def submit(self, request: RewardRequest) -> int:
        """Queue a mid-trial drop; return how many deliveries are ahead of it.

        Exact when taken: everything outstanding goes before a new drop — the
        delivery on the valve, a manual reward still waiting, the drops
        queued earlier. A drop asked for while a manual reward waits for the
        valve queues behind it and is not cancelled by it: a manual reward
        cancels only what was waiting when it was asked for.
        """
        return self._enqueue(_Job(pulses=request.pulses, request=request), manual=False)

    def deliver(self, pulses: RewardPulses) -> None:
        """Deliver after everything already queued, and wait for it.

        The end-of-trial pay. It never jumps the queue and a manual reward
        never cancels it: the runner pays between trials, where no frame is
        waiting on it, and only after ``settle_rewards`` has waited for every
        drop — so it finds the queue empty anyway, and follows the trial's
        drops at the valve. It is the trial's outcome, earned and decided;
        only drops, which a manual reward replaces, are ever cancelled.
        """
        self._deliver_and_wait(pulses, manual=False)

    def deliver_manual(self, pulses: RewardPulses) -> None:
        """The experimenter's manual reward: override the queue, deliver this
        once, and wait for it.

        Every mid-trial drop still waiting for the valve is cancelled — taken
        out of the queue and reported through ``completed()`` with
        ``cancelled_by="manual"``, so each gets its own REWARD_CANCELLED and
        none vanishes — and this reward is delivered as soon as the delivery
        already on the valve finishes. Drops asked for after this call queue
        as usual, behind it: the queue builds up again on its own. The
        end-of-trial pay (``deliver``) is never cancelled; one still waiting
        is delivered after this.

        Its caller is the session thread, where no frame is waiting (the
        pause menu, a procedure's Reward button; the ``r`` key during a
        trial uses ``submit_manual``), and it blocks until the pump is done,
        so that the manual REWARD is emitted after the delivery it records.
        The wait is at most the rest of the train already on the valve plus
        this one's own. Several calls go in the order made, each cancelling
        the drops waiting when it was made.

        The train already on the valve is not cut short, for two reasons:

        - The dose. Pulse width is what sets the volume delivered — it is the
          pump's calibration — so a train stopped part-way delivers an amount
          nobody measured, and that drop's REWARD_DELIVERED could not say
          what the subject received.
        - The line. ``NidaqReward`` plays a finite buffered waveform, and an
          analog-output task leaves its last generated sample on the line
          when it stops; that is why ``build_reward_waveform`` always ends at
          0 V. Stopping it mid-pulse — reaching, from this thread, into a
          task the worker owns — would leave the valve open until a second
          write drove the line to 0 V, and a failure of that write would
          flood the subject.

        Interrupting would save at most one train's wait. A failure is
        re-raised here, on the caller's thread. The drops it cancelled stay
        cancelled — each is already reported — and the worker carries on
        with whatever is asked for next, unless the failure was uncertain:
        that latches the queue (``latched``). While it is latched this raises
        RewardLatchedError at once and cancels nothing.
        """
        self._deliver_and_wait(pulses, manual=True)

    def completed(self) -> list[RewardCompletion]:
        """Every mid-trial completion reported since the last call, oldest
        first. Never blocks."""
        done: list[RewardCompletion] = []
        while True:
            try:
                done.append(self._done.get_nowait())
            except queue.Empty:
                return done

    @property
    def latched(self) -> bool:
        """True from an uncertain delivery (RewardUncertainError, from any
        backend) until ``reset_fault``: the line's state is unknown, so no
        job reaches the dispenser. Every job that was waiting was cancelled
        with ``cancelled_by=LINE_FAULTED``; a new mid-trial request completes
        at once the same way, and a new synchronous delivery (the
        end-of-trial pay, a manual reward) raises RewardLatchedError."""
        with self._lock:
            return self._fault is not None

    @property
    def fault(self) -> str | None:
        """The uncertain failure that latched the queue, in words, or None."""
        with self._lock:
            return self._fault

    def reset_fault(self) -> bool:
        """The operator's reset, after inspecting the valve and the line:
        clear the latch so deliveries are accepted again. True when a latch
        was cleared. Nothing cancelled comes back, and nothing is delivered.

        Called from the pause menu's reward row, which is the reset while the
        latch is set (session/pause_control.py); the session records it as a
        REWARD_FAULT_RESET event. Never called by the package on its own."""
        with self._lock:
            fault, self._fault = self._fault, None
        if fault is None:
            return False
        log.warning("reward fault latch RESET by the operator; it was set by: %s", fault)
        return True

    def wait_idle(self) -> None:
        """Block until nothing is queued or on the valve.

        Once this returns, every mid-trial completion is already in the
        completion queue: the worker reports a request *before* it counts it
        finished (``_run``), and a cancellation is reported in the same step
        that stops counting it (``_cancel_queued_drops``).
        """
        with self._idle:
            while self._outstanding:
                if not self._idle.wait(timeout=_WAIT_WARNING_S):
                    log.warning(
                        "still waiting for %d reward delivery(ies) to finish", self._outstanding
                    )

    def close(self) -> None:
        """Deliver what is still queued, stop the worker, close the dispenser.

        Queued drops are delivered rather than discarded: each was earned and
        already recorded as commanded. The dispenser is closed even when
        stopping the worker fails, so the device is released either way.
        """
        with self._lock:
            if self._closed:
                return
            # Nothing can join a line from here on (_enqueue refuses), so the
            # worker delivers what is already waiting and then stops: _take
            # returns None only once both lines are empty.
            self._closed = True
            self._wakeup.notify()
        try:
            while self._thread.is_alive():
                self._thread.join(timeout=_WAIT_WARNING_S)
                if self._thread.is_alive():
                    log.warning("still waiting for the reward worker to finish its queue")
            unreported = self.completed()
            if unreported:
                # The session settles every trial before this runs, so these
                # can only come from a path that skipped it. Their outcomes
                # never reached events.csv; the log is the last place to say.
                for done in unreported:
                    if done.cancelled_by == LINE_FAULTED:
                        how = f"CANCELLED: {LINE_FAULTED}, never delivered"
                    elif done.cancelled_by is not None:
                        how = f"CANCELLED by a {done.cancelled_by} reward, never delivered"
                    elif done.error is None:
                        how = "delivered"
                    else:
                        how = f"FAILED — {done.error}"
                    log.error(
                        "mid-trial reward %r (frame %s) ended after the session stopped "
                        "reporting: %s",
                        done.request.reason,
                        done.request.frame,
                        how,
                    )
        finally:
            self.dispenser.close()

    def _deliver_and_wait(self, pulses: RewardPulses, *, manual: bool) -> None:
        """Put a synchronous delivery in line — a manual reward in the manual
        line, the end-of-trial pay at the end of the queue — and block until
        the worker has delivered it, re-raising its failure on this thread."""
        job = _Job(pulses=pulses, finished=threading.Event())
        try:
            self._enqueue(job, manual=manual)
            assert job.finished is not None
            # No timeout: the worker sets this whatever the dispenser does,
            # and a real dispenser bounds its own hardware wait (NidaqReward).
            job.finished.wait()
        finally:
            # Whatever happened, an interrupt included: the caller's events
            # carry this delivery's id and the times known so far.
            self.last_record = job.trace()
        if job.error is not None:
            raise job.error

    def _stamp(self, job: _Job) -> None:
        """Give a job its id and its requested time. Called once, as it is
        asked for, before anything can refuse it."""
        with self._id_lock:
            self._next_id += 1
            job.request_id = f"rw{self._next_id:06d}"
        asked = job.request.requested_t if job.request is not None else None
        job.requested = asked if asked is not None else self._clock.now()
        # `queued` is stamped where the job joins a line (_enqueue), and
        # stays None for one refused before that.
        self.last_request_id = job.request_id

    def _enqueue(self, job: _Job, *, manual: bool) -> int:
        """Put a job in line and wake the worker; return how many deliveries
        are ahead of it (on the valve or earlier in line).

        A manual reward first cancels every drop waiting in the queue
        (``_cancel_queued_drops``). All of it happens under the one lock, so
        the count is exact and the cancelling and the manual reward's place
        in line are one step: the worker cannot take a job, or finish one, in
        between. A drop it has not taken yet is cancelled; one it has taken
        is on the valve, and finishes.
        """
        cancelled: list[RewardRequest] = []
        self._stamp(job)
        with self._lock:
            if self._closed:
                raise RewardError("reward delivery requested after the reward worker was closed")
            if not self._thread.is_alive():
                # _run catches everything a delivery raises, so this means
                # the thread itself was killed. Queuing onto it would wait
                # forever for a delivery nobody makes.
                raise RewardError("the reward worker thread is no longer running")
            if self._fault is not None:
                # Latched: refused here, on the caller's thread, so the job
                # never reaches the worker or the dispenser. A mid-trial
                # request still gets its completion (its REWARD is, or is
                # about to be, on record); a synchronous caller gets the
                # refusal as its exception.
                if job.request is None or job.manual:
                    raise RewardLatchedError(_latched_message(self._fault))
                self._done.put(job.completion(cancelled_by=LINE_FAULTED))
                log.error(
                    "mid-trial reward %r (frame %s) cancelled, never delivered: %s",
                    job.request.reason,
                    job.request.frame,
                    LINE_FAULTED,
                )
                return 0
            if manual:
                cancelled = self._cancel_queued_drops()
                # Still ahead of it: the delivery on the valve, which always
                # finishes, and any earlier manual reward — everything
                # outstanding except what is left in the queue, which can
                # only be an end-of-trial pay, and which it goes ahead of.
                ahead = self._outstanding - len(self._queue)
                job.queued = self._clock.now()
                self._manual.append(job)
            else:
                # Everything outstanding goes before a job joining the queue.
                ahead = self._outstanding
                job.queued = self._clock.now()
                self._queue.append(job)
            self._outstanding += 1
            # notify(), not notify_all(): the worker is the only thread that
            # ever waits on _wakeup.
            self._wakeup.notify()
        if cancelled:
            # Said in the log as well as in the events (REWARD_CANCELLED,
            # which the engine emits when it drains them): drops the subject
            # earned and will not receive.
            log.warning(
                "manual reward cancels %d queued mid-trial drop(s), which will not be "
                "delivered: %s",
                len(cancelled),
                ", ".join(f"{request.reason!r} (frame {request.frame})" for request in cancelled),
            )
        return ahead

    def _cancel_queued_drops(self) -> list[RewardRequest]:
        """Take every mid-trial drop out of the queue, report each as
        cancelled, and return their requests. The caller holds the lock.

        Only drops. A synchronous job in the queue — the end-of-trial pay,
        whose caller is blocked on it — is never cancelled and keeps its
        place. The delivery on the valve is in neither line, so it is never
        touched. Each cancellation is reported in the same step that stops
        counting it as outstanding, so ``wait_idle`` returning still means
        every completion is already in the completion queue.
        """
        kept: deque[_Job] = deque()
        cancelled: list[RewardRequest] = []
        for waiting in self._queue:
            if waiting.request is None:
                kept.append(waiting)
                continue
            cancelled.append(waiting.request)
            # "manual" is the only thing that cancels a drop today, and the
            # value the REWARD_CANCELLED payload carries (core/events.py).
            # Put while holding our lock, which cannot deadlock: the
            # completion queue's own lock is only ever held inside its put and
            # get, and nothing waits for our lock while holding it.
            self._done.put(waiting.completion(cancelled_by="manual"))
        self._queue = kept
        # Never reaches zero here — the manual reward that cancelled them is
        # counted next, in the same step — so nobody in wait_idle needs waking.
        self._outstanding -= len(cancelled)
        return cancelled

    # ------------------------------------------------------------------
    # The worker thread
    # ------------------------------------------------------------------

    def _take(self) -> _Job | None:
        """The next job for the valve, or None once close() has been called
        and both lines are empty. Blocks while there is nothing to deliver.

        The manual line first, then the queue: this is the one place the
        order at the valve is decided.
        """
        with self._wakeup:
            while True:
                if self._manual:
                    return self._manual.popleft()
                if self._queue:
                    return self._queue.popleft()
                if self._closed:
                    return None
                # Releases the lock while it waits, so the session thread
                # can add to a line; re-checked on every wake-up.
                self._wakeup.wait()

    def _run(self) -> None:
        while True:
            job = self._take()
            if job is None:
                return
            error: BaseException | None = None
            if delivers_nothing(job.pulses):
                # Never sent to the device: a zero-width train opens nothing,
                # and a backend's silent no-op must not read as a delivery.
                job.delivered_nothing = True
                log.info(
                    "reward %s skipped: %s delivers nothing (zero width or count)",
                    job.request_id,
                    job.pulses,
                )
            else:
                error = self._deliver_timed(job)
            uncertain = isinstance(error, RewardUncertainError)
            if job.request is not None:
                # Reported BEFORE it counts as finished, so wait_idle
                # returning guarantees the completion is already queued.
                message = None if error is None else f"{type(error).__name__}: {error}"
                self._done.put(job.completion(error=message, uncertain=uncertain))
                if uncertain:
                    # After this job's own completion, so the record reads in
                    # order (the failure, then what it cancelled), and before
                    # it counts as finished, so wait_idle never returns
                    # between the fault and the latch.
                    self._latch(f"{type(error).__name__}: {error}")
                self._finish_one()
            else:
                # Counted finished BEFORE the waiting caller is released, so
                # a request it submits next does not see this delivery as
                # still ahead of it.
                job.error = error
                if uncertain:
                    self._latch(f"{type(error).__name__}: {error}")
                self._finish_one()
                assert job.finished is not None
                job.finished.set()

    def _deliver_timed(self, job: _Job) -> BaseException | None:
        """Call the dispenser for one job and keep what is known of when:
        the reads either side of the call (`dispatched`, `returned`), and,
        only from a backend that reports them, its own reads around the
        output command that starts the train. Returns the
        failure, if any; nothing is raised."""
        error: BaseException | None = None
        mono_at_dispatch = time.monotonic()
        dispatched = job.dispatched = self._clock.now()
        try:
            self.dispenser.deliver(job.pulses)
        except BaseException as e:  # reported, never allowed to kill the worker
            # BaseException, not Exception: a worker that died here would
            # leave _outstanding above zero for ever, and the next
            # wait_idle — between trials — would never return.
            log.exception("reward delivery of %s failed", job.pulses)
            error = e
        # What the dispenser says of its own timing is optional and is only
        # read here: whatever it is, it changes neither the delivery's
        # result (`error`) nor what is done about it, and nothing is sent
        # to the line again.
        start: dict[str, Any] | None = None
        end: dict[str, Any] | None = None
        try:
            job.returned = self._clock.now()
            start, end, note = _output_times(
                getattr(self.dispenser, "last_timing", None),
                dispatched - mono_at_dispatch,
                ended=error is None,
            )
        except BaseException as e:  # a raising property, a mapping that raises
            start, end = None, None
            note = _bounded(f"reading the delivery's timing raised {type(e).__name__}: {e}")
        job.hardware_start, job.hardware_end, job.hardware_timing_note = start, end, note
        try:
            job.output = _output_detail(
                getattr(self.dispenser, "last_output", None), dispatched - mono_at_dispatch
            )
        except BaseException:  # optional telemetry: never the delivery's result
            job.output = None
        if note is not None:
            if not self._timing_warned:
                self._timing_warned = True
                log.warning(
                    "reward %s: hardware timing unknown (%s). The delivery's own result "
                    "stands; further notes of this kind are logged at DEBUG.",
                    job.request_id,
                    note,
                )
            else:
                log.debug("reward %s: hardware timing unknown (%s)", job.request_id, note)
        # With no telemetry: unknown. A dispenser that reports no reads of
        # its own (the simulated one, a stand-in, an unknown backend) leaves
        # hardware_start and hardware_end None: that deliver() returned is
        # on record as `dispatched` and `returned`, and is not evidence of
        # when an output started or that one physically completed.
        return error

    def _latch(self, fault: str) -> None:
        """Set the fault latch and cancel everything waiting, in one step
        under the lock: no job is taken, and none joins a line, in between.

        Every waiting mid-trial drop is reported cancelled with
        ``cancelled_by=LINE_FAULTED``; every waiting synchronous delivery (an
        end-of-trial pay, a manual reward) is released with
        RewardLatchedError. None of them reaches the dispenser. The worker
        stays alive: it has nothing to take until ``reset_fault``.
        """
        with self._idle:
            self._fault = fault
            waiting = [*self._manual, *self._queue]
            self._manual.clear()
            self._queue.clear()
            for job in waiting:
                if job.request is not None:
                    self._done.put(job.completion(cancelled_by=LINE_FAULTED))
                else:
                    job.error = RewardLatchedError(_latched_message(fault))
            # The job that faulted is still counted (its _finish_one follows),
            # so this never reaches zero here.
            self._outstanding -= len(waiting)
        for job in waiting:
            if job.finished is not None:
                job.finished.set()
        log.error(
            "REWARD LINE FAULTED — the reward queue is latched: %d waiting delivery(ies) "
            "cancelled, and every further reward is refused until the operator resets the "
            "fault after inspecting the valve and the line. Cause: %s",
            len(waiting),
            fault,
        )

    def _finish_one(self) -> None:
        with self._idle:
            self._outstanding -= 1
            self._idle.notify_all()


_NOTE_MAX = 200


def _bounded(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _NOTE_MAX else text[: _NOTE_MAX - 1] + "…"


def _output_times(
    reported: Any, shift: float, *, ended: bool
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """A dispenser's ``last_timing`` as (hardware_start, hardware_end, note).

    The reads are time.monotonic() values; ``shift`` places them on the
    session clock. A bound is kept only if it is finite numbers in order
    (and a train length that is not negative). Anything else is unknown,
    with a short note saying why; a start that holds is kept when only the
    end does not. ``ended`` is False for a delivery that failed: its end is
    not claimed whatever was reported.
    """
    if reported is None:
        return None, None, None
    if not isinstance(reported, Mapping):
        return None, None, _bounded(f"last_timing is a {type(reported).__name__}, not a mapping")
    if "start_not_before" not in reported and "start_not_after" not in reported:
        # Not this telemetry at all (a backend's own bookkeeping).
        return None, None, None

    def number(key: str) -> float | None:
        value = reported.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if math.isfinite(value) else None

    lo, hi = number("start_not_before"), number("start_not_after")
    if lo is None or hi is None:
        return None, None, "last_timing start bounds are missing or not finite numbers"
    if lo > hi:
        return None, None, "last_timing start bounds are out of order"
    start = {"not_before": lo + shift, "not_after": hi + shift, "source": TIMING_OUTPUT_COMMAND}
    if not ended or ("end_seen_by" not in reported and "train_s" not in reported):
        return start, None, None
    train, seen = number("train_s"), number("end_seen_by")
    if train is None or seen is None or train < 0:
        return start, None, "last_timing end is missing, not a finite number, or a negative length"
    if seen < hi or seen < lo + train:
        return start, None, "last_timing end is before the start or before the train could end"
    end = {
        "not_before": lo + train + shift,
        "not_after": seen + shift,
        "source": TIMING_OUTPUT_COMMAND,
    }
    return start, end, None


def _output_detail(reported: Any, shift: float) -> dict[str, Any] | None:
    """A backend's ``last_output`` for the trace: a copy, with a
    software-timed train's edge reads (time.monotonic()) placed on the
    session clock by ``shift``. None unless it is a mapping that says what
    timed the train."""
    if not isinstance(reported, Mapping) or reported.get("timing") not in ("hardware", "software"):
        return None
    detail = {key: value for key, value in reported.items() if key != "pulses"}
    for key in ("pulse_ms", "gap_ms"):
        if isinstance(detail.get(key), list):
            detail[key] = list(detail[key])
    edges = reported.get("pulses")
    if isinstance(edges, list):
        detail["pulses"] = [
            {
                name: {bound: float(at) + shift for bound, at in edge[name].items()}
                for name in ("rise", "fall")
                if name in edge
            }
            for edge in edges
        ]
    return detail


def _latched_message(fault: str) -> str:
    return (
        f"cancelled: {LINE_FAULTED}. No reward is delivered until the operator resets the "
        f"reward fault after inspecting the valve and the line. The fault: {fault}"
    )


def make_reward(cfg: RewardHwConfig) -> RewardDispenser:
    """Construct the dispenser a rig config names. Shared by session build and
    ``check-rig`` so a clean check exercises the real constructor."""
    if cfg.backend == "nidaq":
        # Digital only when the rig says so: every NI-DAQ rig from before
        # the digital line existed has no `output` and gets the analog train.
        return NidaqDigitalReward(cfg) if cfg.output == "digital" else NidaqReward(cfg)
    if cfg.backend == "datapixx":
        return DatapixxReward(cfg)
    return SimulatedReward()
