"""The running trial's phase and live values, handed to the live monitor.

The Trial view's picture of a trial is published once, before its first frame
(task/schematic.py). Two things change while the trial runs and are worth
showing: which of the trial's frames (``TrialPlan.frames``) is on now, and the
live values its phases publish with ``ctx.publish_value`` (a readout the
subject adjusts, a count). ``TrialStateFeed`` carries both, on a channel of its
own, so the picture's channel stays one message per trial.

It must never cost a frame, and it must never lose what matters:

- ``set_value`` is a dictionary write and a comparison. A state leaves at most
  ``max_hz`` times a second, through ``sink``, a non-blocking put on a one-slot
  queue (``LiveMonitorController.publish_trial_state``). The state that leaves
  is the WHOLE current state (trial, attempt, phase, frames passed, values), so
  a state the child has not collected yet is simply superseded: updates
  coalesce, they never queue up, and a slot that is full only delays the next.
- A frame starting (its ``Frame.event`` emitted on the bus) is sent at once, not
  at the next tick, and the frames passed so far travel with every state, so a
  phase squeezed out by coalescing is still known to the page.
- ``end`` sends the trial's final state, retrying for a moment if the slot is
  full: between trials, where a few milliseconds cost the ITI and nothing else.
- ``begin`` starts every trial from nothing (no phase, no values), and a state
  always names its trial and attempt, so nothing from one trial is ever shown
  as another's.

Nothing is serialised here: the sink is handed a small tuple, and the server
child turns it into JSON.

    phase ─ctx.publish_value─▶ set_value ─(≤ max_hz)─▶ sink(state) → True / False (full: dirty)
    bus ─Frame.event─────────▶ on_event  ─(at once)──▶ sink(state)
    runner ─between trials───▶ begin / end (final, retried briefly)
    sink = LiveMonitorController.publish_trial_state ─▶ child ─▶ /api/trial_state
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from typing import Any

# One state as it travels: (trial_index, attempt, t, phase, passed, values).
TrialState = tuple[int, int, float, "str | None", tuple[str, ...], dict[str, float]]
# Where a state goes: True when taken, False when the one-slot channel is full.
TrialStateSink = Callable[[TrialState], bool]

# The fastest live values reach the page: a scale redrawn ten times a second
# reads as live, and costs the session nothing measurable.
MAX_HZ = 10.0
# How many distinct value names one trial may publish: a readout and a few
# counters, not a stream. Names past this are ignored.
MAX_VALUES = 32
# How long ``end`` keeps offering the final state to a full slot.
SETTLE_S = 0.05


class TrialStateFeed:
    """The running trial's phase and values; see the module."""

    def __init__(
        self,
        sink: TrialStateSink,
        now: Callable[[], float],
        *,
        max_hz: float = MAX_HZ,
        settle_s: float = SETTLE_S,
        sleep: Callable[[float], None] = time.sleep,
        wall: Callable[[], float] = time.perf_counter,
    ) -> None:
        if max_hz <= 0 or settle_s < 0:
            raise ValueError("max_hz must be > 0 and settle_s >= 0")
        self._sink = sink
        self._now = now
        self._min_gap_s = 1.0 / max_hz
        self._settle_s = settle_s
        self._sleep = sleep
        self._wall = wall
        self._trial: int | None = None
        self._attempt = 0
        self._active = False
        self._phase: str | None = None
        self._passed: list[str] = []
        self._values: dict[str, float] = {}
        self._frames_by_event: dict[str, str] = {}
        self._dirty = False
        # A frame's start that a full slot refused: offered again at the next
        # chance, not held back by the rate limit.
        self._urgent = False
        self._last_sent: float | None = None
        # States a full slot superseded (kept for a test and a debugger; the
        # page is sent the newest state, which carries everything).
        self.superseded = 0

    # --- between trials (the runner) ------------------------------------

    def begin(self, trial_index: int, attempt: int, frames: Sequence[Any] | None = None) -> None:
        """A new trial: no phase, no values, its frames' events to watch for.
        Its empty state is sent at once, so the page drops the last trial's."""
        self._trial = trial_index
        self._attempt = attempt
        self._active = True
        self._phase = None
        self._passed = []
        self._values = {}
        self._frames_by_event = {}
        self._urgent = False
        for frame in frames or ():
            event = getattr(frame, "event", None)
            if event:
                self._frames_by_event.setdefault(str(event), str(frame.name))
        self._dirty = True
        self._send()

    def end(self) -> None:
        """The trial is over: send its final state, retrying for up to
        ``settle_s`` while the slot is full, then stop taking values."""
        if not self._active:
            return
        self._active = False
        if not self._dirty:
            return
        deadline = self._wall() + self._settle_s
        while not self._send():
            if self._wall() >= deadline:
                return
            self._sleep(0.002)

    @property
    def values(self) -> dict[str, float]:
        """The current trial's latest values (a copy)."""
        return dict(self._values)

    @property
    def phase(self) -> str | None:
        return self._phase

    # --- inside the trial (phases and the bus) ----------------------------

    def set_value(self, name: str, value: float) -> None:
        """``ctx.publish_value``: keep the newest value; send if one is due."""
        if not self._active or not isinstance(name, str) or not name or len(name) > 40:
            return
        try:
            number = float(value)
        except (TypeError, ValueError):
            return
        if not math.isfinite(number):
            return
        values = self._values
        if name not in values and len(values) >= MAX_VALUES:
            return
        if values.get(name) == number and not self._dirty:
            return
        values[name] = number
        self._dirty = True
        self._maybe_send()

    def on_event(self, event: Any) -> None:
        """A bus subscriber: a frame's event lights it, and is sent at once.
        Any other event of the trial is a chance to send a waiting state."""
        if not self._active or getattr(event, "trial_index", None) != self._trial:
            return
        name = getattr(event, "name", None)
        frame = self._frames_by_event.get(name) if isinstance(name, str) else None
        if frame is None:
            if self._dirty:
                self._maybe_send()
            return
        if frame == self._phase:
            # A task may emit the same marker repeatedly (e.g. a flicker).
            # Its conceptual frame has not changed: do not publish per flip.
            if self._dirty:
                self._maybe_send()
            return
        self._phase = frame
        if frame not in self._passed:
            self._passed.append(frame)
        self._dirty = True
        self._urgent = not self._send()

    # --- the channel ------------------------------------------------------

    def _maybe_send(self) -> None:
        if (
            not self._urgent
            and self._last_sent is not None
            and self._wall() - self._last_sent < self._min_gap_s
        ):
            return
        if self._send():
            self._urgent = False

    def _send(self) -> bool:
        if self._trial is None:
            return True
        state: TrialState = (
            self._trial,
            self._attempt,
            float(self._now()),
            self._phase,
            tuple(self._passed),
            dict(self._values),
        )
        self._last_sent = self._wall()
        if self._sink(state):
            self._dirty = False
            return True
        self.superseded += 1
        return False


def state_payload(seq: int, state: TrialState) -> dict[str, Any]:
    """A state as /api/trial_state sends it (the server child's side)."""
    trial_index, attempt, t, phase, passed, values = state
    return {
        "seq": seq,
        "trial_index": trial_index,
        "attempt": attempt,
        "t": t,
        "phase": phase,
        "passed": list(passed),
        "values": dict(values),
    }
