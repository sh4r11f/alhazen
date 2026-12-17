"""CalibrationDrive: alhazen's calibration, with the EyeLink as its backend.

One call to ``doTrackerSetup()`` is one alhazen calibration. pylink's loop
inside it is SR's own (it draws each target through the custom display and
asks ``get_input_key()`` for keys, which it passes to the tracker); this
class is what answers that call. Nobody works the tracker's setup screen:
the drive sends the key that starts the calibration, the key that accepts a
target when the experimenter says so, the key that accepts the fit when the
last target has been taken, and the key that leaves the setup::

    OPEN ─c─▶ ENTERING ─▶ WALK ─(last target taken)─▶ RESULT ─ENTER─▶ ACCEPTING
                            │  ▲                                          │
                 pause/ESC  │  └── resume ── CAMERA ◀── camera command    ▼
                            ▼                                          LEAVING ─ESC─▶ done
                        DISCARDING ──────────────────────────────────────▲

It is a state machine with no I/O: ``step()`` is given where the tracker is
(its calibration mode or not, the result it holds) and what the experimenter
asked for, and returns the keys to send. Every wait on the tracker is
bounded, and a tracker that does not follow ends the calibration with a
failure in words; the one unbounded wait is for the experimenter, at a
target of a manual walk.

**What counts as a fit.** Alhazen drove it, so it knows: every target of the
layout was shown and taken, the fit was accepted, the tracker left its
calibration. The tracker's result code decides when it gives one (0 good,
27 aborted, anything else not good). A tracker that gives none (NO_REPLY,
as an EyeLink 1000 CL 4.594 does) is not asked again: the fit stands on
those facts, and the session's validation measures it.

**What counts as a target taken, for the per-target reward.** pylink has no
call or callback that says the tracker accepted a fixation: it reports one
result for the whole calibration, and its display callbacks only draw and
erase. ``accepted`` is therefore inferred, and only from what the tracker
cannot do without having taken a target:

- it showed a position not shown before in this walk: the target that was up
  before it is taken (the tracker moves on to a new point only then);
- it gave a good result for the whole calibration (``confirm_fit``): the one
  position still not counted, the last, is taken;
- it gave no new result to read and the fit was made (the outcome is FIT,
  and the tracker gave no failure code or text: eyelink.py ``_confirm_fit``):
  the same, once the setup has closed. A CL 4.594 leaves the same text after
  every good calibration, so only its first has a new result.

Nothing else counts: an erase or a cleared display, a key sent, a position
shown again (BACKSPACE, a repeat), time passing, the walk being discarded or
left. A cleared display between two targets breaks the first inference, and
more or fewer than one position left uncounted breaks the second: the target
is then not counted at all. ``taken`` (below) is the older, looser count the
walk itself runs on, a target shown and taken down again; it is not used for
the reward.

The keys are the tracker's own for each step (SR's key reference): C, SPACE,
BACKSPACE, ENTER, ESC, and in the camera section ENTER (image), the arrows
and A (thresholds). They reach it only as ``get_input_key()``'s return
value.

Interface: ``target``, ``display_cleared``, ``step``, ``confirm_fit``,
``take_accepted``; then ``done``, ``outcome``, ``progress``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from alhazen.core.clock import Clock

log = logging.getLogger(__name__)

RESUME, BACK, PAUSE = "resume", "back", "pause"
# Another picture on the target up. It sends the tracker nothing: the picture
# is this side's drawing. (There is no skip: the Host's calibration has no
# key that leaves a point without taking it or ending the walk.)
NEW_PICTURE = "new_picture"

# The camera section's commands, and the tracker's key for each. The first
# opens the section (and with it the camera image); the others act in it.
CAMERA_IMAGE = "camera_image"
CAMERA_KEYS: dict[str, str] = {
    "camera_next_image": "right",
    "camera_auto_threshold": "a",
    "camera_pupil_threshold_up": "up",
    "camera_pupil_threshold_down": "down",
    "camera_cr_threshold_up": "equal",
    "camera_cr_threshold_down": "minus",
}
CAMERA_COMMANDS = (CAMERA_IMAGE, *CAMERA_KEYS)
COMMANDS = (RESUME, BACK, PAUSE, NEW_PICTURE, *CAMERA_COMMANDS)

# Returned among the keys when the tracker did not leave its setup for ESC:
# the caller ends the setup through the API (``exitCalibration()``).
EXIT = "!exit"

# How long the tracker has to follow a key, and how often the key is sent.
FOLLOW_S = 3.0
TRIES = 3
# How long after the last target is taken the tracker's result is waited
# for before the fit is accepted without one.
RESULT_WAIT_S = 1.0
# How long after SPACE a target may stay up before it is said not to have
# been taken. The tracker takes a fixation only while it sees a steady eye,
# and gives no reply when it does not: the target staying up is the sign.
UNTAKEN_S = 1.5

OPEN, ENTERING, WALK, RESULT, ACCEPTING, DISCARDING, CAMERA, LEAVING, DONE = (
    "open",
    "entering",
    "walk",
    "result",
    "accepting",
    "discarding",
    "camera",
    "leaving",
    "done",
)

# How a calibration ended.
FIT, ABANDONED, REFUSED, LEFT_EARLY, HOST_FAILURE, CAMERA_CLOSED = (
    "fit",
    "abandoned",
    "refused",
    "left early",
    "tracker reports failure",
    "camera closed",
)


@dataclass(frozen=True)
class DriveOutcome:
    """How the calibration ended: ``kind`` (FIT, ABANDONED, …), how many
    targets had been taken, and the account in words."""

    kind: str
    taken: int
    note: str


@dataclass(frozen=True)
class TrackerSays:
    """What ``step()`` is told of the tracker: whether it is in its
    calibration, and the result code it gave for this calibration, None
    while it has given none (NO_REPLY, or a code held from before)."""

    calibrating: bool
    code: int | None = None
    mode: int | None = None


class CalibrationDrive:
    """See the module docstring."""

    def __init__(
        self,
        n_targets: int,
        advance: str,
        clock: Clock,
        *,
        ok_code: int = 0,
        abort_code: int = 27,
        follow_s: float = FOLLOW_S,
        result_wait_s: float = RESULT_WAIT_S,
        camera_first: bool = False,
    ) -> None:
        self._n = n_targets
        # Open on the camera image (eyetracker.calibration_opens_camera):
        # the first key is ENTER from the setup menu, not C, so the eye can be
        # checked before any target is drawn; Resume then starts the walk.
        self._camera_first = camera_first
        self._camera_due = 0.0
        self._camera_tries = 0
        self._camera_ready = False
        self._advance = advance
        self._clock = clock
        self._ok = ok_code
        self._abort = abort_code
        self._follow_s = follow_s
        self._result_wait_s = result_wait_s
        self.state = OPEN
        self.outcome: DriveOutcome | None = None
        # The walk: every position shown, in the order first shown, the one
        # on the screen now, and when the last of the layout was taken down.
        self.positions: list[tuple[float, float]] = []
        self.current: int | None = None
        self._taken: set[int] = set()
        # The targets inferred taken in this walk (module docstring), those
        # not yet handed out (one-based), and the target that was up before
        # the screen was left empty, None once a display clear came between.
        self._accepted: set[int] = set()
        self._newly_accepted: list[int] = []
        self._previous: int | None = None
        # How many times a target has come up (one shown again counts
        # again): whoever holds the experimenter's clicks tells by it which
        # were made before the target now up was there.
        self.appearances = 0
        self._camera_wanted = False
        # When SPACE was first sent for the target now up; None once the
        # tracker has moved on from it. A key sent is not a target taken.
        self._asked_at: float | None = None
        # The targets (one-based) an accept was sent for and not yet handed
        # out (take_asked), and how many new pictures were asked for.
        self._newly_asked: list[int] = []
        # How many walks this drive has begun: a walk started over (after
        # the camera section, or a restart on the Host PC) is a new one.
        self.walks = 0
        self._new_pictures = 0
        self._last_taken_at: float | None = None
        self._deadline = 0.0
        self._tries = 0
        self._key = ""
        # What follows a discard: the camera section, or the end.
        self._after_discard: DriveOutcome | None = None

    # ------------------------------------------------------------------
    # The targets, as the tracker has them drawn
    # ------------------------------------------------------------------

    def target(self, position: tuple[float, float] | None) -> None:
        """A target drawn at ``position``, or taken down (None)."""
        if self.state not in (ENTERING, WALK, RESULT):
            return
        if position is None or self.current is None or position != self.positions[self.current]:
            self._asked_at = None
        if position is None:
            if self.current is not None:
                self._taken.add(self.current)
                self._previous = self.current
                self.current = None
            # Every position of the layout shown and none up: the walk is
            # over, unless the tracker shows one again (it may repeat one).
            if len(self._taken) >= self._n:
                self._last_taken_at = self._clock.now()
            return
        before = self.current if self.current is not None else self._previous
        self._previous = None
        if position not in self.positions:
            self.positions.append(position)
            # The tracker moved on to a point it had not shown: it took the
            # one before. Not in RESULT, and not past the layout's count.
            if self.state != RESULT and len(self.positions) <= self._n and before is not None:
                self._accept(before)
        if self.current != self.positions.index(position):
            self.appearances += 1
        self.current = self.positions.index(position)
        self._taken.discard(self.current)
        self._last_taken_at = None

    def display_cleared(self) -> None:
        """The whole calibration display was set up, cleared or closed (not
        one target erased): what comes up next does not say the target
        before it was taken."""
        self._previous = None

    def confirm_fit(self) -> None:
        """The tracker gave a good result for this walk's calibration. The
        last target is taken with it, when it is the only one not counted."""
        fit = self.outcome is not None and self.outcome.kind == FIT
        if self.state not in (RESULT, ACCEPTING) and not fit:
            return
        if self.current is not None or len(self.positions) != self._n:
            return
        left = [i for i in range(self._n) if i not in self._accepted]
        if len(left) == 1:
            self._accept(left[0])

    def _accept(self, index: int) -> None:
        if index not in self._accepted:
            self._accepted.add(index)
            self._newly_accepted.append(index + 1)

    def take_accepted(self) -> list[int]:
        """The targets inferred taken since the last call, one-based, each
        once in a walk, oldest first."""
        newly, self._newly_accepted = self._newly_accepted, []
        return newly

    def take_asked(self) -> list[int]:
        """The targets an accept (SPACE) was sent for since the last call,
        one-based, oldest first: the experimenter's judgement that the eye
        is on the target, whatever the tracker then makes of the key. A
        target asked for again is listed again."""
        asked, self._newly_asked = self._newly_asked, []
        return asked

    def take_new_pictures(self) -> int:
        """How many new pictures were asked for the target up since the last
        call."""
        count, self._new_pictures = self._new_pictures, 0
        return count

    @property
    def accepted(self) -> int:
        """How many targets of this walk are inferred taken."""
        return len(self._accepted)

    @property
    def taken(self) -> int:
        """How many targets have been shown and taken down again."""
        return len(self._taken)

    @property
    def untaken(self) -> bool:
        """SPACE was sent for the target on the screen and the tracker has
        not taken it (UNTAKEN_S on)."""
        return (
            self.state == WALK
            and self.current is not None
            and self._asked_at is not None
            and self._clock.now() - self._asked_at >= UNTAKEN_S
        )

    @property
    def done(self) -> bool:
        return self.state == DONE

    # ------------------------------------------------------------------
    # One turn
    # ------------------------------------------------------------------

    def accepts(self, says: TrackerSays) -> tuple[str, ...]:
        """The commands ``step()`` can act on at this turn. One it cannot
        (Resume with no target up yet) is left with whoever holds it, so it
        is never acknowledged as done when nothing was sent for it."""
        state = self.state
        walking = state == WALK or (state == ENTERING and says.calibrating)
        if walking:
            target_up = (RESUME, BACK, NEW_PICTURE) if self.current is not None else ()
            return (PAUSE, *target_up, *CAMERA_COMMANDS)
        if state in (OPEN, ENTERING):
            return (PAUSE, *CAMERA_COMMANDS)
        if state == CAMERA:
            return (PAUSE, RESUME, *CAMERA_KEYS)
        if state in (RESULT, ACCEPTING):
            return (PAUSE,)
        return ()

    def step(self, says: TrackerSays, commands: list[str]) -> list[str]:
        """The keys to send now. ``commands`` are the experimenter's since
        the last turn (COMMANDS), oldest first; one that means nothing where
        the calibration is now is dropped, never kept for later."""
        now = self._clock.now()
        keys: list[str] = []
        if self.state == ENTERING and says.calibrating:
            # Before the commands: a SPACE for the first target counts.
            self._begin_walk()
        for command in commands:
            keys += self._command(command, now)
        keys += self._follow(says, now)
        return keys

    def _command(self, command: str, now: float) -> list[str]:
        state = self.state
        if command == PAUSE:
            if state in (WALK, RESULT, ACCEPTING):
                return self._discard(
                    DriveOutcome(ABANDONED, self.taken, self._abandoned_note()), now
                )
            if state in (OPEN, ENTERING, CAMERA):
                kind = CAMERA_CLOSED if state == CAMERA else ABANDONED
                what = (
                    "the camera section was closed without calibrating"
                    if state == CAMERA
                    else "abandoned before the first target"
                )
                return self._leave(DriveOutcome(kind, 0, what), now)
            return []
        if state == WALK:
            if command == RESUME and self.current is not None:
                if self._asked_at is None:
                    self._asked_at = now
                self._newly_asked.append(self.current + 1)
                return ["space"]
            if command == NEW_PICTURE and self.current is not None:
                self._new_pictures += 1
                return []
            if command == BACK and self.current is not None:
                return ["backspace"]
            if command in CAMERA_COMMANDS:
                log.info("EyeLink calibration: the walk is put aside for the camera section")
                return self._discard(None, now)
            return []
        if state in (OPEN, ENTERING) and command in CAMERA_COMMANDS:
            # Asked for as the calibration starts: opened once the tracker
            # is in its calibration, which is where it is left from.
            self._camera_wanted = True
            return []
        if state == CAMERA:
            if command == RESUME:
                return self._send("c", ENTERING, now)
            if command in CAMERA_KEYS:
                return [CAMERA_KEYS[command]]
        return []

    def _follow(self, says: TrackerSays, now: float) -> list[str]:
        state = self.state
        if state == OPEN:
            if self._camera_first:
                self._camera_first = False
                self._camera_wanted = False
                return self._open_camera(says, now)
            return self._send("c", ENTERING, now)
        if state == ENTERING:
            if says.calibrating:
                self._begin_walk()
                return []
            return self._again(now, "did not enter its calibration", REFUSED)
        if state == WALK:
            if self._camera_wanted and says.calibrating:
                self._camera_wanted = False
                return self._discard(None, now)
            if not says.calibrating:
                return self._leave(
                    DriveOutcome(
                        LEFT_EARLY,
                        self.taken,
                        f"the tracker left its calibration after {self.taken} of {self._n} targets",
                    ),
                    now,
                )
            if self._last_taken_at is not None:
                self.state, self._deadline = RESULT, self._last_taken_at + self._result_wait_s
            return []
        if state == RESULT:
            if self._last_taken_at is None:
                self.state = WALK  # a target is up again: one was taken back
                return []
            if not says.calibrating:
                return self._leave(
                    DriveOutcome(
                        LEFT_EARLY,
                        self.taken,
                        "the tracker left its calibration before the fit was accepted",
                    ),
                    now,
                )
            if says.code is not None and says.code != self._ok:
                return self._discard(self._code_outcome(says.code), now)
            if says.code is None and now < self._deadline:
                return []
            return self._send("return", ACCEPTING, now)
        if state == ACCEPTING:
            if not says.calibrating:
                return self._leave(
                    DriveOutcome(
                        FIT, self.taken, f"{self.taken} of {self._n} targets taken, fit accepted"
                    ),
                    now,
                )
            if says.code is not None and says.code != self._ok:
                return self._discard(self._code_outcome(says.code), now)
            return self._again(
                now, "did not leave its calibration when the fit was accepted", REFUSED
            )
        if state == DISCARDING:
            if not says.calibrating:
                after = self._after_discard
                if after is None:
                    self._clear_targets()
                    return self._open_camera(says, now)
                return self._leave(after, now)
            return self._again(now, "did not leave its calibration when it was abandoned", REFUSED)
        if state == CAMERA:
            if says.calibrating:
                self._begin_walk()  # started at the tracker itself
            elif not self._camera_ready:
                return self._camera_key(says, now)
            return []
        if state == LEAVING:
            if now < self._deadline:
                return []
            self._tries += 1
            self._deadline = now + self._follow_s
            # ESC was not followed: the API ends the setup.
            return [EXIT] if self._tries > TRIES else ["escape"]
        return []

    # ------------------------------------------------------------------

    def _open_camera(self, says: TrackerSays, now: float) -> list[str]:
        self.state = CAMERA
        self._camera_tries = 0
        self._camera_ready = False
        self._camera_due = now
        return self._camera_key(says, now)

    def image_arrived(self) -> None:
        """An actual image is conclusive even if the mode read lags it."""
        if self.state == CAMERA:
            self._camera_ready = True

    def _camera_key(self, says: TrackerSays, now: float) -> list[str]:
        # ENTER toggles the image. Never send a blind second one: wait for
        # EL_SETUP_MENU_MODE (3), and stop as soon as EL_IMAGE_MODE (2) arrives.
        if says.mode == 2:
            self._camera_ready = True
            return []
        if says.mode != 3 or now < self._camera_due or self._camera_tries >= 3:
            return []
        self._camera_tries += 1
        self._camera_due = now + 0.45
        return ["return"]

    def _begin_walk(self) -> None:
        # The targets are not cleared here: the tracker shows its first one
        # as it enters, before this side has seen the mode change.
        self.state = WALK

    def _clear_targets(self) -> None:
        self.positions, self.current, self._last_taken_at = [], None, None
        self._asked_at = None
        self._taken = set()
        self._accepted, self._newly_accepted, self._previous = set(), [], None
        self._newly_asked = []
        self.walks += 1

    def _send(self, key: str, state: str, now: float) -> list[str]:
        if state == ENTERING:
            self._clear_targets()
        self.state, self._key = state, key
        self._deadline, self._tries = now + self._follow_s, 1
        return [key]

    def _again(self, now: float, what: str, kind: str) -> list[str]:
        """The tracker has not followed the key yet: wait, send it again,
        and after TRIES give up with ``what``."""
        if now < self._deadline:
            return []
        if self._tries < TRIES:
            self._tries += 1
            self._deadline = now + self._follow_s
            return [self._key]
        waited = self._follow_s * TRIES
        return self._leave(
            DriveOutcome(kind, self.taken, f"the tracker {what} ({waited:g} s, {TRIES} tries)"),
            now,
            force=True,
        )

    def _discard(self, after: DriveOutcome | None, now: float) -> list[str]:
        self._after_discard = after
        return self._send("escape", DISCARDING, now)

    def _leave(self, outcome: DriveOutcome, now: float, *, force: bool = False) -> list[str]:
        self.outcome = outcome
        self.state = LEAVING
        self._tries, self._deadline = 1, now + self._follow_s
        if force:
            # It is not following keys: straight to the API.
            self._tries = TRIES + 1
            return [EXIT]
        return ["escape"]

    def finished(self) -> None:
        """``doTrackerSetup()`` has returned."""
        if self.outcome is None:
            self.outcome = DriveOutcome(
                LEFT_EARLY,
                self.taken,
                f"the tracker's setup closed after {self.taken} of {self._n} targets, "
                "before the calibration was done",
            )
        self.state = DONE

    def _abandoned_note(self) -> str:
        if self.state == WALK and self.current is not None:
            return f"abandoned at target {self.current + 1} of {self._n}"
        return f"abandoned after {self.taken} of {self._n} targets, before the fit was accepted"

    def _code_outcome(self, code: int) -> DriveOutcome:
        if code == self._abort:
            return DriveOutcome(
                ABANDONED, self.taken, f"aborted at the tracker (result code {code})"
            )
        return DriveOutcome(
            HOST_FAILURE,
            self.taken,
            f"the tracker reports the calibration failed (result code {code})",
        )

    # ------------------------------------------------------------------
    # What the experimenter is told
    # ------------------------------------------------------------------

    def progress(self) -> tuple[str, str]:
        """The (stage, detail) of where the calibration is, in the words
        every tracker's walk uses (session/procedure_guide.py)."""
        state = self.state
        if state == CAMERA:
            return (
                "camera image",
                "press Resume or SPACE to calibrate, Pause or ESC to leave without calibrating",
            )
        if state in (WALK, RESULT) and (self.current is not None or self.positions):
            shown = self.current + 1 if self.current is not None else len(self.positions)
            if state == RESULT:
                return ("calibrating", f"target {shown} of {self._n} · fitting")
            if self._advance == "auto":
                return (
                    "calibrating",
                    f"target {shown} of {self._n} · the tracker takes each fixation; "
                    "Resume or SPACE takes this one by hand",
                )
            if self.untaken:
                return (
                    "calibrating",
                    f"target {shown} of {self._n} · not taken: the tracker takes a target "
                    "only while it sees a steady eye. Check the eye (Camera), then Resume",
                )
            return ("calibrating", f"target {shown} of {self._n}")
        if state == ACCEPTING:
            return ("accepting the fit", "")
        if state in (DISCARDING, LEAVING, DONE):
            return ("finishing the calibration", "")
        return ("calibrating", "starting")
