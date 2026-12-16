"""ResultReader: what the EyeLink says of the calibration alhazen is running.

The tracker answers three questions while ``doTrackerSetup()`` blocks, and
this side asks them from pylink's own callbacks:

- ``getTrackerMode()``: 11 while it is in its calibration;
- ``getCalibrationResult()``: a numeric code for its last calibration,
  ``NO_REPLY`` (1000) while there is none;
- ``getCalibrationMessage()``: its text for it.

The code and the text are read each in its own ``try`` and kept apart, so
one that cannot be read does not lose the other. The tracker keeps ONE
result, so a code counts for this calibration only when it is new: it
differs from what the tracker held when the calibration began, or the
tracker said ``NO_REPLY`` in between.

**The code.** SR's reference gives ``eyelink_cal_result()`` as NO_REPLY
until the calibration is done, then 0 (success), 27 (ESC), -1 (failed) or 1
(poor). A code decides: 0 is a fit, anything else is not.

**No code.** An EyeLink 1000 CL 4.594 with PyLink 2.2.596 has been seen to
give NO_REPLY throughout and only the text (``calibration_result: 0`` after
a good fit), writing "NO Reply is disabled for function eyelink_cal_result"
into its EDF. Nothing is waited for or asked again: the calibration stands
on what alhazen saw it do (eyelink_drive.py), and the session's validation
measures it. The text is kept verbatim as evidence. It is read for one
thing only, and only in the direction that cannot pass a bad fit: a new
text of the form ``calibration_result: <n>`` with n other than 0 is taken
as the tracker reporting a failure. That form is from the rig, not from
SR's reference; a text of any other form decides nothing.

Interface: ``begin``, ``poll``, then ``code``, ``calibrating``, ``outcome``,
``text_failure``, ``confirms_fit``. No method raises: all of it runs inside pylink's loop,
with a subject at the screen.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from alhazen.devices.eyetracker.protocol import HostOutcome

log = logging.getLogger(__name__)

# pylink's result codes (EyeLink.getCalibrationResult) and the tracker's
# calibration mode (eyelink.h), for a pylink that does not name them:
# PyLink 2.2.596 exports neither NO_REPLY nor the mode.
OK_RESULT = 0
ABORT_RESULT = 27
NO_REPLY = 1000
EL_CALIBRATE_MODE = 11

_RESULT_TEXT = re.compile(r"^calibration_result:\s*(-?\d+)\s*$")


@dataclass(frozen=True)
class Reply:
    """One read of the tracker's result: the code and the text, each as it
    was read, with why when one could not be."""

    code: int | None
    message: str
    code_error: str = ""
    message_error: str = ""


def _why(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


class ResultReader:
    """See the module docstring."""

    def __init__(self, tracker: Any, pylink: Any) -> None:
        self._tracker = tracker
        self.ok_code = getattr(pylink, "OK_RESULT", OK_RESULT)
        self.abort_code = getattr(pylink, "ABORT_RESULT", ABORT_RESULT)
        self._no_reply = getattr(pylink, "NO_REPLY", NO_REPLY)
        self._calibrate_mode = getattr(pylink, "EL_CALIBRATE_MODE", EL_CALIBRATE_MODE)
        self.last: Reply | None = None
        self.mode_reported = False
        self.calibrating = False
        # The tracker's mode as last read (None: not read, or the read failed).
        self.mode: int | None = None
        self._before: Reply | None = None
        self._gap = False
        self._new: Reply | None = None
        self._new_text = False
        self._mode_error = ""

    def read(self) -> Reply:
        code: int | None = None
        message = code_error = message_error = ""
        try:
            code = int(self._tracker.getCalibrationResult())
        except Exception as e:  # noqa: BLE001 - a status read must not stop a calibration
            code_error = _why(e)
        try:
            text = self._tracker.getCalibrationMessage()
            message = "" if text is None else str(text).strip()
        except Exception as e:  # noqa: BLE001 - as above
            message_error = _why(e)
        return Reply(code, message, code_error, message_error)

    def begin(self) -> None:
        """A calibration starts: what the tracker holds now is not its."""
        self._before = self.last = self.read()
        self._gap = False
        self._new = None
        self._new_text = False
        log.info("EyeLink calibration starts; the tracker holds %s", self._raw(self.last))

    def poll(self) -> None:
        reply = self.read()
        if reply != self.last:
            log.info("EyeLink result now: %s", self._raw(reply))
        self.last = reply
        before = self._before
        if reply.message and (before is None or reply.message != before.message):
            self._new_text = True
        if reply.code is None:
            pass
        elif reply.code == self._no_reply:
            self._gap = True
        elif self._new is None and (
            self._gap
            or before is None
            or (reply.code, reply.message) != (before.code, before.message)
        ):
            # The first code for this calibration is its result: a later one
            # (the "aborted" of a failed fit being discarded) is not.
            self._new = reply
        self.poll_mode()

    def poll_mode(self) -> None:
        """The camera needs mode only, not two calibration-result reads per poll."""
        try:
            self.mode = int(self._tracker.getTrackerMode())
            self.calibrating = self.mode == self._calibrate_mode
            self.mode_reported = True
        except Exception as e:  # noqa: BLE001 - as above
            self.mode = None
            why = _why(e)
            if why != self._mode_error:
                self._mode_error = why
                log.warning("EyeLink mode not read (%s)", why)

    @property
    def code(self) -> int | None:
        """This calibration's result code, None while the tracker gave none."""
        return self._new.code if self._new is not None else None

    def text_failure(self) -> str | None:
        """The tracker's text, when it is new, of the form
        ``calibration_result: <n>`` and n is not 0; None otherwise."""
        if self._new is not None or not self._new_text or self.last is None:
            return None
        match = _RESULT_TEXT.match(self.last.message)
        if match is None or int(match.group(1)) == 0:
            return None
        return self.last.message

    def confirms_fit(self) -> bool:
        """The tracker says this calibration is good: its code for it is the
        success code, or it gives no code (NO_REPLY) and a new text
        ``calibration_result: 0``. Used only to count the last target as
        taken while the tracker is still in its calibration
        (eyelink_drive.py), never to pass a fit."""
        if self._new is not None:
            return self._new.code == self.ok_code
        last = self.last
        if last is None or not self._new_text or last.code != self._no_reply:
            return False
        match = _RESULT_TEXT.match(last.message)
        return match is not None and int(match.group(1)) == 0

    def outcome(self) -> HostOutcome:
        """The tracker's own account of this calibration, as evidence: its
        code when it gave one for it, else what it last said."""
        if self._new is not None:
            reply = self._new
            aborted = reply.code == self.abort_code
            return HostOutcome(
                ok=None if aborted else reply.code == self.ok_code,
                code=reply.code,
                message=reply.message,
                aborted=aborted,
                message_error=reply.message_error,
            )
        last = self.last
        if last is None:
            return HostOutcome(None, None, detail="the tracker was not read")
        no_reply = last.code == self._no_reply
        return HostOutcome(
            None,
            last.code,
            last.message if self._new_text or no_reply else "",
            no_reply=no_reply,
            text_only=no_reply and self._new_text,
            code_error=last.code_error,
            message_error=last.message_error,
            detail=(
                ""
                if no_reply or last.code is None
                else "held from before this calibration, so not counted"
            ),
        )

    def _raw(self, reply: Reply) -> str:
        if reply.code_error:
            code = f"code not read ({reply.code_error})"
        elif reply.code == self._no_reply:
            code = f"code {reply.code} (NO_REPLY)"
        else:
            code = f"code {reply.code}"
        if reply.message_error:
            text = f"text not read ({reply.message_error})"
        else:
            text = f"text {reply.message!r}"
        return f"{code}, {text}"
