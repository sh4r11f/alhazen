"""Whose left and right: the camera's or the subject's, on a TRACKPixx3.

Two vocabularies name the same two eyes:

- **camera eye**: VPixx's ``left`` and ``right``, the side of the camera
  image the eye is on. The device's per-eye arrays, its ``eyeToVerify`` bits
  and the recording's ``Left ...`` / ``Right ...`` columns use it.
- **subject eye**: the subject's own left and right.

Which is which is a fact about the rig, stated in its file as
``devices.eyetracker.camera_left_is``: ``subject_right`` when the eye on the
left of the camera image is the subject's right eye (a camera facing the
subject), ``subject_left`` when it is the subject's left eye (a camera that
sees a mirror image), and unset (None) when nobody has tested it.

This module is the one place the two are converted. Everything that turns a
subject eye into a camera eye or back calls it, and no other code swaps eyes.
Pure functions; nothing here touches a device.
"""

from __future__ import annotations

from typing import Literal

CameraLeftIs = Literal["subject_right", "subject_left"]
CAMERA_LEFT_IS: tuple[str, ...] = ("subject_right", "subject_left")

# Which naming a record's ``left`` and ``right`` use.
SUBJECT_NAMING = "subject"
CAMERA_NAMING = "camera"

_OTHER = {"left": "right", "right": "left"}
_EYES = ("left", "right", "average")


def _checked(eye: str, camera_left_is: str | None) -> None:
    if eye not in _EYES:
        raise ValueError(f"unknown eye {eye!r}: expected left, right or average")
    if camera_left_is is not None and camera_left_is not in CAMERA_LEFT_IS:
        raise ValueError(
            f"unknown camera_left_is {camera_left_is!r}: expected "
            f"{' or '.join(CAMERA_LEFT_IS)}, or None when it is not known"
        )


def camera_eye_of(eye: str, camera_left_is: str | None) -> str:
    """The camera eye a rig's ``eye`` names.

    With ``camera_left_is`` set, ``eye`` is the subject's eye and this is the
    side of the camera image it is on. Unset, ``eye`` already names the
    camera's side and is returned as it is. ``average`` is both eyes in
    either naming.
    """
    _checked(eye, camera_left_is)
    if eye == "average" or camera_left_is != "subject_right":
        return eye
    return _OTHER[eye]


def subject_eye_of(camera_eye: str, camera_left_is: str | None) -> str | None:
    """The subject's eye on one side of the camera image, or None when the
    rig does not say (``camera_left_is`` unset). ``average`` is both eyes,
    whichever is which, so it is ``average`` even then."""
    _checked(camera_eye, camera_left_is)
    if camera_eye == "average":
        return camera_eye
    if camera_left_is is None:
        return None
    return _OTHER[camera_eye] if camera_left_is == "subject_right" else camera_eye


def eye_naming(camera_left_is: str | None) -> str:
    """Which naming a TRACKPixx3 record's ``left`` and ``right`` use: the
    subject's when the rig says which eye is which, the camera's otherwise."""
    return CAMERA_NAMING if camera_left_is is None else SUBJECT_NAMING


def shown_eye_of(camera_eye: str, camera_left_is: str | None) -> str:
    """The name a camera eye is shown and recorded under: the subject's eye
    when the rig says which is which, otherwise the camera's own."""
    return subject_eye_of(camera_eye, camera_left_is) or camera_eye


def eye_words(eye: str, camera_left_is: str | None) -> str:
    """A shown eye name as a text says it: ``left`` when it is the subject's,
    ``camera's left`` when it is only the side of the camera image."""
    if camera_left_is is None and eye in _OTHER:
        return f"camera's {eye}"
    return eye


def unknown_eyes_notice() -> str:
    """What an operator is told on a rig whose file does not say which eye is
    which. One sentence, the same in the log, check-rig and the live monitor."""
    return (
        "left and right on this rig are the sides of the TRACKPixx3's camera image; it is "
        "not known which is the subject's left eye. Run the cover test "
        "(scripts/trackpixx_eye_order.py --guided) and set eyetracker.camera_left_is"
    )


def set_eyes_line(eye: str, camera_left_is: str) -> str:
    """The set-up log line for a rig that says which eye is which: ``eye:
    right is the subject's right eye, the TRACKPixx3's Left channel
    (camera_left_is: subject_right)``."""
    camera = camera_eye_of(eye, camera_left_is)
    if eye == "average":
        return (
            f"eye: average is the mean of the subject's two eyes; the TRACKPixx3's Left "
            f"channel is the subject's {subject_eye_of('left', camera_left_is)} eye "
            f"(camera_left_is: {camera_left_is})"
        )
    return (
        f"eye: {eye} is the subject's {eye} eye, the TRACKPixx3's {camera.capitalize()} "
        f"channel (camera_left_is: {camera_left_is})"
    )
