"""What the *subject* does with their hands: key presses and a scroll wheel.

Distinct from ``core/commands.py``, which is the *experimenter's* keyboard —
different person, different keys, different consequences. A subject's press is
data (it becomes a response and a reaction time); an experimenter's is control
(pause, calibrate, quit). Keeping them apart means a task can bind "space"
without colliding with the session controls, and a scripted test can drive one
without the other.

Both live behind one protocol so the engine's per-frame input snapshot is
assembled the same way whatever the rig has attached.
"""

from __future__ import annotations

import logging
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from alhazen.config.models import ResponseConfig
    from alhazen.core.clock import Clock

log = logging.getLogger(__name__)

# How a press's time is known. Written to the trial record beside every
# reaction time (ResponseWindow's ``<rt>_timing`` column), so the words are
# data and do not change.
#
# - ``keyboard``: the keyboard's own timestamp for the key going down, placed
#   on the session clock by a clock comparison that passed its tolerance.
#   It is when the operating system's input queue stamped the press, not when
#   the finger closed the switch: the keyboard's scan and USB latency sit
#   before it and are not measured here.
# - ``unsynchronized``: the device reported the press, but its timestamp was
#   missing or could not be placed on the session clock within tolerance.
# - ``unavailable``: the device has no per-press timestamps at all (the
#   window's event queue, a scripted input); only the frame it was read on is
#   known.
TIMING_KEYBOARD = "keyboard"
TIMING_UNSYNCHRONIZED = "unsynchronized"
TIMING_UNAVAILABLE = "unavailable"
PRESS_TIMINGS = (TIMING_KEYBOARD, TIMING_UNSYNCHRONIZED, TIMING_UNAVAILABLE)


@dataclass(frozen=True)
class KeyPress:
    """One key going down, and what is known about when.

    ``t`` is seconds on the session clock and is set only with ``timing ==
    "keyboard"``: a press whose time was not measured carries None, never the
    time it was read at.
    ``sync_uncertainty_s`` is half the width of the clock comparison the
    conversion used (see ``ClockBridge``), when one was made.
    """

    name: str
    t: float | None = None
    timing: str = TIMING_UNAVAILABLE
    sync_uncertainty_s: float | None = None

    def __post_init__(self) -> None:
        if self.timing not in PRESS_TIMINGS:
            raise ValueError(f"KeyPress timing {self.timing!r} is not one of {PRESS_TIMINGS}")
        if (self.t is None) != (self.timing != TIMING_KEYBOARD):
            raise ValueError(
                f"KeyPress(t={self.t!r}, timing={self.timing!r}): a press has a time exactly "
                f"when its timing is {TIMING_KEYBOARD!r}"
            )


@dataclass(frozen=True)
class ResponseSample:
    """One frame's worth of subject input.

    ``keys`` are the presses since the previous poll, oldest first — a list,
    not a single key, because a fast double-press inside one frame must not be
    silently dropped. ``wheel`` is that frame's scroll movement, positive up.

    ``presses`` are the same presses, in the same order, each with what is
    known about its time. A device that reports only ``keys`` leaves it
    empty, and a phase then treats every press as ``unavailable``.
    """

    keys: tuple[str, ...] = ()
    wheel: float = 0.0
    presses: tuple[KeyPress, ...] = ()

    def __post_init__(self) -> None:
        if self.presses and tuple(p.name for p in self.presses) != tuple(self.keys):
            raise ValueError(
                f"ResponseSample presses {[p.name for p in self.presses]} do not match its "
                f"keys {list(self.keys)}"
            )


@runtime_checkable
class ResponseDevice(Protocol):
    def poll(self) -> ResponseSample:
        """Everything the subject did since the last call. Called once per
        frame by the engine's input provider; each press is reported once."""
        ...


class NullResponse:
    """A rig with nothing for the subject to press (an unattended simulated
    session). Reports nothing, forever."""

    # No device at all, and so not a stand-in for one (devices/stand_ins.py).
    is_stand_in = False

    def poll(self) -> ResponseSample:
        return ResponseSample()


class SubjectKeyboard:
    """The subject's keyboard and scroll wheel, read through psychopy.

    Both come from the same window's event queue, so they are polled together
    rather than as two devices the builder would have to merge. A rig with no
    wheel simply reports 0.0 every frame.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(
        self,
        keys: tuple[str, ...] | None = None,
        key_getter: Callable[[], list[str]] | None = None,
        wheel_getter: Callable[[], float] | None = None,
        window: Any = None,
    ) -> None:
        # Restricting to the task's own keys at the source (rather than
        # filtering in a phase) keeps an experimenter's session-control press
        # from ever being recorded as if the subject had answered.
        self._keys = tuple(keys) if keys is not None else None
        self._key_getter = key_getter
        self._wheel_getter = wheel_getter
        self._window = window
        self._mouse: Any = None
        self._command_keys: Callable[[list[str] | None], list[str]] | None = None
        self._take_unmatched: Callable[[], list[str]] | None = None

    def share_command_queue(
        self,
        read: Callable[[list[str] | None], list[str]],
        take_unmatched: Callable[[], list[str]],
        share_keys: Callable[[tuple[str, ...] | None], None],
    ) -> None:
        self._command_keys = read
        self._take_unmatched = take_unmatched
        if self._key_getter is None:
            share_keys(self._keys)

    def _get_keys(self) -> list[str]:
        if self._key_getter is not None:
            unmatched = self._take_unmatched() if self._take_unmatched is not None else []
            return [
                *[key for key in unmatched if self._keys is None or key in self._keys],
                *self._key_getter(),
            ]
        if self._command_keys is not None:
            names = list(self._keys) if self._keys is not None else None
            return self._command_keys(names)
        # Lazy: psychopy must not be imported to construct this class, only
        # to read from it.
        from psychopy import event

        return list(event.getKeys(keyList=self._keys))

    def _get_wheel(self) -> float:
        if self._wheel_getter is not None:
            return self._wheel_getter()
        if self._window is None:
            return 0.0
        from psychopy import event

        if self._mouse is None:
            self._mouse = event.Mouse(win=self._window)
        # getWheelRel returns movement since the last call on both axes; the
        # vertical one is the knob an adjustment task turns.
        return float(self._mouse.getWheelRel()[1])

    def poll(self) -> ResponseSample:
        keys = tuple(self._get_keys())
        # The window's queue says which keys, not when: every press is
        # ``unavailable``, and its reaction time is the frame's alone.
        return ResponseSample(
            keys=keys, wheel=self._get_wheel(), presses=tuple(KeyPress(name=k) for k in keys)
        )


class ClockBridge:
    """Where a device clock's readings fall on the session clock.

    The two clocks are not assumed to share an epoch or a source. On Linux
    psychtoolbox's ``GetSecs`` is wall time and ``perf_counter`` is not, so
    the two differ by decades. They are compared instead: the device clock is
    read between two reads of the session clock, the device read is taken to
    have happened midway, and half the gap between the session reads is how
    wrong that can be. Of ``reads`` such comparisons the tightest is kept.

    The comparison is made when presses are read, a frame or less after they
    happened, so a slow drift or a step between the clocks (wall time being
    corrected) reaches a press only if it happened within that frame.
    """

    def __init__(
        self, session_now: Callable[[], float], device_now: Callable[[], float], reads: int = 3
    ) -> None:
        self._session_now = session_now
        self._device_now = device_now
        self._reads = max(1, int(reads))

    def measure(self) -> tuple[float, float]:
        """(offset, uncertainty) in seconds: ``device_t + offset`` is the
        session time, to within ``uncertainty``."""
        best: tuple[float, float] | None = None
        for _ in range(self._reads):
            before = self._session_now()
            device = self._device_now()
            after = self._session_now()
            uncertainty = (after - before) / 2.0
            if best is None or uncertainty < best[1]:
                best = ((before + after) / 2.0 - device, uncertainty)
        assert best is not None
        return best


DEFAULT_MAX_SYNC_UNCERTAINTY_S = 0.0005


class TimestampedKeyboard:
    """The subject's keys read through PsychoPy's psychtoolbox keyboard, each
    press with the time the key went down.

    PsychoPy's ``Keyboard`` on its ``ptb`` backend reads a psychtoolbox
    KbQueue, which stamps each key-down when the operating system's input
    queue receives it, independent of the frame loop. PsychoPy reports that
    as ``KeyPress.tDown`` on its ``logging.defaultClock``; ``device_now``
    reads that same clock, and a ``ClockBridge`` places ``tDown`` on the
    session clock at every poll that brought a press.

    A press whose time cannot be placed is still a press: it is reported
    with ``timing="unsynchronized"`` and no time. That is the case when the
    clock comparison is wider than ``max_sync_uncertainty_s``, when ``tDown``
    is missing or not a number, and when the converted time is later than the
    read that returned it.

    The window's own key queue is drained on every poll (``drain``). The
    experimenter's commands are read from it earlier in the frame; what is
    left would otherwise pile up and be read by the pause menu as if just
    pressed.
    """

    # Real hardware, also when handed to build_session as an object.
    is_stand_in = False

    def __init__(
        self,
        clock: Clock,
        keyboard: Any,
        *,
        device_now: Callable[[], float] | None = None,
        drain: Callable[[], None] | None = None,
        max_sync_uncertainty_s: float = DEFAULT_MAX_SYNC_UNCERTAINTY_S,
        wheel_getter: Callable[[], float] | None = None,
        window: Any = None,
    ) -> None:
        self._clock = clock
        self._keyboard = keyboard
        self._bridge = ClockBridge(clock.now, device_now or _psychopy_default_clock_now)
        self._drain = drain if drain is not None else _drain_window_keys
        self.max_sync_uncertainty_s = float(max_sync_uncertainty_s)
        # The wheel still comes from the window: psychtoolbox's queue has keys only.
        self._wheel = SubjectKeyboard(key_getter=list, wheel_getter=wheel_getter, window=window)
        self._warned_unsynchronized = False

    def _press(self, raw: Any, offset: float, uncertainty: float, read_t: float) -> KeyPress:
        name = str(getattr(raw, "name", raw))
        t_down = getattr(raw, "tDown", None)
        why = None
        t = None
        if isinstance(t_down, bool) or not isinstance(t_down, (int, float)):
            why = f"the keyboard gave no timestamp ({t_down!r})"
        elif not math.isfinite(t_down):
            why = f"the keyboard's timestamp is not a number ({t_down!r})"
        elif uncertainty > self.max_sync_uncertainty_s:
            why = (
                f"the clock comparison was {uncertainty * 1000:.3f} ms wide, over the "
                f"{self.max_sync_uncertainty_s * 1000:.3f} ms allowed"
            )
        else:
            t = float(t_down) + offset
            if t > read_t + uncertainty:
                why = f"its time is {(t - read_t) * 1000:.3f} ms after it was read"
                t = None
        if why is not None:
            if not self._warned_unsynchronized:
                self._warned_unsynchronized = True
                log.warning(
                    "key %r could not be timed on the session clock: %s. It is recorded as "
                    "%r with no keyboard reaction time; further cases are not logged.",
                    name,
                    why,
                    TIMING_UNSYNCHRONIZED,
                )
            return KeyPress(name, None, TIMING_UNSYNCHRONIZED, uncertainty)
        return KeyPress(name, t, TIMING_KEYBOARD, uncertainty)

    def poll(self) -> ResponseSample:
        # waitRelease=False: a press is reported when the key goes down. The
        # default waits for the release, a key-hold later.
        raw = list(self._keyboard.getKeys(keyList=None, waitRelease=False, clear=True))
        presses: tuple[KeyPress, ...] = ()
        if raw:
            offset, uncertainty = self._bridge.measure()
            read_t = self._clock.now()
            presses = tuple(self._press(key, offset, uncertainty, read_t) for key in raw)
        self._drain()
        return ResponseSample(
            keys=tuple(p.name for p in presses),
            wheel=self._wheel._get_wheel(),
            presses=presses,
        )


def _psychopy_default_clock_now() -> float:
    """The clock PsychoPy's ptb keyboard reports ``tDown`` on."""
    from psychopy import logging as psychopy_logging

    return float(psychopy_logging.defaultClock.getTime())


def _drain_window_keys() -> None:
    from psychopy import event

    event.getKeys()


def _open_ptb_keyboard(device: int) -> Any:
    """PsychoPy's keyboard on the psychtoolbox backend, or RuntimeError.

    PsychoPy falls back to its window event queue when psychtoolbox is not
    usable, and that backend's ``tDown`` is the time the key was read. A rig
    that asked for keyboard timestamps is refused here instead."""
    from psychopy.hardware import keyboard as psychopy_keyboard

    if device != -1 and sys.platform == "win32":
        raise RuntimeError(
            "devices.response names a device, but psychtoolbox on Windows reads all keyboards "
            "as one and cannot tell them apart. Remove device/device_name on this rig."
        )
    keyboard = psychopy_keyboard.Keyboard(device=device, backend="ptb")
    backend = psychopy_keyboard.KeyboardDevice._backend
    if backend != "ptb":
        raise RuntimeError(
            f"devices.response asked for backend 'ptb', but psychopy's keyboard came up on the "
            f"{backend!r} backend, whose key times are read times. Install psychtoolbox and give "
            f"this user access to the input devices, or remove devices.response to use the "
            f"window's key queue with frame-based reaction times."
        )
    return keyboard


def _list_ptb_keyboards() -> list[dict[str, Any]]:
    from psychopy.hardware import keyboard as psychopy_keyboard

    return list(psychopy_keyboard.getKeyboards())


def make_response(
    cfg: ResponseConfig | None,
    *,
    clock: Clock,
    window: Any,
    open_keyboard: Callable[[int], Any] | None = None,
    list_keyboards: Callable[[], list[dict[str, Any]]] | None = None,
) -> ResponseDevice:
    """The subject's response device a rig file describes.

    No ``devices.response`` section, or ``backend: event``, is the window's
    key queue as before: every keyboard attached, no press times.
    ``backend: ptb`` is ``TimestampedKeyboard``, on every keyboard or on the
    one device named.
    """
    if cfg is None or cfg.backend == "event":
        return SubjectKeyboard(window=window)
    device = -1 if cfg.device is None else cfg.device
    if cfg.device_name is not None:
        # The whole product name, whatever its case: part of a name would
        # also match a second device whose name merely starts the same way.
        wanted = cfg.device_name.strip().casefold()
        found = (list_keyboards or _list_ptb_keyboards)()
        matches = [k for k in found if str(k.get("product", "")).strip().casefold() == wanted]
        if len(matches) != 1:
            names = sorted(str(k.get("product", "")) for k in found)
            raise RuntimeError(
                f"devices.response.device_name {cfg.device_name!r} matches {len(matches)} "
                f"keyboards; it must be the whole product name of exactly one (case is "
                f"ignored). Attached: {names}"
            )
        device = int(matches[0]["index"])
    keyboard = (open_keyboard or _open_ptb_keyboard)(device)
    return TimestampedKeyboard(
        clock,
        keyboard,
        max_sync_uncertainty_s=cfg.max_sync_uncertainty_ms / 1000.0,
        window=window,
    )
