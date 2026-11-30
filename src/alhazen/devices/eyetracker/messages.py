"""TrackerMessageSubscriber: task events as tracker (EDF) messages.

One bus subscriber, one message per event. The default text is the event's
own name lowercased, so a new event needs no wiring to show up in the EDF.

``message_map`` is the escape hatch that keeps legacy strings *out* of
alhazen: a ported experiment whose already-recorded EDFs are parsed by
existing analysis code (``TRIALID 7``, ``TRIAL_RESULT 3``, ...) supplies those
exact strings from its own package, and the framework never learns them.

**Which flip a message reports.** A tracker stamps a message when it is
written, and an event is written after the flip it reports: after the frame
QA, the frame's bookkeeping and every subscriber ahead of this one. A reader
that takes the message's own time as the event's time is late by that much,
a different amount on every event. So each message says what it is about
(``MessageTag``): the trial, a number counting the events this subscriber
has sent (from 1, so a missing number is a message that never arrived), and
its offset from the event: the session clock read just before the message
is handed to the tracker, minus the event's own time. The event's time is
the flip's for an event a phase queued on a flip, and the clock read as it
was emitted for the others (``core/engine.py``). The offset is a read of the
session clock, not of the tracker's: how long the tracker then took to stamp
the message is not in it.

Two ways the tag reaches the recording:

- a backend that keeps its own message table offers ``send_event_message``
  and records the tag beside the text, which stays as it was (the
  TRACKPixx3: three more columns in ``<base>_gaze-messages.csv``);
- any other backend gets the tag written after the text, since an EDF
  message is text and nothing else:
  ``stim_on ## trial=7 event=12 offset_ms=3.412``. This needs the session
  clock, so a subscriber built without ``clock`` sends the text alone.

**Which messages are tagged** (``tags``; ``eyetracker.message_tags`` on the
rig). The tag changes an EDF message's text, and text is what an existing
analysis and SR Research's Data Viewer parse:

- ``"auto"``, the default, tags only a message whose text is alhazen's own
  (the event's name lowercased). Whatever ``message_map`` supplies — a
  string or a callable's result — is sent exactly as given: an experiment
  that names its own messages has something reading them.
- ``True`` tags every message that is not reserved; ``False`` tags none.
- A message SR Research's own tools read (``RESERVED_MESSAGES``,
  ``RESERVED_PREFIXES``: ``TRIALID``, ``TRIAL_RESULT``, ``!V ...``) is
  never tagged, under any setting.

A backend that records the tag beside the text changes no text, so there
every event's row carries it unless ``tags`` is False.

**Length.** A backend may state the longest message its device takes
(``max_message_chars``; the EyeLink's 130), beyond which the device cuts a
message short without a word. A static ``message_map`` string that is
itself longer is refused when the subscriber is built, which is before the
session's first trial. A callable's result is only known while the session
runs, with a subject in place, so one that is too long is not refused: it is
sent as it is, the device cuts it, an error is logged once for that event
name, and a ``TRACKER_MESSAGE_TRUNCATED`` event (``event``, ``length``,
``limit``) goes on the bus each time, so events.csv says which messages the
recording does not hold whole. That needs ``emit`` (the bus's); without it
there is the log line only. A text that fits but would not with its tag is
sent without the tag, with one warning for the session.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from alhazen.core.clock import Clock
from alhazen.core.events import Event
from alhazen.devices.eyetracker.protocol import EyeTracker
from alhazen.errors import ConfigError

log = logging.getLogger(__name__)

MessageMap = dict[str, "str | Callable[[Event], str]"]

# What separates a message's text from its tag. These strings are data: they
# are written into EDFs, so the format is added to and never changed.
TAG_SEPARATOR = " ## "
_TAG_RE = re.compile(r"^trial=(-?\d+) event=(\d+) offset_ms=(-?\d+(?:\.\d+)?)$")


# Messages SR Research's own tools read, which are therefore never tagged:
# the first word of the message, or the start of it. From the EyeLink Data
# Viewer User Manual, "Protocol for EyeLink Data to Viewer Integration":
# TRIALID and TRIAL_RESULT delimit a trial, SYNCTIME and DISPLAY_COORDS set
# its time zero and its screen, FRAMERATE the display's rate, and every
# "!V ..." message is a Data Viewer command (IAREA, TRIAL_VAR, IMGLOAD,
# ...). "!CAL" lines are the tracker's own calibration and validation
# reports, which analyses read for accuracy.
RESERVED_MESSAGES: frozenset[str] = frozenset(
    {"TRIALID", "TRIAL_RESULT", "SYNCTIME", "DISPLAY_COORDS", "FRAMERATE"}
)
RESERVED_PREFIXES: tuple[str, ...] = ("!V", "!CAL")

# The event that records a message the tracker cut short (core/events.py).
TRUNCATED_EVENT = "TRACKER_MESSAGE_TRUNCATED"

# ``tags``: which messages get a tag (module docstring).
TagMode = Literal["auto"] | bool


def is_reserved(text: str) -> bool:
    """Whether ``text`` is a message SR Research's tools read."""
    words = text.split(maxsplit=1)
    return bool(words) and (words[0] in RESERVED_MESSAGES or text.startswith(RESERVED_PREFIXES))


@dataclass(frozen=True)
class MessageTag:
    """What a tracker message is about (see the module docstring)."""

    trial_index: int
    event_index: int
    # Session clock just before the message was sent, minus the event's time.
    offset_ms: float


def tagged(text: str, tag: MessageTag) -> str:
    """``text`` with ``tag`` written after it."""
    return (
        f"{text}{TAG_SEPARATOR}trial={tag.trial_index} event={tag.event_index} "
        f"offset_ms={tag.offset_ms:.3f}"
    )


def split_tag(message: str) -> tuple[str, MessageTag | None]:
    """A recorded message as its text and its tag, None when it has none.

    Only a suffix in exactly the tag's format is one: anything else after
    the separator is the message's own text.
    """
    text, separator, suffix = message.rpartition(TAG_SEPARATOR)
    match = _TAG_RE.match(suffix) if separator else None
    if match is None:
        return message, None
    return text, MessageTag(int(match[1]), int(match[2]), float(match[3]))


class TrackerMessageSubscriber:
    """Bus subscriber writing one tracker message per event.

    Errors are not caught (invariant 6): a tracker that has stopped accepting
    messages means the EDF is losing its alignment marks, which must abort
    loudly rather than produce a session that only looks recorded.
    """

    def __init__(
        self,
        tracker: EyeTracker,
        message_map: MessageMap | None = None,
        *,
        clock: Clock | None = None,
        tags: TagMode = "auto",
        emit: Callable[[Event], None] | None = None,
    ) -> None:
        if tags not in ("auto", True, False):
            raise ValueError(f'tags must be "auto", True or False, got {tags!r}')
        self._tracker = tracker
        self._map: MessageMap = dict(message_map or {})
        self._clock = clock
        self._tags = tags
        self._n_sent = 0
        # A backend that records the tag beside the text (module docstring).
        self._send_event = getattr(tracker, "send_event_message", None)
        # The longest message the device takes, when the backend states one.
        self._max_chars: int | None = getattr(tracker, "max_message_chars", None)
        self._warned_untagged = False
        # The bus's emit, for TRACKER_MESSAGE_TRUNCATED, and the event names
        # whose too-long message has already been logged.
        self._emit = emit
        self._logged_truncated: set[str] = set()
        if self._max_chars is not None:
            for name, entry in self._map.items():
                if isinstance(entry, str) and len(entry) > self._max_chars:
                    raise ConfigError(
                        f"the tracker message for {name} is {len(entry)} characters and this "
                        f"tracker takes {self._max_chars}: it would be cut short in the "
                        f"recording. Shorten it in the task's message map: {entry!r}"
                    )

    def __call__(self, event: Event) -> None:
        entry = self._map.get(event.name)
        if entry is None:
            text = event.name.lower()
        elif callable(entry):
            # A callable sees the whole event, which is how a payload-dependent
            # message (a result code, a reward's manual flag) is produced.
            text = entry(event)
        else:
            text = entry
        if self._max_chars is not None and len(text) > self._max_chars:
            # Known only now, mid-session: sent as it is and put on the
            # record, never raised (module docstring).
            self._n_sent += 1
            self._tracker.send_message(text)
            self._note_truncated(event, len(text))
            return
        self._n_sent += 1
        if self._tags is False:
            self._tracker.send_message(text)
        elif self._send_event is not None:
            # Beside the text, which is unchanged: nothing here to protect.
            self._send_event(
                text, trial_index=event.trial_index, event_index=self._n_sent, event_t=event.t
            )
        elif (
            self._clock is None or is_reserved(text) or (self._tags == "auto" and entry is not None)
        ):
            self._tracker.send_message(text)
        else:
            # The clock is read last, so the offset holds everything that
            # ran between the event's time and this message going out.
            offset_ms = (self._clock.now() - event.t) * 1000.0
            with_tag = tagged(text, MessageTag(event.trial_index, self._n_sent, offset_ms))
            if self._max_chars is not None and len(with_tag) > self._max_chars:
                if not self._warned_untagged:
                    self._warned_untagged = True
                    log.warning(
                        "tracker message %r is sent without its tag: with it the message "
                        "would be %d characters and this tracker takes %d. Its time in the "
                        "recording is when it was written, not the event's. Said once; "
                        "other messages this long are sent the same way",
                        text,
                        len(with_tag),
                        self._max_chars,
                    )
                self._tracker.send_message(text)
            else:
                self._tracker.send_message(with_tag)

    def _note_truncated(self, event: Event, length: int) -> None:
        assert self._max_chars is not None
        if event.name not in self._logged_truncated:
            self._logged_truncated.add(event.name)
            log.error(
                "the tracker message for %s is %d characters and this tracker takes %d: the "
                "recording holds its first %d only, and it carries no tag. Shorten what the "
                "task's message map makes for it. Said once for this event; every such "
                "message is a %s event in events.csv",
                event.name,
                length,
                self._max_chars,
                self._max_chars,
                TRUNCATED_EVENT,
            )
        # Never for the event that reports it: a map that made that one's
        # own message too long would otherwise report itself for ever.
        if self._emit is not None and event.name != TRUNCATED_EVENT:
            t = self._clock.now() if self._clock is not None else event.t
            self._emit(
                Event(
                    name=TRUNCATED_EVENT,
                    t=t,
                    trial_index=event.trial_index,
                    payload={"event": event.name, "length": length, "limit": self._max_chars},
                )
            )
