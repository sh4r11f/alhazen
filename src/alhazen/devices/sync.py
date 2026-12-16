"""TTL sync outputs: digital pulses that make an external recording alignable.

A pulse on a digital line, recorded by whatever records the neural/physio
data, is the only thing that ties a task event to a sample index in that
recording. A pulse that never fires cannot be reconstructed afterwards — so
nothing here fails quietly.

The division of labour: this module knows about *lines*, and
:func:`make_sync_subscriber` is the single place that knows which event maps
to which line. The rig config's ``event_lines`` is the source of truth for
what reaches hardware at all; an event with no entry pulses nothing.

Two ways a line is written (docs/nidaq-event-lines.md):

- **inline**, the default and unchanged: ``pulse()`` writes HIGH, sleeps the
  pulse width and writes LOW on the caller's thread (NidaqSync,
  DatapixxSync). The caller is the frame loop.
- **worker** (``sync.output: worker``, opt-in): :class:`LineSync` owns every
  line of the rig as one word and writes it from one ordered output thread.
  The caller only enqueues. What is submitted together is one write, so
  lines that mark one flip change together; a line can be a pulse or a level
  that one event sets and another clears. Every write is stamped on the
  session clock and reported as an :class:`LineOutput`, which
  :class:`LineSyncSubscriber` puts on the record as SYNC_OUTPUT. The timing
  is still software: the worker is a thread of this process, and the stamp
  is the host clock read when the driver's write returned, not the edge.

A failed write is never swallowed in either. The worker keeps the error and
the session thread raises it at its next event, its next flip and at
teardown (invariant 6).
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from alhazen.config.models import SYNC_OUTPUT_EVENT, SyncHwConfig, datapixx_sync_bit
from alhazen.core.clock import Clock, MonotonicClock
from alhazen.core.events import Event
from alhazen.devices.vpixx import (
    HOST_DEVICE,
    PYPIXXLIB_HELP,
    DpxFault,
    backlight_pulse,
    dout_bits,
    dpx_fault,
    dpx_link,
    load_libdpx,
    missing_calls,
    pixel_mode_b,
    pypixxlib_missing_message,
)
from alhazen.errors import SyncError

log = logging.getLogger(__name__)


@runtime_checkable
class SyncOutput(Protocol):
    def pulse(self, line: str) -> None: ...

    def close(self) -> None: ...


class SimulatedSync:
    """Records pulses instead of driving lines.

    ``pulses`` is the ordered list of lines pulsed. Their times are not
    recorded here on purpose: the event that triggered each pulse is already
    in ``events.csv``, stamped on the same session clock, so a second copy
    could only ever disagree with it.
    """

    # A fake implementation: a session on it measures nothing (devices/stand_ins.py).
    is_stand_in = True

    def __init__(self, event_lines: dict[str, str]) -> None:
        self._lines = set(event_lines.values())
        self.pulses: list[str] = []
        # Every word a visual trigger scheduled, in order, clears (0) included.
        self.words: list[int] = []

    def schedule_word(self, word: int) -> None:
        self.words.append(word)

    def pulse(self, line: str) -> None:
        if line not in self._lines:
            raise SyncError(
                f"no sync line {line!r} was configured; configured lines: {sorted(self._lines)}"
            )
        self.pulses.append(line)

    def close(self) -> None:
        return  # nothing was opened


class NullSync:
    """Sync turned off: every pulse is accepted and does nothing.

    Not a SimulatedSync with an empty map. That was the old implementation,
    and its ``pulse()`` *raises* on an unconfigured line — so a perfectly
    valid rig config (keep ``event_lines``, set ``backend: none`` because
    today's session has no recording attached) built successfully and then
    died on the first mapped event of trial 1.

    Nothing is recorded either, so there is no ``pulses`` list a test or a
    reader could mistake for evidence that a line fired.
    """

    # No device at all, and so not a stand-in for one (devices/stand_ins.py).
    is_stand_in = False

    def pulse(self, line: str) -> None:
        log.debug("sync disabled; not pulsing %s", line)

    def close(self) -> None:
        return  # nothing was opened


class NidaqSync:
    """One digital-output task per configured line, pulsed on demand."""

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(self, cfg: SyncHwConfig) -> None:
        try:
            # Lazy for the same reason as the reward backend: nidaqmx is
            # rig-only, and `import alhazen` must work without it.
            import nidaqmx
            from nidaqmx.constants import LineGrouping
        except ImportError as e:
            # Loud, never a silent no-op: a neurally-recorded session with no
            # alignment pulses is discovered only when someone tries to align
            # it, by which point the data cannot be rescued.
            raise SyncError(
                "nidaqmx is not installed — install alhazen's [nidaq] extra on the rig, or "
                "use sync backend 'simulated' / 'none'"
            ) from e

        self._pulse_s = cfg.pulse_ms / 1000.0
        self._tasks: dict[str, Any] = {}
        line = ""
        try:
            for line in sorted(set(cfg.event_lines.values())):
                task = nidaqmx.Task()
                # Registered BEFORE it is configured: add_do_chan/write below
                # can raise (a typo'd line name, a line the device does not
                # have), and a task created but never recorded here could
                # never be released by close() — a leaked NI handle holds the
                # line until process exit and blocks the next session.
                self._tasks[line] = task
                task.do_channels.add_do_chan(line, line_grouping=LineGrouping.CHAN_PER_LINE)
                # Drive low at setup: a line left high at task creation looks
                # like a spurious pulse to the recording system before the
                # session has even started.
                task.write(False)
        except nidaqmx.DaqError as e:
            self.close()  # release everything opened so far, including this one
            raise SyncError(f"sync line setup failed for line {line!r}: {e}") from e

    def pulse(self, line: str) -> None:
        task = self._tasks.get(line)
        if task is None:
            raise SyncError(
                f"no sync line {line!r} was configured; configured lines: {sorted(self._tasks)}"
            )
        import nidaqmx

        try:
            task.write(True)
            time.sleep(self._pulse_s)
            task.write(False)
        except nidaqmx.DaqError as e:
            raise SyncError(f"sync pulse on line {line!r} failed: {e}") from e

    def close(self) -> None:
        """Release every task, independently and idempotently.

        Called from two places where an escaping exception would do harm:
        this class's own constructor while a SyncError is already in flight,
        and session teardown, which may be unwinding something more important.
        So a failure on one line is logged and the rest are still released.
        """
        import nidaqmx

        for line, task in self._tasks.items():
            try:
                # Zero before releasing, same rule as the reward waveform's
                # trailing zero: a task closed with its line high can latch a
                # stray pulse into the recording after the session ended.
                task.write(False)
            except nidaqmx.DaqError as e:
                log.error("sync: could not zero line %s before closing: %s", line, e)
            try:
                task.close()
            except nidaqmx.DaqError as e:
                log.error("sync: could not close the DAQ task for line %s: %s", line, e)
        self._tasks.clear()


# Every libdpx call DatapixxSync makes, checked before the device is touched.
# DPxIsDoutPixelModeB is optional (devices/vpixx.py pixel_mode_b).
SYNC_CALLS = (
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
    "DPxSetDoutValue",
)


# What a visual trigger needs beyond SYNC_CALLS.
WORD_CALLS = ("DPxSetDoutValue", "DPxWriteRegCacheAfterVideoSync")


class DatapixxSync:
    """Sync lines on a DATAPixx3's digital outputs, pulsed on demand.

    Active high, like NidaqSync: each line rests LOW and a pulse holds it
    HIGH for ``pulse_ms``, timed the same way (a register write, a sleep,
    a register write), so a pulse's width carries the host's scheduling
    jitter exactly as NidaqSync's does. Every write masks this backend's own
    bits only, under the DATAPixx3 link's lock with the DATAPixx3 selected
    first (devices/vpixx.py).

    Shared hardware and its limits, said rather than hidden:

    - Any other output mode on a sync bit is refused at setup, before any
      digital-output write: a Pixel Mode (the line would carry the
      stimulus), a Pixel Mode B this pypixxlib cannot read on firmware that
      has it (for lines on DOUT 16-23), DOUT button schedules on DOUT 0-15,
      the backlight pulse on DOUT 15. alhazen never turns any of them off.
      Reading them takes one register-cache round trip (DPxUpdateRegCache
      writes libdpx's cache back, then reads), with no DOUT value written.
    - Not with a DATAPixx3 reward gate on a digital output: its DOUT
      schedule writes DOUT 0-15 as a whole while it plays and VPixx does not
      document whether DOUT 16-23 stay independent of it, so the rig config
      refuses the pair and the link refuses it again at run time. A gate on
      an analog output (channel dac<N>) uses the DAC schedule and no
      digital output, and shares the device with these lines.
    - The link's lock is shared with a TRACKPixx3's gaze reader: a pulse can
      start up to one gaze read late (2 ms typical, 20-40 ms worst measured
      on the rig) — measure it on the bench before aligning neural data to
      these lines rather than NI-DAQ ones.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(self, cfg: SyncHwConfig) -> None:
        bits = {line: datapixx_sync_bit(line) for line in sorted(set(cfg.event_lines.values()))}
        if any(bit is None for bit in bits.values()):
            raise SyncError(f"not DATAPixx3 sync lines: {sorted(bits)}")  # config validates this
        try:
            libdpx = load_libdpx()
        except ImportError as e:
            # Loud, never a silent no-op (NidaqSync says why).
            raise SyncError(
                pypixxlib_missing_message() + " Or use sync backend 'simulated' or 'none'."
            ) from e
        missing = missing_calls(libdpx, SYNC_CALLS)
        if missing:
            raise SyncError(
                f"sync lines on the {HOST_DEVICE}: this pypixxlib lacks {', '.join(missing)}. "
                f"Nothing was opened; {PYPIXXLIB_HELP}"
            )
        self._lib = libdpx
        self._link = dpx_link(libdpx)
        self._pulse_s = cfg.pulse_ms / 1000.0
        self._bits: dict[str, int] = {
            line: int(bit) for line, bit in bits.items() if bit is not None
        }
        self._mask = 0
        for bit in self._bits.values():
            self._mask |= 1 << bit
        # The visual trigger's bits: reserved with the pulsed lines, written
        # only by schedule_word. The config keeps the two sets apart.
        self._word_mask = cfg.visual_trigger.mask() if cfg.visual_trigger is not None else 0
        if self._word_mask:
            missing = missing_calls(libdpx, WORD_CALLS)
            if missing:
                raise SyncError(
                    f"sync.visual_trigger on the {HOST_DEVICE}: this pypixxlib lacks "
                    f"{', '.join(missing)}. Nothing was opened; {PYPIXXLIB_HELP}"
                )
        self._pulse_mask = self._mask
        self._mask |= self._word_mask
        self._closed = False
        self.preflight: dict[str, Any] = {}
        self._link.acquire("opening the DATAPixx3 sync lines", SyncError)
        try:
            try:
                self._link.connect(self)
            except RuntimeError as e:
                raise SyncError(f"sync lines on the {HOST_DEVICE}: {e}") from e
            try:
                self._preflight()
                self._link.reserve(self, self._mask)
                # Drive low at setup (NidaqSync's rule: a line left high looks
                # like a spurious pulse to the recording system).
                self._write(0)
            except ValueError as e:
                self._release()
                raise SyncError(f"sync lines on the {HOST_DEVICE}: {e}") from e
            except BaseException:
                self._release()
                raise
        finally:
            self._link.lock.release()

    def pulse(self, line: str) -> None:
        bit = self._bits.get(line)
        if bit is None:
            raise SyncError(
                f"no sync line {line!r} was configured; configured lines: {sorted(self._bits)}"
            )
        if self._closed:
            raise SyncError(f"sync pulse on {line!r} after the sync lines were closed")
        self._locked_write(1 << bit, f"starting a sync pulse on {line}", self._pulse_mask)
        time.sleep(self._pulse_s)
        self._locked_write(0, f"ending the sync pulse on {line}", self._pulse_mask)

    def schedule_word(self, word: int) -> None:
        """Have the visual trigger's lines show ``word`` from the next
        vertical sync on (devices/visual_trigger.py). Returns once the write
        is handed to the device, not when it is applied.

        Assumed from VPixx's documentation and to be confirmed on the rig:
        DPxWriteRegCacheAfterVideoSync sends the changed registers once, so
        a later DPxUpdateRegCache (a gaze read, a pulse) does not apply the
        word early. The link's lock is held across both calls.
        """
        if not self._word_mask:
            raise SyncError("no sync.visual_trigger was configured on this rig")
        if self._closed:
            raise SyncError("a visual trigger word after the sync lines were closed")
        self._link.acquire("scheduling a visual trigger word", SyncError)
        try:
            self._select()
            self._lib.DPxSetDoutValue(word & self._word_mask, self._word_mask)
            self._lib.DPxWriteRegCacheAfterVideoSync()
            fault = dpx_fault(self._lib)
            if fault is not None:
                raise SyncError(
                    f"visual trigger write to DOUT {dout_bits(self._word_mask)} failed: {fault}"
                )
        finally:
            self._link.lock.release()

    def close(self) -> None:
        """Zero every line, then release the DATAPixx3 (closing it only as
        the link's last holder). Never raises: teardown may be unwinding
        something more important (NidaqSync.close)."""
        if self._closed:
            return
        if not self._link.lock.acquire(timeout=_LINK_TIMEOUT_S):
            # Still open and still a holder: close() may be called again.
            # Its holder entry is never removed without the lock.
            log.error(
                "sync: the %s did not answer; its sync lines were not zeroed and it is still "
                "open (close() may be called again)",
                HOST_DEVICE,
            )
            return
        try:
            self._closed = True
            try:
                self._write(0)  # selects the DATAPixx3 first
            except Exception as e:  # pypixxlib's exception type cannot be named off the rig
                log.error(
                    "sync: could not zero DOUT %s before closing: %s", dout_bits(self._mask), e
                )
            try:
                self._release()
            except Exception as e:  # pypixxlib's exception type cannot be named off the rig
                log.error("sync: could not close the %s: %s", HOST_DEVICE, e)
        finally:
            self._link.lock.release()

    # ------------------------------------------------------------------

    def _locked_write(self, value: int, doing: str, mask: int | None = None) -> None:
        self._link.acquire(doing, SyncError)
        try:
            self._write(value, mask)
        finally:
            self._link.lock.release()

    def _select(self) -> None:
        try:
            self._link.select()
        except RuntimeError as e:
            raise SyncError(f"sync lines on the {HOST_DEVICE}: {e}") from e

    def _write(self, value: int, mask: int | None = None) -> None:
        """Select the DATAPixx3 and write this backend's bits — only them —
        as ``value``; raise SyncError on a device fault. The caller holds the
        lock."""
        mask = self._mask if mask is None else mask
        self._select()
        self._lib.DPxSetDoutValue(value & mask, mask)
        self._lib.DPxUpdateRegCache()
        fault = dpx_fault(self._lib)
        if fault is not None:
            raise SyncError(f"sync write to DOUT {dout_bits(mask)} failed: {fault}")

    def _preflight(self) -> None:
        lib = self._lib
        self._select()
        try:
            lib.DPxUpdateRegCache()
            pixel = bool(lib.DPxIsDoutPixelMode())
            pixel_gb = bool(lib.DPxIsDoutPixelModeGB())
            pixel_b, pixel_b_basis = pixel_mode_b(lib)
            buttons = bool(lib.DPxIsDoutButtonSchedules())
            # None: not applicable, no VIEWPixx in the system (backlight_pulse).
            backlight, backlight_basis = backlight_pulse(lib)
        except (AttributeError, TypeError) as e:
            raise SyncError(
                f"sync lines on the {HOST_DEVICE}: this pypixxlib lacks or rejects a call "
                f"alhazen needs ({type(e).__name__}: {e}); {PYPIXXLIB_HELP}"
            ) from e
        except DpxFault as e:
            raise SyncError(f"sync lines on the {HOST_DEVICE}: it reported {e}") from e
        fault = dpx_fault(lib)
        if fault is not None:
            raise SyncError(f"sync lines on the {HOST_DEVICE}: it reported {fault}")
        # The output modes as read at setup, kept as the gate keeps its own.
        self.preflight = {
            "pixel_mode": pixel,
            "pixel_mode_gb": pixel_gb,
            "pixel_mode_b": pixel_b,
            "pixel_mode_b_basis": pixel_b_basis,
            "button_schedules": buttons,
            "backlight_pulse": backlight,
            "backlight_pulse_basis": backlight_basis,
        }
        upper = self._mask & 0xFF0000
        if pixel_b is None and upper:
            raise SyncError(
                f"sync lines on DOUT {dout_bits(upper)} refused: whether Pixel Mode B drives "
                f"them from the screen cannot be read ({pixel_b_basis}). Not assumed off; "
                f"{PYPIXXLIB_HELP}, or move the sync lines to DOUT 0-15"
            )
        driven = 0
        if pixel:
            driven |= 0xFFFFFF
        if pixel_gb:
            driven |= 0xFFFF00
        if pixel_b:
            driven |= 0xFF0000
        if driven & self._mask:
            raise SyncError(
                f"sync lines on DOUT {dout_bits(driven & self._mask)} refused: a Pixel Mode "
                f"drives them from the screen's top-left pixel. alhazen does not turn it off; "
                f"move the sync lines or disable that Pixel Mode in your own setup"
            )
        if buttons and self._mask & 0xFFFF:
            raise SyncError(
                f"sync lines on DOUT {dout_bits(self._mask & 0xFFFF)} refused: DOUT button "
                f"schedules are on, and a button press plays a stored waveform onto DOUT 0-15"
            )
        if backlight and self._mask & (1 << 15):
            raise SyncError(
                "sync line on DOUT 15 refused: the backlight pulse is on and DOUT 15 gates the "
                "display backlight"
            )

    def _release(self) -> None:
        if self._link.release(self):
            self._lib.DPxClose()


# How long DatapixxSync waits for the DATAPixx3 link at close (devices/vpixx.py).
_LINK_TIMEOUT_S = 2.0


def make_sync_subscriber(sync: SyncOutput, event_lines: dict[str, str]) -> Callable[[Event], None]:
    """Bus subscriber that pulses the line an event is mapped to.

    Unmapped events are a silent no-op: the config decides which events reach
    hardware, so "no line for STIM_ON" is a rig statement, not a mistake.
    Pulse failures are *not* caught (invariant 6) — a dead sync line means
    every later alignment mark is suspect, which must stop the session.
    """
    lines = dict(event_lines)

    def on_event(event: Event) -> None:
        line = lines.get(event.name)
        if line is not None:
            sync.pulse(line)

    return on_event


# ----------------------------------------------------------------------
# Worker output: every line as one word, written off the caller's thread
# ----------------------------------------------------------------------

# How the worker's writes are timed, as every SYNC_OUTPUT row says. The only
# kind there is: a hardware-timed (sample-clocked) digital output is not
# implemented, so no device is ever asked whether it has one.
WORKER_TIMING = "software_worker"

LineKind = Literal["pulse", "level_on", "level_off"]
PULSE: LineKind = "pulse"
LEVEL_ON: LineKind = "level_on"
LEVEL_OFF: LineKind = "level_off"

# ``note`` on a LineOutput that changed no line.
NOTE_ALREADY_HIGH = "no edge: the line was already HIGH"
NOTE_ALREADY_LOW = "no edge: the line was already LOW"
NOTE_SET_AND_CLEARED = "no edge: set and cleared in the same word"
NOTE_FAILED = "not written: the sync output had failed"
NOTE_CLOSED = "not written: the sync output was closed first"

# While a pulse is HIGH the worker looks for new work this often. Short, so
# an output on another line is not held up by a pulse; only while one is up.
_POLL_S = 0.0005
# How long close() waits for the worker before releasing the lines under it.
_JOIN_S = 5.0


@dataclass(frozen=True)
class LineCommand:
    """One thing to do to one line. ``pulse_s`` is a pulse's width.

    ``word`` marks a line of a code word (``sync.code_word``) and is the
    word's value: such pulses are their own output, apart from an event
    pulse of the same width, and their batch waits for every line of the
    word to be free. ``word_note`` rides to the record with it.
    """

    kind: LineKind
    line: str
    pulse_s: float = 0.0
    event: str | None = None
    word: int | None = None
    word_note: str = ""


@dataclass
class LineOutput:
    """One output as it was asked for and as it was written.

    A pulse on several lines of one word is one output. ``t_rise`` and
    ``t_fall`` are the session clock read when the write that made the edge
    returned; ``rise_write_s`` and ``fall_write_s`` are how long that write
    took, so the edge lies in the interval ending at the stamp. None: that
    edge was not written (``note`` says why, when there was nothing to
    write). Filled in by the worker; read it once ``done`` is set.
    """

    i: int
    kind: LineKind
    lines: tuple[str, ...]
    events: tuple[str, ...] = ()
    event_t: float | None = None
    trial_index: int = -1
    pulse_s: float | None = None
    t_rise: float | None = None
    t_fall: float | None = None
    rise_write_s: float | None = None
    fall_write_s: float | None = None
    note: str = ""
    done: bool = False
    # A code word (sync.code_word): its value, and how long its lines stay
    # LOW after it. None for every other output.
    word: int | None = None
    word_note: str = ""
    holdoff_s: float | None = None

    def payload(self) -> dict[str, Any]:
        """The SYNC_OUTPUT row for this output."""
        first = self.t_fall if self.kind == LEVEL_OFF else self.t_rise
        row: dict[str, Any] = {
            "kind": self.kind,
            "lines": list(self.lines),
            "events": list(self.events),
            "event_t": self.event_t,
            "t_rise": self.t_rise,
            "t_fall": self.t_fall,
            "rise_write_ms": _ms(self.rise_write_s),
            "fall_write_ms": _ms(self.fall_write_s),
            # From the event's own time (a flip's, for a visual event) to the
            # first edge of its mark: what alignment must not ignore.
            "delay_ms": _ms(first - self.event_t)
            if first is not None and self.event_t is not None
            else None,
            "timing": WORKER_TIMING,
        }
        if self.pulse_s is not None:
            row["pulse_ms"] = self.pulse_s * 1000.0
        if self.word is not None:
            row["word"] = self.word
            row["holdoff_ms"] = _ms(self.holdoff_s)
            if self.word_note:
                row["word_note"] = self.word_note
        if self.note:
            row["note"] = self.note
        return row


def _ms(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds * 1000.0, 4)


def _low_s(output: LineOutput) -> float:
    """How long a pulse's lines stay LOW after it fell: its own width, or a
    code word's hold-off."""
    if output.holdoff_s is not None:
        return output.holdoff_s
    return output.pulse_s or 0.0


class LineWriter(Protocol):
    """Every line of the rig, written as one word. ``write`` takes one
    state per line, in the order the lines were opened."""

    is_stand_in: bool

    def write(self, states: Sequence[bool]) -> None: ...

    def close(self) -> None: ...


class SimulatedLines:
    """Records every word instead of driving lines (``writes``, in order,
    the all-LOW word at setup included)."""

    is_stand_in = True

    def __init__(self, lines: Sequence[str]) -> None:
        self.lines = tuple(lines)
        self.writes: list[tuple[bool, ...]] = [(False,) * len(self.lines)]

    def write(self, states: Sequence[bool]) -> None:
        self.writes.append(tuple(states))

    def close(self) -> None:
        return  # nothing was opened


class NidaqLines:
    """The rig's lines as ONE digital-output task, one channel per line in
    ``lines`` order, so a word is one driver write.

    Written against the nidaqmx API and tested on a fake of it only: that
    one on-demand write changes all the lines together (and how far apart
    lines on different ports of the device change) is for the rig to show
    (docs/nidaq-event-lines.md, rig test).
    """

    is_stand_in = False

    def __init__(self, lines: Sequence[str]) -> None:
        try:
            import nidaqmx
            from nidaqmx.constants import LineGrouping
        except ImportError as e:
            # Loud, never a silent no-op (NidaqSync says why).
            raise SyncError(
                "nidaqmx is not installed — install alhazen's [nidaq] extra on the rig, or "
                "use sync backend 'simulated' / 'none'"
            ) from e
        self.lines = tuple(lines)
        self._task: Any = None
        line = ""
        try:
            # Held before it is configured, so close() can release it
            # whatever fails below (NidaqSync says why).
            self._task = nidaqmx.Task()
            for line in self.lines:
                self._task.do_channels.add_do_chan(line, line_grouping=LineGrouping.CHAN_PER_LINE)
            # Started once: an on-demand write to a task that is not running
            # starts and stops it around every write.
            self._task.start()
            # Low at setup (NidaqSync's rule: a line left high looks like a
            # spurious mark to the recording system).
            self._task.write([False] * len(self.lines))
        except nidaqmx.DaqError as e:
            self.close()
            raise SyncError(f"sync line setup failed ({line or 'task'}): {e}") from e

    def write(self, states: Sequence[bool]) -> None:
        import nidaqmx

        try:
            self._task.write([bool(state) for state in states])
        except nidaqmx.DaqError as e:
            raise SyncError(f"sync write to {', '.join(self.lines)} failed: {e}") from e

    def close(self) -> None:
        """Zero the lines, then release the task. Never raises (NidaqSync.close)."""
        import nidaqmx

        task, self._task = self._task, None
        if task is None:
            return
        try:
            task.write([False] * len(self.lines))
        except nidaqmx.DaqError as e:
            log.error("sync: could not zero the lines before closing: %s", e)
        try:
            task.close()
        except nidaqmx.DaqError as e:
            log.error("sync: could not close the DAQ task of the sync lines: %s", e)


@dataclass
class _Batch:
    """What was submitted together: one word."""

    commands: tuple[LineCommand, ...]
    outputs: list[LineOutput]
    # For each command, the output it belongs to.
    owner: list[LineOutput] = field(default_factory=list)


@dataclass
class _Fall:
    due: float  # time.perf_counter()
    indices: tuple[int, ...]
    output: LineOutput


_STOP = object()


class LineSync:
    """The rig's sync lines behind an ordered output worker.

    ``submit`` takes the commands of one instant and returns at once; the
    worker writes them as one word, in the order batches were submitted. A
    pulse falls ``pulse_s`` after the write that raised it returned, and its
    line then stays LOW for at least one more pulse width before it rises
    again, so two pulses asked for too close together on one line are two
    pulses in the recording, the second late: a batch waits for a line it
    needs, and the batches behind it wait with it. Lines that are free are
    not held up by a pulse on another line.

    A write that raises ends the output: nothing more is written, what was
    queued is marked not written, and ``raise_if_failed`` raises it as a
    SyncError on whichever thread asks.
    """

    def __init__(self, cfg: SyncHwConfig, writer: LineWriter, clock: Clock | None = None) -> None:
        self._writer = writer
        self.is_stand_in = writer.is_stand_in
        self.lines = tuple(cfg.lines)
        self.timing = WORKER_TIMING
        self._index = {line: i for i, line in enumerate(self.lines)}
        self._pulse_s = cfg.pulse_ms / 1000.0
        # The code word's lines (sync.code_word), strobe included: a batch
        # that writes a word waits for all of them, and they stay LOW for
        # the hold-off after one.
        word = cfg.code_word
        self._word_indices = (
            tuple(self._index[line] for line in word.all_lines()) if word is not None else ()
        )
        self._word_holdoff_s = cfg.code_word_holdoff_ms() / 1000.0
        # The session's clock, so a stamp and a flip's time can be compared.
        self._clock: Clock = clock if clock is not None else MonotonicClock()
        self._state = [False] * len(self.lines)
        self._falls: list[_Fall] = []
        # Per line: not before this (perf_counter) may it rise again.
        self._low_until = [0.0] * len(self.lines)
        self._queue: queue.Queue[Any] = queue.Queue()
        self._waiting: deque[_Batch] = deque()
        self._done: deque[LineOutput] = deque()
        self._error: BaseException | None = None
        self._n_outputs = 0
        self.n_writes = 0
        self._closed = False
        # Idle: nothing queued, nothing waiting, no pulse up. Under _lock
        # with every submit, so drain() cannot miss one.
        self._lock = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._worker = threading.Thread(target=self._run, name="sync-lines", daemon=True)
        self._worker.start()
        log.info(
            "sync: %d line(s) on an output worker, software-timed (%s)",
            len(self.lines),
            ", ".join(self.lines),
        )

    # -- the caller's side ------------------------------------------------

    def use_clock(self, clock: Clock) -> None:
        """Stamp with ``clock`` from now on (the session's, once it exists)."""
        self._clock = clock

    def pulse(self, line: str) -> None:
        """One pulse of the rig's width on ``line``; returns at once."""
        self.submit([LineCommand(PULSE, line, self._pulse_s)])

    def submit(
        self,
        commands: Iterable[LineCommand],
        *,
        event_t: float | None = None,
        trial_index: int = -1,
    ) -> list[LineOutput]:
        """Queue ``commands`` as one word and return their outputs, to be
        read once the worker has set ``done`` on them (or after ``drain``).

        Pulses of one width in one word are one output on several lines; a
        level set or cleared is its own.
        """
        self.raise_if_failed()
        if self._closed:
            raise SyncError("a sync output after the sync lines were closed")
        batch = _Batch(tuple(commands), [])
        if not batch.commands:
            return []
        pulses: dict[tuple[float, bool], LineOutput] = {}
        words = {command.word for command in batch.commands if command.word is not None}
        if len(words) > 1:
            raise SyncError(
                f"two code words ({', '.join(map(str, sorted(words)))}) were asked for in one "
                f"write: the code lines carry one word at a time"
            )
        for command in batch.commands:
            if command.line not in self._index:
                raise SyncError(
                    f"no sync line {command.line!r} was configured; configured lines: "
                    f"{list(self.lines)}"
                )
            if command.kind == PULSE and not command.pulse_s > 0:
                raise SyncError(f"a pulse on {command.line} needs a width > 0")
            if command.word is not None and (
                command.kind != PULSE or self._index[command.line] not in self._word_indices
            ):
                raise SyncError(f"{command.line} is not a pulsed line of sync.code_word")
            key = (command.pulse_s, command.word is not None)
            output = pulses.get(key) if command.kind == PULSE else None
            if output is None:
                output = LineOutput(
                    self._n_outputs,
                    command.kind,
                    (),
                    event_t=event_t,
                    trial_index=trial_index,
                    pulse_s=command.pulse_s if command.kind == PULSE else None,
                    word=command.word,
                    word_note=command.word_note,
                    holdoff_s=self._word_holdoff_s if command.word is not None else None,
                )
                self._n_outputs += 1
                batch.outputs.append(output)
                if command.kind == PULSE:
                    pulses[key] = output
            if command.line not in output.lines:
                output.lines += (command.line,)
            if command.event is not None and command.event not in output.events:
                output.events += (command.event,)
            batch.owner.append(output)
        with self._lock:
            self._idle.clear()
            self._queue.put(batch)
        return batch.outputs

    def take_done(self) -> list[LineOutput]:
        """The outputs finished since the last call, oldest first."""
        taken = []
        while True:
            try:
                taken.append(self._done.popleft())
            except IndexError:
                return taken

    def drain(self, timeout: float | None = None) -> bool:
        """Wait until everything submitted is written and every pulse has
        fallen (a level stays up). False: still busy after ``timeout``."""
        return self._idle.wait(timeout)

    def raise_if_failed(self) -> None:
        if self._error is not None:
            raise SyncError(
                f"a sync line write failed on the output worker; nothing was written after "
                f"it: {self._error}"
            ) from self._error

    def close(self) -> None:
        """Stop the worker, then zero and release the lines. Never raises
        (NidaqSync.close); a failure is ``raise_if_failed``'s to report."""
        if self._closed:
            return
        self._closed = True
        with self._lock:
            self._idle.clear()
            self._queue.put(_STOP)
        self._worker.join(timeout=_JOIN_S)
        if self._worker.is_alive():
            log.error("sync: the output worker did not stop; releasing the lines under it")
        if self._error is not None:
            log.error("sync: the output worker had failed: %s", self._error)
        self._writer.close()

    # -- the worker -------------------------------------------------------

    def _run(self) -> None:
        while True:
            item = self._next()
            if item is _STOP:
                self._abandon(NOTE_CLOSED)
                self._idle.set()
                return
            if item is not None:
                self._waiting.append(item)
            if self._error is None:
                try:
                    while self._step():
                        pass
                except BaseException as e:  # noqa: BLE001 - raised on the session thread
                    self._error = e
                    log.error("sync: a line write failed on the output worker: %s", e)
            if self._error is not None:
                self._abandon(NOTE_FAILED)
            with self._lock:
                if self._queue.empty() and not self._waiting and not self._falls:
                    self._idle.set()

    def _next(self) -> Any:
        """The next batch, or None when something timed is due first."""
        if not self._falls and not self._waiting:
            return self._queue.get()
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            pass
        wake = min(
            [fall.due for fall in self._falls]
            + ([self._free_at(self._waiting[0])] if self._waiting else [])
        )
        remaining = wake - time.perf_counter()
        if remaining > 0:
            # sleep, not a timed queue.get: a lock's timeout is the coarsest
            # timer some platforms have, and this sets a pulse's width.
            time.sleep(min(remaining, _POLL_S))
        return None

    def _pulsed(self, batch: _Batch) -> set[int]:
        """The lines ``batch`` needs LOW before it is written."""
        needed = {self._index[c.line] for c in batch.commands if c.kind == PULSE}
        if any(command.word is not None for command in batch.commands):
            # A word is read across all its lines at once: none of them may
            # still be up, or inside its hold-off, from the word before.
            needed.update(self._word_indices)
        return needed

    def _free_at(self, batch: _Batch) -> float:
        """When every line ``batch`` pulses is LOW and has been long enough."""
        at = 0.0
        for index in self._pulsed(batch):
            at = max(at, self._low_until[index])
            for fall in self._falls:
                if index in fall.indices:
                    # Falls, then stays low one more width, or a word's
                    # hold-off (set at the fall).
                    at = max(at, fall.due + _low_s(fall.output))
        return at

    def _still_up(self, batch: _Batch) -> bool:
        """Whether a line ``batch`` pulses has a fall not yet written. Its
        low time counts from that write, not from when it was due: a worker
        that reaches a fall late (a slow write before it) would otherwise
        find the next pulse of the line free in the same word, write
        nothing, and lose the pulse."""
        needed = self._pulsed(batch)
        return any(index in fall.indices for fall in self._falls for index in needed)

    def _step(self) -> bool:
        """Write one word if one is due: the pulses that are over, and the
        next batch when its lines are free. Returns whether it wrote."""
        now = time.perf_counter()
        due = [fall for fall in self._falls if fall.due <= now]
        batch = self._waiting[0] if self._waiting else None
        if batch is not None and (self._still_up(batch) or self._free_at(batch) > now):
            batch = None
        if not due and batch is None:
            return False
        state = list(self._state)
        for fall in due:
            for index in fall.indices:
                state[index] = False
        if batch is not None:
            for command in batch.commands:
                state[self._index[command.line]] = command.kind != LEVEL_OFF
        if state != self._state:
            t0 = self._clock.now()
            self._writer.write(state)
            t1 = self._clock.now()
            self.n_writes += 1
        else:
            t0 = t1 = self._clock.now()
        after = time.perf_counter()
        for fall in due:
            self._falls.remove(fall)
            fall.output.t_fall, fall.output.fall_write_s = t1, t1 - t0
            held = fall.indices if fall.output.word is None else self._word_indices
            for index in held:
                self._low_until[index] = max(self._low_until[index], after + _low_s(fall.output))
            self._finish(fall.output)
        if batch is not None:
            self._waiting.popleft()
            self._stamp(batch, state, t0, t1, after)
        self._state = state
        return True

    def _stamp(self, batch: _Batch, state: list[bool], t0: float, t1: float, after: float) -> None:
        """Record what the word that carried ``batch`` did for each output."""
        last: dict[int, LineOutput] = {}
        for command, output in zip(batch.commands, batch.owner, strict=True):
            if command.kind != PULSE:
                last[self._index[command.line]] = output
        for output in batch.outputs:
            if output.kind == PULSE:
                output.t_rise, output.rise_write_s = t1, t1 - t0
                indices = tuple(self._index[line] for line in output.lines)
                self._falls.append(_Fall(after + (output.pulse_s or 0.0), indices, output))
                continue  # finished when it falls
            index = self._index[output.lines[0]]
            was, now = self._state[index], state[index]
            if last[index] is not output:
                # A later command of this word had the last say on the line.
                output.note = NOTE_SET_AND_CLEARED if output.kind == LEVEL_ON else NOTE_ALREADY_LOW
                if output.kind == LEVEL_ON and was:
                    output.note = NOTE_ALREADY_HIGH
            elif was == now:
                output.note = NOTE_ALREADY_HIGH if now else NOTE_ALREADY_LOW
            elif output.kind == LEVEL_ON:
                output.t_rise, output.rise_write_s = t1, t1 - t0
            else:
                output.t_fall, output.fall_write_s = t1, t1 - t0
            self._finish(output)

    def _finish(self, output: LineOutput) -> None:
        output.done = True
        self._done.append(output)

    def _abandon(self, note: str) -> None:
        """Mark everything not yet written as not written. Pulses that are
        up are left for close() to zero: their fall was not written here."""
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is not _STOP:
                self._waiting.append(item)
        for batch in self._waiting:
            for output in batch.outputs:
                output.note = note
                self._finish(output)
        self._waiting.clear()
        for fall in self._falls:
            fall.output.note = note
            self._finish(fall.output)
        self._falls.clear()


def line_commands(cfg: SyncHwConfig) -> dict[str, tuple[LineCommand, ...]]:
    """What each event does to the lines: the levels it clears, then the
    level it sets or the pulse it fires."""
    commands: dict[str, list[LineCommand]] = {}
    for level in cfg.event_levels.values():
        for clearing in level.clear_on:
            commands.setdefault(clearing, []).append(
                LineCommand(LEVEL_OFF, level.line, event=clearing)
            )
    for event, level in cfg.event_levels.items():
        commands.setdefault(event, []).append(LineCommand(LEVEL_ON, level.line, event=event))
    for event, line in cfg.event_lines.items():
        commands.setdefault(event, []).append(
            LineCommand(PULSE, line, cfg.pulse_ms_of(event) / 1000.0, event=event)
        )
    return {event: tuple(todo) for event, todo in commands.items()}


NOTE_NO_CODE = "the event's payload has no {key}: 0 written"


def word_commands(cfg: SyncHwConfig, event: Event) -> tuple[LineCommand, ...]:
    """The code word ``event`` writes (``sync.code_word``): a pulse on the
    line of every set bit and on the strobe; none for an event that writes
    no word.

    The value is the payload key the rig names (``code`` of ``STIM_ON``). A
    missing key writes 0, "no item", and says so on the record. A value that
    is not a whole number, or does not fit the lines, raises SyncError here,
    on the session thread, before anything is written: a truncated word
    would name another item.
    """
    word = cfg.code_word
    if word is None or event.name not in word.events:
        return ()
    key = word.events[event.name]
    note = ""
    value = event.payload.get(key) if event.payload else None
    if value is None:
        value, note = 0, NOTE_NO_CODE.format(key=key)
    try:
        code = word.check_code(value, f"{event.name}'s {key}")
    except ValueError as e:
        raise SyncError(f"{e}. Nothing was written for it") from e
    width_s = cfg.code_word_pulse_ms() / 1000.0
    up = [line for position, line in enumerate(word.lines) if code >> position & 1]
    if word.strobe is not None:
        up.append(word.strobe)
    return tuple(
        LineCommand(PULSE, line, width_s, event=event.name, word=code, word_note=note)
        for line in up
    )


_TRIAL_END = "TRIAL_END"
# How long TRIAL_END waits for the trial's outputs. Past it they are
# recorded with a later event instead.
_TRIAL_END_DRAIN_S = 1.0


class LineSyncSubscriber:
    """Bus subscriber and flip marker (core.engine.FlipMarker) for worker
    output: hands each event's line commands to :class:`LineSync` and puts
    what the worker wrote on the record.

    The events of one flip are emitted one after another, all stamped with
    the flip's time; they are held until the flip's events are all out
    (``flip_done``) and submitted as one word. An event with no flip of its
    own is submitted as it is emitted. Neither waits for a write.

    Every finished output becomes a SYNC_OUTPUT event through ``emit`` (the
    bus), on the session thread, the next time this is called: ``t`` is the
    session clock as the row is made, and the edges' own times are in the
    payload. At TRIAL_END it waits for the trial's outputs to finish, so
    they are recorded with their trial; that is the one place it waits. A
    failed write is raised here (invariant 6), on the event or flip after
    it, at TRIAL_END and by ``flush`` at teardown.
    """

    def __init__(
        self,
        sync: LineSync,
        cfg: SyncHwConfig,
        *,
        clock: Clock,
        emit: Callable[[Event], None] | None = None,
    ) -> None:
        self._sync = sync
        self._cfg = cfg
        self._commands = line_commands(cfg)
        self._word_events = (
            frozenset(cfg.code_word.events) if cfg.code_word is not None else frozenset()
        )
        self._clock = clock
        self._emit = emit
        self._flip_t: float | None = None
        self._held: list[Event] = []
        self.n_outputs = 0
        self.n_not_written = 0

    def __call__(self, event: Event) -> None:
        if event.name == SYNC_OUTPUT_EVENT:
            return
        self._sync.raise_if_failed()
        if event.name in self._commands or event.name in self._word_events:
            if self._flip_t is not None and event.t == self._flip_t:
                self._held.append(event)
            else:
                self._submit([event])
        if event.name == _TRIAL_END:
            # The trial is over and the screen is blank: wait here for what
            # the trial queued (a pulse width at most, usually), so every
            # output of a trial is on the record before its TRIAL_END and
            # before the run's tables are written. No frame is waiting.
            self._sync.drain(_TRIAL_END_DRAIN_S)
            self._sync.raise_if_failed()
        self.report()

    def before_flip(self, flip: object) -> None:
        return

    def after_flip(self, t: float) -> tuple[()]:
        self._sync.raise_if_failed()
        self._flip_t = t
        return ()

    def flip_done(self) -> None:
        self._flip_t = None
        held, self._held = self._held, []
        if held:
            self._submit(held)
        self._sync.raise_if_failed()
        self.report()

    def report(self) -> None:
        """Emit a SYNC_OUTPUT for every output finished since the last call."""
        for output in self._sync.take_done():
            if output.kind == LEVEL_OFF and output.note == NOTE_ALREADY_LOW:
                continue  # a clearing event with nothing to clear: no mark
            self.n_outputs += 1
            if output.t_rise is None and output.t_fall is None:
                self.n_not_written += 1
            if self._emit is not None:
                self._emit(
                    Event(
                        name=SYNC_OUTPUT_EVENT,
                        t=self._clock.now(),
                        trial_index=output.trial_index,
                        payload=output.payload(),
                    )
                )

    def flush(self, timeout: float = 10.0) -> None:
        """At teardown, before the lines are closed: wait for what is
        queued, record it, and raise a write that failed."""
        self.flip_done()
        drained = self._sync.drain(timeout)
        self.report()
        self._sync.raise_if_failed()
        if not drained:
            raise SyncError(f"sync outputs were still being written {timeout:g} s after the end")

    def summary(self) -> dict[str, Any]:
        return {
            "output": "worker",
            "timing": self._sync.timing,
            "lines": list(self._sync.lines),
            "outputs": self.n_outputs,
            "not_written": self.n_not_written,
            "writes": self._sync.n_writes,
        }

    def _submit(self, events: list[Event]) -> None:
        commands = [command for event in events for command in self._commands.get(event.name, ())]
        # The word in the same write as its event's own mark.
        for event in events:
            commands.extend(word_commands(self._cfg, event))
        self._sync.submit(commands, event_t=events[0].t, trial_index=events[0].trial_index)


def make_sync(cfg: SyncHwConfig, clock: Clock | None = None) -> SyncOutput:
    """Construct the sync output a rig config names.

    ``none`` really is none: a no-op that accepts any line. A rig may keep its
    ``event_lines`` map and disable sync for a session with no recording
    attached, and that config has to run.

    ``clock`` is what a worker output stamps its writes with (the session's).
    """
    if cfg.backend == "none":
        return NullSync()
    if cfg.output == "worker":
        lines = list(cfg.lines)
        writer: LineWriter = NidaqLines(lines) if cfg.backend == "nidaq" else SimulatedLines(lines)
        return LineSync(cfg, writer, clock)
    if cfg.backend == "nidaq":
        return NidaqSync(cfg)
    if cfg.backend == "datapixx":
        return DatapixxSync(cfg)
    return SimulatedSync(cfg.event_lines)
