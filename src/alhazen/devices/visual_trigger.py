"""The visual trigger: one event word per flip, latched on the video sync.

A sync line pulsed by software goes up after ``flip()`` returns, after frame
QA and after every pulse and tracker message before it: late by an amount
that differs on every event, and two events of one flip are two pulses one
after the other. Here the word for a flip is handed to the device *before*
the flip, with the instruction to apply it on the next vertical sync, which
is the sync the flip waits for. Its edge in a recording is a hardware time
tied to the frame, and events that share a flip share a word.

What this module decides: which word a flip gets, when it is cleared (by the
next flip, so it lasts one frame), and what is put on the record. What it
cannot know is whether the write and the flip met the same sync. Both are
issued back to back, but a sync falling between them latches the word one
frame early. ``lead_ms`` on every VISUAL_TRIGGER row is the time from the
write to ``flip()`` returning; a lead longer than a frame is flagged
``suspect``. The rig check (``display.photon``) is what measures it.

Nothing here reads a hardware time. VISUAL_TRIGGER's ``t`` is the session
clock after ``flip()`` returned; the word's time is in the neural recording.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any, Protocol, runtime_checkable

from alhazen.config.models import VisualTriggerConfig
from alhazen.core.clock import Clock
from alhazen.core.engine import UpcomingFlip
from alhazen.core.events import Event
from alhazen.errors import SyncError

log = logging.getLogger(__name__)

TRIGGER_EVENT = "VISUAL_TRIGGER"
MISSING_EVENT = "VISUAL_TRIGGER_MISSING"
# ``why`` on a VISUAL_TRIGGER_MISSING row.
WHY_OFF_FLIP = "emitted with no flip of its own, so no word carried it"
WHY_NOT_EMITTED = "the word of a flip carried it, but the event was not emitted on that flip"
LATCH = "video_sync"


@runtime_checkable
class WordOutput(Protocol):
    """A sync output that can latch a word on the next video sync."""

    def schedule_word(self, word: int) -> None: ...


class VisualTrigger:
    """The engine's flip marker for the event word (core.engine.FlipMarker),
    and a bus subscriber that records a mapped event no word announced.

    What can be known before trial 1 is refused when the session is built
    (session/builder.py). Nothing here ends a running session: a mark that
    went missing mid-trial is put on the record as VISUAL_TRIGGER_MISSING,
    logged and counted, and the trial carries on."""

    def __init__(
        self,
        output: WordOutput,
        cfg: VisualTriggerConfig,
        clock: Clock,
        frame_period_s: float | None = None,
        emit: Callable[[Event], None] | None = None,
    ) -> None:
        if not isinstance(output, WordOutput):
            raise SyncError(
                f"sync.visual_trigger is set, but the sync output ({type(output).__name__}) "
                f"cannot latch a word on the video sync"
            )
        self._output = output
        self._cfg = cfg
        self._clock = clock
        self._frame_period_s = frame_period_s
        self._showing = 0  # the word the lines hold, as far as was commanded
        self._issued_t: float | None = None
        self._pending: tuple[int, tuple[str, ...], int] | None = None
        self._announced: list[str] = []
        self._announced_trial = 0
        self._emit = emit
        # For the session summary.
        self.n_words = 0
        self.n_missing = 0

    def before_flip(self, flip: UpcomingFlip) -> None:
        mapped = tuple(name for name in flip.events if name in self._cfg.event_bits)
        word = self._cfg.word(mapped, flip.trial_index)
        self._pending = None
        if word == self._showing == 0:
            return  # nothing to raise, nothing to clear: no device call
        self._issued_t = self._clock.now()
        self._output.schedule_word(word)
        self._showing = word
        if word:
            self._pending = (word, mapped, flip.trial_index)
            self._announced = list(mapped)
            self._announced_trial = flip.trial_index
            self.n_words += 1

    def after_flip(self, t: float) -> Iterable[tuple[str, dict]]:
        if self._pending is None:
            return ()
        word, events, _trial = self._pending
        self._pending = None
        _names, trial_mod = self._cfg.decode(word)
        payload: dict[str, Any] = {
            "word": word,
            "events": list(events),
            "trial_mod": trial_mod,
            "latch": LATCH,
            "onset": "software: flip() returned; the word's own time is in the recording",
        }
        if self._issued_t is not None:
            lead_s = t - self._issued_t
            payload["lead_ms"] = round(lead_s * 1000.0, 3)
            if self._frame_period_s is not None and lead_s > 1.5 * self._frame_period_s:
                # A sync may have passed between the write and the flip.
                payload["suspect"] = True
        return ((TRIGGER_EVENT, payload),)

    def flip_done(self) -> None:
        left, self._announced = self._announced, []
        for name in left:
            # The lines showed a mark for an event the record does not hold.
            self._missing(name, self._announced_trial, self._clock.now(), WHY_NOT_EMITTED)

    def on_event(self, event: Event) -> None:
        """Bus subscriber: a mapped event should have been in the word of the
        flip that carries it. One emitted any other way has no hardware mark;
        that is recorded, so a recording missing marks does not look
        complete, and the session goes on."""
        if event.name not in self._cfg.event_bits:
            return
        if event.name in self._announced:
            self._announced.remove(event.name)
            return
        self._missing(event.name, event.trial_index, event.t, WHY_OFF_FLIP)

    def _missing(self, name: str, trial_index: int, t: float, why: str) -> None:
        self.n_missing += 1
        log.warning("visual trigger: no valid mark for %s on trial %d: %s", name, trial_index, why)
        if self._emit is not None:
            self._emit(
                Event(
                    name=MISSING_EVENT,
                    t=t,
                    trial_index=trial_index,
                    payload={"event": name, "trial": trial_index, "why": why},
                )
            )

    def summary(self) -> dict[str, int]:
        """For session.json: words raised, and marks that went missing."""
        return {"words": self.n_words, "missing": self.n_missing}

    def clear(self) -> None:
        """Lower the lines now (teardown, or a trial that raised mid-frame)."""
        if self._showing:
            self._output.schedule_word(0)
            self._showing = 0
