"""The sound that goes with trial feedback.

``TrialFeedback`` (task/phases/simple.py) recolours the fixation point and
emits ``FEEDBACK`` on the flip that showed it. It does not beep, because a
phase touches nothing but the trial context — no hardware, no window — and a
sound card is hardware. So the beep is a bus subscriber, wired by the session
builder the way the sync lines and the tracker messages are: the phase says
what happened, the session decides what the rig does about it.

Two tones, generated rather than shipped: a high one for a good trial and a
low one for a bad one, the same pair the EyeLink calibration screen uses for
"done" and "error", so a subject who has heard one set has heard the other.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from alhazen.core.clock import Clock
from alhazen.core.events import Event

log = logging.getLogger(__name__)

SUCCESS_TONE_HZ = 1200.0
FAILURE_TONE_HZ = 400.0
BEEP_SECONDS = 0.1

# What FEEDBACK_TONE's time is: the session clock just before play() was
# called. Software only. The sound card's buffer and output latency come
# after it and are not measured, so it is not the acoustic onset.
TONE_ONSET_SOFTWARE = "software_request"


class FeedbackSounder:
    """Plays the feedback tone for every ``FEEDBACK`` event.

    On a psychopy display the two sounds are built once, up front, so the
    first trial's beep does not pay the cost of constructing one inside the
    frame loop. Audio that fails is logged once and then silent: a beep is a
    convenience, not data, and a rig with no working audio device still runs
    the session. ``played`` keeps what was asked for, which is what a
    simulated session and the tests can see.

    With a ``clock`` and an ``emit`` (the session's bus), every tone that was
    actually asked of the sound backend is followed by a ``FEEDBACK_TONE``
    event stamped with the session clock just before ``play()`` was called.
    Its payload says what that time is (``onset: "software_request"``) and
    carries ``t_requested``, ``t_returned`` (after ``play()`` came back) and
    ``t_feedback`` (the FEEDBACK flip it answers). None of these is when the
    sound was heard.
    """

    def __init__(
        self,
        display: Any,
        clock: Clock | None = None,
        emit: Callable[[Event], None] | None = None,
    ) -> None:
        self._display = display
        self._clock = clock
        self._emit = emit
        self._sounds: dict[float, Any] = {}
        self._audio_failed = False
        self.played: list[bool] = []
        if getattr(display, "kind", None) == "psychopy":
            for tone in (SUCCESS_TONE_HZ, FAILURE_TONE_HZ):
                self._sound(tone)

    def __call__(self, event: Event) -> None:
        if event.name != "FEEDBACK":
            return
        success = bool(event.payload.get("success"))
        self.played.append(success)
        if getattr(self._display, "kind", None) != "psychopy":
            return
        sound = self._sound(SUCCESS_TONE_HZ if success else FAILURE_TONE_HZ)
        if sound is None:
            return
        requested = self._clock.now() if self._clock is not None else None
        try:
            sound.play()
        except Exception as e:  # the audio backend's own exception types vary
            self._audio_failed = True
            log.warning("feedback tone could not be played; no further beeps this session: %s", e)
            return
        if requested is None or self._emit is None or self._clock is None:
            return
        self._emit(
            Event(
                "FEEDBACK_TONE",
                t=requested,
                trial_index=event.trial_index,
                payload={
                    "success": success,
                    "onset": TONE_ONSET_SOFTWARE,
                    "t_requested": requested,
                    "t_returned": self._clock.now(),
                    "t_feedback": event.t,
                },
            )
        )

    def _sound(self, tone_hz: float) -> Any:
        if self._audio_failed:
            return None
        if tone_hz not in self._sounds:
            try:
                from psychopy import sound

                self._sounds[tone_hz] = sound.Sound(tone_hz, secs=BEEP_SECONDS)
            except Exception as e:
                self._audio_failed = True
                log.warning(
                    "feedback tones are off: psychopy's sound backend could not build one "
                    "(%s). The session runs without them.",
                    e,
                )
                return None
        return self._sounds[tone_hz]
