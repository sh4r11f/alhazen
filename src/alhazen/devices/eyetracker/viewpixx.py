"""ViewPixxTracker: the VPixx TRACKPixx3 backend, via ``pypixxlib``.

Physical picture, and how it differs from the EyeLink sitting next to it in
this package: the TRACKPixx3 is a camera inside the VPixx display chassis
(a VIEWPixx/PROPixx driven by a DATAPixx3), not a separate machine. There is
no Host PC and no EDF. Samples land in the DATAPixx3's own fixed-size RAM
ring buffer, and the stimulus computer is what drains that buffer to disk —
so a session that only drains at the end loses its oldest samples once the
ring wraps. That is why :meth:`stop_trial` drains every trial.

Three facts about the device decide most of what follows:

- **Coordinates.** The TRACKPixx3 reports gaze in *centered* px (origin at
  the screen centre, y up) — the frame PsychoPy draws in, and NOT the frame
  a ``GazeSample`` carries (screen px, y down; see protocol.py). Every sample
  is converted once, here, exactly as MouseSimTracker does for the cursor.
- **Blinks.** A lost eye is reported as a coordinate of magnitude 9000 (or
  NaN), not as a dropped sample — the same shape of trap as the EyeLink's
  -32768, with the same consequence if it is read as a position.
- **Binocular.** The device always reports both eyes; a ``GazeSample``
  carries one. Which one is configuration (``eyetracker.eye``), not a guess
  made here. The device's ``left`` and ``right`` are the sides of its camera
  image (the camera eye), not the subject's eyes: the rig file says which
  is which (``eyetracker.camera_left_is``), ``eye`` is then the subject's
  eye, and it is converted to the camera eye in one place
  (eye_naming.py) for everything asked of the device or read from it. The
  gaze report, its raw vectors and the calibration arrays are right camera
  eye first (``NATIVE_EYE_ORDER``); the pupil sizes and centres are left
  camera eye first (``PUPIL_EYE_ORDER``).

And a fourth, learned on the rig: **the gaze report is a *calibrated* read.**
``TPxBestPolyGetEyePosition`` evaluates the device's calibration polynomial,
and with no calibration on the device it returns nothing usable — every
position NaN, every blink flag set — whether or not the camera sees an eye.
Read as "no eye", that is a misdiagnosis that cost an afternoon. So this
backend reads the *raw* eye vectors the same call hands back beside the
calibrated positions (pypixxlib's own wrapper throws them away), keeps the
device's calibration state, and can say which of the two is missing:
:meth:`ViewPixxTracker.gaze_status`. The device also keeps a calibration
across runs, so a session may start on one nobody in the room made; the
state is logged at :meth:`ViewPixxTracker.configure` for that reason.

What this backend writes into the run directory, in place of the EyeLink's
retrieved EDF:

- ``<base>_gaze.csv`` — the samples, in VPixx's own CSV format, written by
  the device library's own writer. alhazen does not re-encode it: the column
  layout is VPixx's to define, and a re-encoding that drifted from it would
  be wrong in a way no error could catch.
- ``<base>_gaze-messages.csv`` — every tracker message, stamped on *both*
  clocks. Nothing can be written into the TRACKPixx3's sample stream the way
  a message is written into an EDF, so the alignment the EDF carries
  internally is recorded beside the samples instead. A task event's row
  also says which trial it is in, its number among the session's events
  and the event's own time (``trial_index``, ``event_index``,
  ``event_time_s``: the flip's time for an event queued on a flip); the
  backend's own marks leave those three empty.

``pypixxlib`` is imported inside :meth:`connect`, never at module import: it
ships with VPixx's own Software Tools installer rather than PyPI, so
importing it eagerly would break ``import alhazen`` on every machine that is
not the rig.
"""

from __future__ import annotations

import contextlib
import csv
import ctypes
import io
import json
import logging
import math
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import numpy as np

from alhazen.config.models import (
    IRIS_SIZE_RANGE_PX,
    PUPIL_THRESHOLD_RANGE,
    EyeTrackerConfig,
    ir_refusal,
)
from alhazen.core.clock import Clock
from alhazen.core.commands import DEFAULT_KEYMAP, Command
from alhazen.devices.eyetracker.calibration_targets import CalibrationTargets, TargetPresenter
from alhazen.devices.eyetracker.camera_setup import (
    CameraContext,
    CameraOutcome,
    CameraRequest,
    Capability,
)
from alhazen.devices.eyetracker.data_quality import NativeSamples
from alhazen.devices.eyetracker.eye_naming import (
    CAMERA_LEFT_IS,
    camera_eye_of,
    eye_naming,
    eye_words,
    set_eyes_line,
    shown_eye_of,
    subject_eye_of,
    unknown_eyes_notice,
)
from alhazen.devices.eyetracker.guide import GUIDE_TITLE, calibration_guide
from alhazen.devices.eyetracker.procedures import (
    ABORT_KEY,
    ACCEPT_KEYS,
    NEW_PICTURE_KEY,
    REDO_KEY,
    SKIP_KEY,
)
from alhazen.devices.eyetracker.protocol import (
    AUTO,
    MANUAL,
    PAYS_AT_PRESS,
    PAYS_MEASURED,
    TIME_BASE_DEVICE_SAMPLE,
    TIME_BASE_READ,
    AcceptPays,
    CalibrationEye,
    CalibrationResult,
    CalibrationTarget,
    CameraEye,
    CameraFrame,
    CameraGrey,
    CommandSource,
    GazeSample,
    HostShape,
    ProgressHook,
    TargetAcceptedHook,
)
from alhazen.devices.eyetracker.settings import ReportedSettings
from alhazen.devices.eyetracker.trackpixx_camera import UNAVAILABLE as CAMERA_UNAVAILABLE
from alhazen.devices.eyetracker.trackpixx_camera import TrackPixxCamera
from alhazen.devices.eyetracker.trackpixx_clock import (
    FUTURE_TOLERANCE_S,
    RunningClockFit,
    SampleAgeLog,
)
from alhazen.devices.eyetracker.trackpixx_recording import ScheduleRecorder
from alhazen.devices.eyetracker.trackpixx_setup import (
    IRIS_GUIDANCE,
    LENS_MM,
    NO_REFLECTION,
    grey_levels,
    iris_suggestion,
    reflection_found,
    search_limits_in_use,
    search_limits_set,
    unset_species_notice,
)
from alhazen.devices.vpixx import HOST_DEVICE as HOST_DEVICE
from alhazen.devices.vpixx import LOCK_TIMEOUT_S as LINK_LOCK_TIMEOUT_S
from alhazen.devices.vpixx import VPIXX_ARCHIVE_DIR as VPIXX_ARCHIVE_DIR
from alhazen.devices.vpixx import VPIXX_ARCHIVE_PATTERN as VPIXX_ARCHIVE_PATTERN
from alhazen.devices.vpixx import DpxLink, dpx_link, pypixxlib_missing_message
from alhazen.devices.vpixx import dpx_fault as dpx_fault
from alhazen.devices.vpixx import vpixx_archive as vpixx_archive
from alhazen.display.backend import DisplayBackend
from alhazen.display.screen import Screen
from alhazen.errors import TrackerError

log = logging.getLogger(__name__)

# TPxSpecies(setter, mode) mode values. pypixxlib wraps the call without a
# docstring and VPixx documents no values for it; unverified on hardware.
_SPECIES_MODES = {"human": 0, "nhp": 1}
# TPxGetLens / TPxSetLens lens types (pypixxlib's TPxSetLens docstring).
_LENS_MM = LENS_MM

# The TRACKPixx3 parks a coordinate at this magnitude when it could not find
# the eye. VPixx's demos filter on the literal number rather than exposing a
# named constant, so it is named here instead.
TRACKING_LOST_PX = 9000.0
# The newest recorded frames kept in memory for native_samples(): two
# minutes at 2 kHz, five numbers each. Older ones are only in the file.
NATIVE_KEEP_FRAMES = 240_000
# Where a schedule frame holds each eye's gaze (trackpixx_recording.py
# CSV_HEADER): the device's time, then left x, y and right x, y.
_NATIVE_COLUMNS = (0, 1, 2, 4, 5)

# VPixx's own order for every per-eye array the TRACKPixx3 hands back — the
# gaze report and its raw eye vectors, the pupil sizes, the calibration's raw
# vectors and coefficients: the RIGHT eye's values first, then the LEFT eye's.
# This is the one place the backend knows it; every read that splits such an
# array by eye goes through split_by_eye() below.
#
# Until 2.2.1 the backend read the gaze report LEFT first, following
# pypixxlib's docstring for TRACKPixx3.getEyePosition ("screen_x_left_eye,
# screen_y_left_eye, screen_x_right_eye, screen_y_right_eye"). Everything else
# puts the right eye first — VPixx's other documentation, its own recording,
# and the device's own calibration:
#   - its calibration calls are documented right first: the raw vectors from
#     TPxGetEyePositionDuringCalib_returnsRaw are [x_right, y_right, x_left,
#     y_left], and TPxGetCalibCoeffs gives nine coefficients for the right
#     eye's x and nine for its y, then the left eye's — and this backend's
#     calibration plot has always read them that way;
#   - its recording writer (TPxSaveToCSV) files the gaze report's first pair
#     under "Right Screen X/Y": on the amodal-averaging pilot (sub-pilot,
#     2026-09-24, eyetracker.eye: left, so the first pair under the old
#     reading), the session's online gaze at each landing matches the file's
#     Right Screen X/Y to a median 0.049 deg over its 128 completed trials,
#     and its Left Screen X/Y only to 1.46 deg;
#   - on that pilot the calibration's first pair is also the one that fits
#     (worst target 0.49 deg, against 2.62 deg for the second), and the
#     session, reading the gaze report's first pair, validated at 0.21 deg.
# Three sources against one docstring, so the docstring is the one taken to be
# wrong. Since 2.2.1 the eye VPixx calls left is the one this backend calls
# left: a different camera channel from the one the same config tracked
# before.
#
# These names are VPixx's, and VPixx's left and right are the sides of the
# camera image ("these labels may not correspond to the left and right eyes
# from your participant's point of view", TRACKPixx3 Calibration
# Walkthrough). On a rig whose camera faces the subject, VPixx's left is the
# subject's RIGHT eye (the rig measurement of 3 December 2026, a tabletop
# TRACKPixx3 rig; docs/eye-tracker.md). The rig file says which it is
# (`eyetracker.camera_left_is`), and eye_naming.py converts.
NATIVE_EYE_ORDER: tuple[str, str] = ("right", "left")

# The camera-side arrays are the exception, read as pypixxlib documents them:
# ``TPxGetPupilSize`` is "(leftMajor, leftMinor, rightMajor, rightMinor)" and
# ``TPxGetPupilCoordinatesInPixels`` is "[leftX, leftY, rightX, rightY]".
# Until 3.17 both were read right eye first, by analogy with the arrays above
# and never measured. The rig measurement of 3 December 2026 confirms the
# documentation: with one eye closed at a time, the pupil left open is in the
# position this order gives it, the opposite position from the gaze report's.
# The names are VPixx's, the sides of the camera image, like the ones above.
# They decide which eye the calibration screen says the camera sees, and so
# which targets it accepts.
PUPIL_EYE_ORDER: tuple[str, str] = ("left", "right")

# How each CAMERA eye names the recording's own columns, written into every
# EYE_USED mark (eye_used_message) so that a run states its channel in the
# file's words. The file's Left and Right are VPixx's, the sides of the
# camera image, so the camera eye names its own columns; the rig's `eye` is
# converted to it first when the rig says `camera_left_is`. A mark with no
# `file:` word was written before 2.2.1, when `left` meant the file's Right
# columns (analysis/io/viewpixx.py reads both).
RECORDED_COLUMNS: dict[str, str] = {"left": "Left", "right": "Right", "average": "Left+Right"}
EYE_USED_PREFIX = "EYE_USED "
FILE_TOKEN = "file:"
# The mark every trial writes after EYE_USED: which of the subject's eyes each
# side of the file is, or that the rig does not say.
SUBJECT_EYES_PREFIX = "SUBJECT_EYES "
SUBJECT_EYES_UNKNOWN = "unknown"


def split_by_eye(
    values: Sequence[float],
    width: int,
    what: str,
    order: tuple[str, str] = NATIVE_EYE_ORDER,
) -> dict[str, list[float]]:
    """One per-eye array from the device, split into each eye's values.

    ``width`` is how many values each eye has: 2 for a gaze report, its raw
    eye vectors or the pupil sizes (x and y, or the major and minor
    semi-axis), 18 for the calibration coefficients (nine for x, nine for y).
    The array is in ``order``: NATIVE_EYE_ORDER, right eye first, unless the
    call is one of the camera-side ones (PUPIL_EYE_ORDER). ``what`` names it in
    the error a short one raises: an array missing an eye is a device or
    pypixxlib that does not answer the way this backend was built against,
    and guessing which eye is missing would be reading the wrong one.
    """
    expected = width * len(order)
    if len(values) < expected:
        raise TrackerError(
            f"TRACKPixx3 reported {len(values)} {what} values; expected {expected} "
            f"({width} per eye, {order[0]} eye first). Check the pypixxlib version on this rig."
        )
    return {
        eye: [float(value) for value in values[index * width : (index + 1) * width]]
        for index, eye in enumerate(order)
    }


# VPixx's ``eyeToVerify`` argument to its per-target calibration call
# (TPxGetEyePositionDuringCalib[_returnsRaw]): which eyes the device
# calibrates at a target, and retries on when their data at that target is
# invalid. Bit 0 is the left eye and bit 1 the right, in VPixx's own naming
# (its docstring, and the comment in its TPxCalibrationTesting.py example:
# "0 - ignore both eyes, 1 - calibrate left eye only, 2 - calibrate right eye
# only, 3 - calibrate both eyes"): the sides of the camera image. Keyed by
# the CAMERA eye; eyes_to_verify converts the rig's `eye` first.
# pypixxlib's TRACKPixx3 starts at 3, both.
EYES_TO_VERIFY: dict[str, int] = {"left": 1, "right": 2}
BOTH_EYES_TO_VERIFY = 3

# The mark a MONOCULAR run writes beside EYE_USED every trial: the one eye
# the device calibrated. Only a monocular run writes it, so a binocular run's
# message stream is what it always was. analysis/io/viewpixx.py reads it to
# refuse the other eye, whose samples are in the CSV but were never
# calibrated: positions from a fit nobody made.
CALIBRATED_EYE_PREFIX = "CALIBRATED_EYE "


def eyes_to_verify(cfg: EyeTrackerConfig) -> int:
    """The ``eyeToVerify`` mask a calibration hands the device: only the
    session's eye when the rig is monocular, both eyes otherwise. The mask's
    bits are camera eyes, so the rig's ``eye`` goes through
    ``camera_left_is`` first."""
    if cfg.monocular:
        return EYES_TO_VERIFY[camera_eye_of(cfg.eye, cfg.camera_left_is)]
    return BOTH_EYES_TO_VERIFY


def calibrated_eye_message(eye: str, camera_eye: str | None = None) -> str:
    """``CALIBRATED_EYE right file:Left``: the mark a monocular run writes
    every trial. ``eye`` is the rig's ``eye`` and ``camera_eye`` the side of
    the file that was calibrated (``eye`` itself when left out)."""
    side = eye if camera_eye is None else camera_eye
    if eye not in EYES_TO_VERIFY or side not in EYES_TO_VERIFY:
        raise TrackerError(f"a monocular run calibrates left or right, not {eye!r} ({side!r})")
    return f"{CALIBRATED_EYE_PREFIX}{eye} {FILE_TOKEN}{RECORDED_COLUMNS[side]}"


def parse_calibrated_eye(text: str) -> str:
    """The side of the file one CALIBRATED_EYE mark says was calibrated,
    ``left`` or ``right``.

    ``CALIBRATED_EYE <eye> file:<Left|Right>`` names the side in its
    ``file:`` word. The two-word form of earlier runs, ``CALIBRATED_EYE
    left``, named the file's side by its eye word. Raises ValueError, saying
    what is wrong, for a mark this backend could not have written.
    """
    parts = text.split()
    sides = {RECORDED_COLUMNS[name]: name for name in EYES_TO_VERIFY}
    if (
        len(parts) not in (2, 3)
        or parts[0] != CALIBRATED_EYE_PREFIX.strip()
        or parts[1] not in EYES_TO_VERIFY
    ):
        raise ValueError(f"{text!r} is not a 'CALIBRATED_EYE left|right [file:Left|Right]' mark")
    if len(parts) == 2:
        return parts[1]
    token = parts[2]
    if not token.startswith(FILE_TOKEN) or token[len(FILE_TOKEN) :] not in sides:
        raise ValueError(
            f"{text!r} does not end in one of "
            f"{', '.join(FILE_TOKEN + columns for columns in sides)}"
        )
    return sides[token[len(FILE_TOKEN) :]]


def subject_eyes_message(camera_left_is: str | None) -> str:
    """The mark every trial writes after EYE_USED: which of the subject's
    eyes each side of the file is — ``SUBJECT_EYES file:Left=right
    file:Right=left`` — or ``SUBJECT_EYES unknown`` when the rig file does
    not say (``camera_left_is`` unset)."""
    if camera_left_is is None:
        return f"{SUBJECT_EYES_PREFIX}{SUBJECT_EYES_UNKNOWN}"
    if camera_left_is not in CAMERA_LEFT_IS:
        raise TrackerError(
            f"unknown eyetracker.camera_left_is {camera_left_is!r} — expected "
            f"{' or '.join(CAMERA_LEFT_IS)}"
        )
    return SUBJECT_EYES_PREFIX + " ".join(
        f"{FILE_TOKEN}{RECORDED_COLUMNS[side]}={subject_eye_of(side, camera_left_is)}"
        for side in ("left", "right")
    )


def parse_subject_eyes(text: str) -> str | None:
    """The ``camera_left_is`` one SUBJECT_EYES mark states, or None for
    ``SUBJECT_EYES unknown``. Raises ValueError, saying what is wrong, for a
    mark this backend could not have written."""
    for stated in (None, *CAMERA_LEFT_IS):
        if text.strip() == subject_eyes_message(stated):
            return stated
    raise ValueError(
        f"{text!r} is not one of "
        + ", ".join(repr(subject_eyes_message(stated)) for stated in (None, *CAMERA_LEFT_IS))
    )


def eye_used_message(eye: str, camera_eye: str | None = None) -> str:
    """The mark every trial opens with: the rig's ``eye``, and the
    recording's columns actually read, in the file's own words —
    ``EYE_USED left file:Left``, or ``EYE_USED right file:Left`` on a rig
    whose ``camera_left_is`` is ``subject_right``.

    ``camera_eye`` is the camera eye read (``eye`` itself when left out).
    The eye alone would say what the config said, and what the config means
    depends on the version and on the rig file. Naming the file's columns
    makes a run self-describing; the eye word stays second so that a parser
    taking ``split()[1]`` still reads it.
    """
    side = eye if camera_eye is None else camera_eye
    if eye not in RECORDED_COLUMNS or side not in RECORDED_COLUMNS:
        raise TrackerError(f"unknown eyetracker.eye {eye!r} — expected left, right or average")
    return f"{EYE_USED_PREFIX}{eye} {FILE_TOKEN}{RECORDED_COLUMNS[side]}"


def parse_eye_used(text: str) -> tuple[str, str | None]:
    """(eye, the file side it names) from one EYE_USED mark.

    The side is a reader's eye name — ``left``, ``right`` or ``average`` for
    the file's Left, Right or both columns — taken from the mark's ``file:``
    word, and None for a mark without one, which was written before 2.2.1.
    Raises ValueError, saying what is wrong, for a mark this backend could
    not have written; the caller knows which file it came from and says so.
    """
    parts = text.split()
    if len(parts) < 2 or parts[0] != EYE_USED_PREFIX.strip():
        raise ValueError(f"{text!r} is not an 'EYE_USED <eye> [file:<columns>]' mark")
    eye = parts[1]
    if eye not in RECORDED_COLUMNS:
        raise ValueError(f"{text!r} names no eye this backend records ({eye!r})")
    if len(parts) == 2:
        return eye, None
    sides = {columns: name for name, columns in RECORDED_COLUMNS.items()}
    token = parts[2]
    if len(parts) > 3 or not token.startswith(FILE_TOKEN) or token[len(FILE_TOKEN) :] not in sides:
        raise ValueError(
            f"{text!r} does not end in one of "
            f"{', '.join(FILE_TOKEN + columns for columns in sides)}"
        )
    return eye, sides[token[len(FILE_TOKEN) :]]


# The keys the calibration walk reads are the procedures' (procedures.py):
# the same three roles the EyeLink's own calibration screen uses, and the
# same three the validation walk uses, so an experimenter learns one set.

# The session's pause key (core/commands.py), honoured inside the walk too.
# An experimenter who wants the pause menu mid-calibration presses the key
# that means "pause" everywhere else in the session. The walk then stops
# exactly as ESC stops it and hands back to the pause menu, where C starts
# again from the first target. The previous calibration survives a stop at
# the guide only: the walk clears the device when it begins
# (_clear_device_calibration).
PAUSE_KEYS = tuple(key for key, command in DEFAULT_KEYMAP.items() if command is Command.PAUSE)
# Every key the walk answers to while a target is up.
WALK_KEYS = (*ACCEPT_KEYS, REDO_KEY, ABORT_KEY, SKIP_KEY, NEW_PICTURE_KEY, *PAUSE_KEYS)
# How the stop keys are named on screen: "P or ESC".
STOP_KEYS_LABEL = " or ".join([*(key.upper() for key in PAUSE_KEYS), "ESC"])
# The live monitor's commands during the walk (protocol.py
# set_command_source), as the keys that mean the same at the rig: Resume is
# SPACE, Back is BACKSPACE, Pause is the pause key (the walk stops), Skip
# target is S and New picture is N.
COMMAND_WALK_KEYS = {
    "resume": ACCEPT_KEYS[0],
    "back": REDO_KEY,
    "pause": PAUSE_KEYS[0],
    "skip_target": SKIP_KEY,
    "new_picture": NEW_PICTURE_KEY,
}


def command_keys(source: CommandSource | None, key_list: Sequence[str]) -> list[str] | None:
    """The live monitor's commands for a wait that answers ``key_list``, as
    those keys; None when there are none (or no source). A command whose key
    this wait does not answer (Back at the guide) is not taken: it waits in
    the source for a read that does."""
    if source is None:
        return None
    accepted = [name for name, key in COMMAND_WALK_KEYS.items() if key in key_list]
    keys = [COMMAND_WALK_KEYS[name] for name in source(accepted) if name in COMMAND_WALK_KEYS]
    return keys or None


# The walk's keys on the guide screen, in the experimenter's words.
GUIDE_KEYS = (
    ("SPACE", "accept this target (refused while no eye is in the image)"),
    ("BACKSPACE", "go back one target"),
    ("S", "skip this target, unpaid; it comes back after the others"),
    ("N", "another picture on this target (picture targets)"),
    (
        STOP_KEYS_LABEL,
        "stop and go back to the pause menu — here the previous calibration is kept; "
        "once the first target is up it has been cleared",
    ),
)

# Auto advance: a target is accepted once the camera has seen the eye
# without a gap for the rig's calibration_auto_fixation_ms after the settle
# time. "Eye found" is the closest thing the device offers to "fixating"
# before a calibration exists — the gaze report is the lost sentinel until
# then — and the device's own per-target call then waits for the fixation
# itself.


# The calibration walk's fixation check (eyetracker.calibration_fixation_check).
# How much of the raw eye vector's recent past has to be steady before a
# target is sampled, and how long a SPACE pressed too early waits for that
# before it is dropped and has to be pressed again.
FIXATION_WINDOW_S = 0.3
FIXATION_WAIT_S = 2.0


class FixationGate:
    """Is the eye resting on the calibration target? The walk asks before it
    hands a target to the device.

    VPixx's per-target call fits whatever the eye is doing when it is made.
    Their own code never makes it at target onset: the documentation says no
    sooner than about 500 ms after, their Python demo waits 950 ms, and the
    TrackPixxToolbox shrinks the target for 500 ms first. This is that wait,
    plus a check the eye has stopped moving, from the device's raw eye
    vectors (pupil centre to corneal reflection) read once per refresh of
    the walk:

    - nothing counts before ``settle_s`` after the target appeared;
    - every read of the last ``FIXATION_WINDOW_S`` must have the eye in the
      camera image and measured;
    - and the vectors of that window must lie within ``tolerance_deg`` of
      their mean. The raw vector has no documented scale, so the gate learns
      one from the walk itself: each sampled target gives a raw vector for a
      known screen position, and two of them give pixels per raw unit. Until
      then (the first target or two) steadiness cannot be put in degrees and
      only the first two conditions apply.

    A device that never reports a raw vector for an eye whose pupil it sees
    cannot be checked this way; the gate then falls back to the wait alone,
    and says so once (``unverifiable``).
    """

    def __init__(self, eye: str, settle_s: float, tolerance_deg: float, screen: Screen) -> None:
        self._eyes = ("left", "right") if eye == "average" else (eye,)
        self._settle_s = settle_s
        self._tolerance_deg = tolerance_deg
        self._screen = screen
        self._shown_at = 0.0
        # (time, eye in the camera image, {eye: raw vector or None})
        self._reads: list[tuple[float, bool, dict[str, tuple[float, float] | None]]] = []
        self._sampled: list[tuple[tuple[float, float], dict[str, tuple[float, float]]]] = []
        self._raw_seen = False
        self.unverifiable = False

    def new_target(self, shown_at: float) -> None:
        self._shown_at = shown_at
        self._reads.clear()

    def _vectors(self, raw: Sequence[float] | None) -> dict[str, tuple[float, float] | None]:
        if raw is None:
            return dict.fromkeys(self._eyes)
        by_eye = split_by_eye(raw, 2, "raw eye vector")
        return {
            eye: (by_eye[eye][0], by_eye[eye][1]) if raw_eye_measured(*by_eye[eye]) else None
            for eye in self._eyes
        }

    def add(self, now: float, in_view: bool, raw: Sequence[float] | None) -> None:
        """One refresh's look at the eye: is it in the camera image, and the
        device's raw vectors (None when they could not be read)."""
        vectors = self._vectors(raw)
        if all(vector is not None for vector in vectors.values()):
            self._raw_seen = True
        self._reads.append((now, in_view, vectors))
        # Keep the window, and one read from before it so the window is
        # known to be covered from its start.
        cutoff = now - FIXATION_WINDOW_S
        while len(self._reads) > 1 and self._reads[1][0] <= cutoff:
            self._reads.pop(0)

    def learn(self, target: tuple[float, float], raw: Sequence[float] | None) -> None:
        """A target the device just sampled, with the raw vectors it measured
        there: what later targets' steadiness is scaled by."""
        vectors = {eye: v for eye, v in self._vectors(raw).items() if v is not None}
        # A target sampled again (BACKSPACE) replaces its earlier reading:
        # the one the experimenter threw away must not set the scale.
        self._sampled = [entry for entry in self._sampled if entry[0] != target]
        if vectors:
            self._sampled.append((target, vectors))

    def _px_per_raw(self, eye: str) -> float | None:
        ratios: list[float] = []
        points = [(target, vectors[eye]) for target, vectors in self._sampled if eye in vectors]
        for index, (target_a, raw_a) in enumerate(points):
            for target_b, raw_b in points[index + 1 :]:
                apart_px, apart_raw = math.dist(target_a, target_b), math.dist(raw_a, raw_b)
                if apart_px > 0.0 and apart_raw > 0.0:
                    ratios.append(apart_px / apart_raw)
        if not ratios:
            return None
        ratios.sort()
        return ratios[len(ratios) // 2]

    def spread_deg(self) -> float | None:
        """How far the raw vectors of the window stray from their mean, in
        degrees, for the worse eye; None while it cannot be said (no scale
        yet, or an unmeasured read)."""
        worst: float | None = None
        for eye in self._eyes:
            scale = self._px_per_raw(eye)
            points = [vectors[eye] for _, _, vectors in self._reads]
            if scale is None or not points:
                return None
            measured = [point for point in points if point is not None]
            if len(measured) != len(points):
                return None
            cx = sum(point[0] for point in measured) / len(measured)
            cy = sum(point[1] for point in measured) / len(measured)
            spread = max(math.dist((cx, cy), point) for point in measured)
            # A spread of raw vectors has no place on the screen, so this is
            # the centre scale under either visual-angle model.
            deg = spread * scale / self._screen.px_per_deg
            worst = deg if worst is None else max(worst, deg)
        return worst

    def held(self, now: float) -> bool:
        if now - self._shown_at < self._settle_s - 1e-9 or not self._reads:
            return False
        if now - self._reads[0][0] < FIXATION_WINDOW_S * 0.9:
            return False  # the window is not covered yet
        if not all(in_view for _, in_view, _ in self._reads):
            return False
        measured = all(v is not None for _, _, vectors in self._reads for v in vectors.values())
        if not measured:
            if self._raw_seen:
                return False
            # Pupils the whole window, and never one raw vector this walk.
            self.unverifiable = True
            return True
        spread = self.spread_deg()
        return spread is None or spread <= self._tolerance_deg


def auto_fixation_held(now: float, shown_at: float, steady_since: float | None, cfg: Any) -> bool:
    """Whether the automated routine accepts the target now: the eye has been
    on it without a gap for ``calibration_auto_fixation_ms``, counted from no
    earlier than ``calibration_auto_settle_ms`` after the target appeared (the
    saccade to it)."""
    if steady_since is None:
        return False
    start = max(steady_since, shown_at + cfg.calibration_auto_settle_ms / 1000.0)
    # The tolerance is for clock times that are sums of refresh periods.
    return now - start >= cfg.calibration_auto_fixation_ms / 1000.0 - 1e-9


# The camera image on the live monitor is capped to this many px on its longer
# side. The full frame is over a megapixel; the live monitor polls twice a
# second through a one-slot queue and a JSON long-poll, and a pupil can be
# judged at a quarter of the resolution.
CAMERA_MAX_PX = 320

# libdpx addresses one device at a time (``DPxSelectDevice``). The TRACKPixx3's
# registers — overlay, wake/sleep, LED, the sample ring buffer, the gaze
# polynomial — live on the DATAPixx3 that hosts the camera, so that is the
# device every call in this backend must find selected. HOST_DEVICE and
# dpx_fault live in devices/vpixx.py, with the link this backend shares with
# the DATAPixx3 reward gate and sync lines; both are imported above and
# remain importable from here.

_OPEN_FAILED = (
    "TRACKPixx3 could not be opened: {reason}. Check that the DATAPixx3 is powered "
    "and connected, that no other VPixx application holds the device, or use "
    "eyetracker backend 'mouse_sim'."
)

# What pypixxlib prints, verbatim, from setUpDataRecording() and
# saveBufferedData(). Both methods work regardless — each goes on to
# TPxSetBuff / TPxEnableFreeRun / TPxSaveToCSV — but the line reads as an
# error to anyone watching the terminal, and stopped an operator cold on the
# rig. It is captured and logged as what it is.
VENDOR_CHATTER = ("Recording data is not yet directly implemented in the TRACKPixx3",)


def pypixxlib_missing(directory: Path = VPIXX_ARCHIVE_DIR) -> TrackerError:
    """The error for pypixxlib failing to import, with commands that install it.

    The message is devices/vpixx.py's, shared with the reward gate and the
    sync lines; the tracker adds its development stand-in.
    """
    return TrackerError(
        pypixxlib_missing_message(directory)
        + " Or use eyetracker backend 'mouse_sim' for development."
    )


T = TypeVar("T")


def quietly(call: Callable[[], T]) -> T:
    """Run one pypixxlib call with its stdout captured.

    The library's known chatter goes to the debug log; anything *else* it
    printed is logged at INFO with a prefix, so a message nobody has seen
    before is not hidden — captured, not suppressed. ``redirect_stdout`` is
    process-wide, which is safe here because every call it wraps runs under
    the device lock and nothing else in a session prints.
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        result = call()
    for line in buffer.getvalue().splitlines():
        if any(line.startswith(known) for known in VENDOR_CHATTER):
            log.debug("pypixxlib printed its usual note (expected, harmless): %s", line)
        elif line.strip():
            log.info("pypixxlib printed: %s", line)
    return result


@dataclass(frozen=True)
class DeviceGaze:
    """One gaze report from the device: both eyes, both forms.

    ``screen`` is the *calibrated* position — four values in VPixx's own
    order, right eye first (NATIVE_EYE_ORDER): ``[x_right, y_right, x_left,
    y_left]`` in centered px, from the device's calibration polynomial; NaN
    or the lost sentinel when there is no calibration or no eye. ``raw`` is
    the uncalibrated eye vector the camera measured, in the same order: a
    number whenever the camera has an eye, calibration or not. Reading both
    is what lets "no calibration" be told from "no eye". Split by eye only
    through split_by_eye().

    ``device_t`` is the device's own time for this report, in seconds: the
    timestamp ``TPxBestPolyGetEyePosition`` returns with the position, or,
    where the call returns none, ``DPxGetTime`` from the register refresh the
    report was read through; None where the library gives neither. It stays
    where it was when the device did not answer, which is half of what tells
    a new report from the old one handed back again (same_report); it is not
    part of what the report measured.

    ``sample_t`` is the first of those alone: the timestamp the gaze call
    returned for the position, None when it returned none. It is the
    sample's time on the device's clock, which ``device_t`` is not when it
    fell back to the refresh. ``refresh_t`` is the device's clock as that
    refresh latched it, and ``refresh_before`` and ``refresh_after`` are the
    session clock read just before and just after the refresh: one pair for
    the running clock fit (trackpixx_clock.py). All four are None from a
    read made without a clock or from a library without ``DPxGetTime``.
    """

    screen: tuple[float, float, float, float]
    raw: tuple[float, float, float, float]
    device_t: float | None = field(default=None, compare=False)
    sample_t: float | None = field(default=None, compare=False)
    refresh_t: float | None = field(default=None, compare=False)
    refresh_before: float | None = field(default=None, compare=False)
    refresh_after: float | None = field(default=None, compare=False)


def same_report(a: DeviceGaze, b: DeviceGaze) -> bool:
    """Whether two reads returned one device report: the device did not
    deliver new data between them.

    A report is new only when both its time and its values moved on.

    The time alone does not say so. It is the device's clock, and it moves
    with every register refresh the device answers, whether or not the
    camera measured the eye again: a device that is alive on USB while its
    tracking has stopped (a stalled camera, a paused tracker) hands back the
    old position with a new time on every read. So the eight values are
    compared too (a NaN equal to a NaN): a camera that is sampling does not
    repeat an eye vector to the last bit read after read, and "no eye" twice
    is nothing measured twice. And a time that stood still is a refresh the
    device did not answer (a stalled or dead link), whatever is in the
    buffers. Without a time on both, the values alone say.
    """
    if a.device_t is not None and b.device_t is not None and a.device_t == b.device_t:
        return True
    return all(
        x == y or (math.isnan(x) and math.isnan(y))
        for x, y in zip((*a.screen, *a.raw), (*b.screen, *b.raw), strict=True)
    )


def _sample_time(returned: Any) -> float | None:
    """The gaze call's own timestamp when it returned one, else None."""
    if isinstance(returned, int | float) and not isinstance(returned, bool):
        stamp = float(returned)
        if math.isfinite(stamp) and stamp > 0:
            return stamp
    return None


def _device_time(returned: Any, refresh_t: float | None) -> float | None:
    """The gaze call's own timestamp when it returned one, else the time of
    the register refresh it read through."""
    stamp = _sample_time(returned)
    return refresh_t if stamp is None else stamp


def read_device_gaze(
    libdpx: Any, clock: Clock | None = None, *, refresh: bool = True
) -> DeviceGaze:
    """``TPxBestPolyGetEyePosition``, keeping both of its outputs.

    pypixxlib's ``TRACKPixx3.getEyePosition()`` makes this same call and
    returns only the calibrated array, discarding the raw one. Called with
    ``libdpx`` directly for the raw vectors; the ctypes buffers start at zero,
    so a call that writes nothing leaves zeros, which :func:`eye_in_raw`
    reads as "no measurement".

    The register cache is refreshed first (``DPxUpdateRegCache``), as VPixx's
    own gaze loops do before every read (their calibration demo's gaze
    follower, and ``Datapixx('RegWrRd')`` before ``GetEyePosition`` in
    MATLAB). The gaze call reads the device's registers through that cache;
    without the refresh it can hand back the position of the last refresh
    anyone made, which until 3.17 was the recording check's, every half
    dropout limit.

    The report's device time (DeviceGaze.device_t) is what the gaze call
    itself returns: pypixxlib documents it as "the timestamp from the
    tracker associated with the position", "the DATAPixx time of the samples
    in seconds" (``TPxBestPolyGetEyePosition``, ``TPxGetEyePosition``). A
    call that returns none (zero, or nothing a time can be) leaves the time
    of that same refresh (``DPxGetTime``, a cache read, no further USB
    transfer), and a library without that call leaves it None. Neither is
    documented to stand still while the camera is not sampling, which is why
    same_report does not go by the time alone.

    With ``clock`` the session clock is read on either side of the refresh,
    which is what makes the refresh's device time a pair for the running
    clock fit (DeviceGaze.refresh_before, refresh_after).

    ``refresh=False`` reads through the cache as it stands, for a caller
    that refreshed it itself in the same pass under the same lock hold or
    just before (the calibration walk, whose eye look refreshes it): the
    refresh's times are then None.
    """
    import ctypes

    packed = (ctypes.c_double * 4)(0.0, 0.0, 0.0, 0.0)
    raw = (ctypes.c_double * 4)(0.0, 0.0, 0.0, 0.0)
    before = after = None
    if refresh:
        before = clock.now() if clock is not None else None
        libdpx.DPxUpdateRegCache()
        after = clock.now() if clock is not None else None
    get_time = getattr(libdpx, "DPxGetTime", None)
    refresh_t = float(get_time()) if get_time is not None else None
    returned = libdpx.TPxBestPolyGetEyePosition(packed, raw)
    return DeviceGaze(
        screen=(float(packed[0]), float(packed[1]), float(packed[2]), float(packed[3])),
        raw=(float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])),
        device_t=_device_time(returned, refresh_t),
        sample_t=_sample_time(returned),
        refresh_t=refresh_t,
        refresh_before=before,
        refresh_after=after,
    )


def wake_tracker(libdpx: Any) -> None:
    """Bring the tracker up the way VPixx's own TRACKPixx3 demos do.

    Not ``TRACKPixx3.open()``. In pypixxlib 1.9.2 the constructor and
    ``open()`` both leave libdpx addressing the camera controller — a USB
    device of its own, part number 13328 — and ``open()`` then writes the
    overlay register, which is on the DATAPixx3. The write is out of range
    for the controller, so ``open()`` fails with DPX_ERR_SETREG16_ADDR_RANGE
    on a perfectly healthy rig, every time. VPixx's demos never call it: they
    DPxOpen, hide the overlay, wake the tracker and flush the register cache
    with the DATAPixx3 selected. The constructor has already done the open,
    so this puts the selection back and does the rest.
    """
    libdpx.DPxSelectDevice(HOST_DEVICE)
    libdpx.TPxHideOverlay()
    libdpx.DPxSetTPxAwake()
    libdpx.DPxUpdateRegCache()


def recording_problem(libdpx: Any, tracker: Any) -> str | None:
    """What is wrong with the device's recording, in words, or None while it
    still streams samples into the ring this backend drains.

    The per-target calibration call (``TPxGetEyePositionDuringCalib``) does
    two things VPixx's documentation does not mention: it switches free-run
    sampling OFF and re-points the ring at a 64 KB buffer at address 0, for
    its own use. After that, the class's read pointer names an address inside
    a ring that no longer exists, and ``TPxSaveToCSV`` from it never returns
    — the session hangs with it and Windows kills the process as "not
    responding" (observed on the rig, 2026-09-01). So every drain first asks
    whether the ring is still the one it was armed with — and the gaze
    reader asks the same thing mid-trial, as its dropout signal.

    One register round trip (``DPxUpdateRegCache``); the caller holds the
    device lock and checks libdpx's sticky error afterwards (dpx_fault).
    """
    libdpx.DPxUpdateRegCache()
    if not libdpx.TPxIsFreeRun():
        return "free-run sampling is off"
    base, armed_at = int(libdpx.TPxGetBuffBaseAddr()), int(tracker.buffer_base_addr)
    if base != armed_at:
        return f"its sample buffer moved (base {base:#x}, armed at {armed_at:#x})"
    return None


def recording_armed(libdpx: Any, tracker: Any) -> bool:
    """Is the device still streaming samples into the ring this backend
    drains? recording_problem() without the words."""
    return recording_problem(libdpx, tracker) is None


def arm_recording(
    libdpx: Any,
    tracker: Any,
    recorder: ScheduleRecorder | None = None,
    reason: str = "the ring was reconfigured",
) -> None:
    """Point the device's ring back at this backend's buffer and start it
    sampling into it again, with the read pointer at the ring's start.

    On the schedule path the recorder does it and notes the break in its
    record. On the legacy path, the same three steps ``setUpDataRecording``
    performs, minus the new file name. Either way samples keep appending to
    the CSV the session already has.
    """
    if recorder is not None:
        recorder.rearm(reason)
        return
    libdpx.TPxSetBuff(tracker.buffer_base_addr, tracker.buffer_size)
    tracker.last_read_addr = tracker.buffer_base_addr
    libdpx.TPxEnableFreeRun()
    libdpx.DPxUpdateRegCache()


def eyes_detected(libdpx: Any) -> tuple[bool, bool]:
    """(left, right), camera eyes: is the camera fitting a pupil on each
    side of its image right now?

    ``TPxGetPupilSize`` is the semi-axes of the ellipse fitted to each pupil,
    and all four are 0.0 when there is no eye in the image. The gaze report
    cannot say this before a calibration exists — it is the tracking-lost
    sentinel until then — so this is what the calibration screen shows the
    experimenter, who otherwise accepts every target blind.

    Read left camera eye first (PUPIL_EYE_ORDER), as pypixxlib documents
    this call and the rig measurement of 3 December 2026 confirms.
    """
    sizes = split_by_eye(libdpx.TPxGetPupilSize(), 2, "pupil size", PUPIL_EYE_ORDER)
    # Each eye's pair is (major, minor) semi-axis; a found pupil has a major axis.
    return sizes["left"][0] > 0.0, sizes["right"][0] > 0.0


# ASSUMED, not verified on hardware: ``TPxGetCRCoordinatesInPixels`` answers
# in the order of ``TPxGetPupilCoordinatesInPixels``, left camera eye first.
# pypixxlib documents both as "[leftX, leftY, rightX, rightY]"; only the
# pupil call has been measured on a rig. scripts/trackpixx_reflection_check.py
# is the bench check.
REFLECTION_EYE_ORDER: tuple[str, str] = PUPIL_EYE_ORDER
REFLECTION_CALL = "TPxGetCRCoordinatesInPixels"


def read_reflections(libdpx: Any) -> dict[str, tuple[float, float]] | None:
    """Each camera eye's corneal reflection centre, in camera px, from the
    register cache the caller refreshed; None when this pypixxlib has no
    ``TPxGetCRCoordinatesInPixels``. Split by REFLECTION_EYE_ORDER."""
    read = getattr(libdpx, REFLECTION_CALL, None)
    if read is None:
        return None
    centres = split_by_eye(read(), 2, "corneal reflection centre", REFLECTION_EYE_ORDER)
    return {eye: (centre[0], centre[1]) for eye, centre in centres.items()}


def reflections_found(libdpx: Any) -> tuple[bool, bool] | None:
    """(left, right), camera eyes: does the device report a corneal
    reflection on each side of its image? None when it cannot be read."""
    centres = read_reflections(libdpx)
    if centres is None:
        return None
    return reflection_found(*centres["left"]), reflection_found(*centres["right"])


def required_camera_eyes(eye: str, monocular: bool, camera_left_is: str | None) -> tuple[str, ...]:
    """The camera eyes a calibration walk REQUIRES a measurement from at
    every target: the session's eye, converted to the camera's side; both
    for ``eye: average``. A monocular rig names one eye (the rig config
    refuses ``average`` there), so it is only that eye. The other eye of a
    binocular rig is fitted and recorded, and never fails a calibration."""
    camera_eye = camera_eye_of(eye, camera_left_is)
    if camera_eye == "average":
        if monocular:
            raise TrackerError("a monocular rig calibrates left or right, not 'average'")
        return ("left", "right")
    return (camera_eye,)


def unmeasured_eyes(raw: Sequence[float], required: Sequence[str]) -> tuple[str, ...]:
    """The required camera eyes one calibration target's raw vectors hold no
    measurement for (``raw_eye_measured``). ``raw`` is what the per-target
    call returned, right camera eye first (NATIVE_EYE_ORDER)."""
    vectors = split_by_eye(raw, 2, "calibration raw vector")
    return tuple(eye for eye in required if not raw_eye_measured(*vectors[eye]))


def eyes_phrase(eyes: Sequence[str], camera_left_is: str | None) -> str:
    """Camera eyes as a text names them: ``left``, ``camera's right``,
    ``left and right``. Through ``shown_eye_of``, like every shown name."""
    shown = sorted(shown_eye_of(eye, camera_left_is) for eye in eyes)
    return " and ".join(eye_words(eye, camera_left_is) for eye in shown)


# How often auto advance samples one target again after the device returned
# no measurement for a required eye there, before the walk ends as failed.
AUTO_RESAMPLE_LIMIT = 3


def _eye_state(pupil: bool, reflection: bool) -> str:
    if not pupil:
        return "no eye"
    return "tracked" if reflection else NO_REFLECTION


def eye_status_text(
    left: bool,
    right: bool,
    only: str | None = None,
    *,
    camera_names: bool = False,
    reflections: tuple[bool, bool] | None = None,
) -> str:
    """The calibration screen's one line of feedback.

    ``left`` and ``right`` are in the names the line is to use: the
    subject's, or with ``camera_names`` the sides of the camera image, which
    the line then says ("camera's left"). ``only`` is the eye a monocular rig
    tracks, in the same names: then the line is about that eye alone, since
    the other is neither calibrated nor read.

    ``reflections`` is whether the device reports a corneal reflection for
    (left, right), in the same names; None when it was not read, and the
    line is then about pupils alone. An eye is *tracked* with a pupil and a
    reflection; a pupil without one is said as such, per eye.
    """
    whose = "camera's " if camera_names else ""
    left_cr, right_cr = reflections if reflections is not None else (True, True)
    if only is not None:
        seen, reflected = (left, left_cr) if only == "left" else (right, right_cr)
        if seen and not reflected:
            return f"eye: {whose}{only} {NO_REFLECTION} (monocular)"
        if seen:
            return f"eye: {whose}{only} tracked (monocular)"
        return (
            f"NO {(whose + only).upper()} EYE IN THE CAMERA IMAGE — check position, focus "
            "and LED (accept is refused)"
        )
    if (left and not left_cr) or (right and not right_cr):
        return (
            f"eyes: {whose}left {_eye_state(left, left_cr)}, "
            f"{whose}right {_eye_state(right, right_cr)}"
        )
    if left and right:
        return "eyes: both tracked"
    if left or right:
        return f"eyes: {whose}{'left' if left else 'right'} only"
    return "NO EYE IN THE CAMERA IMAGE — check position, focus and LED (accept is refused)"


def image_from_pointer(pointer: Any, height: int, width: int) -> np.ndarray:
    """Copy the device's camera image out of the C buffer libdpx hands back.

    ``TPxGetImagePtr`` returns a pointer to ``height * width`` bytes of 8-bit
    grey, row-major, top row first, and says nothing about how long the
    buffer stays valid — so the pixels are copied into an array of our own
    before the pointer goes out of scope. ctypes types the bytes as signed;
    the reinterpretation to unsigned is a view, not an arithmetic conversion,
    so a pixel value of 200 stays 200.
    """
    if not pointer:
        raise TrackerError("the TRACKPixx3 returned no camera image (null image pointer)")
    if height <= 0 or width <= 0:
        raise TrackerError(f"the TRACKPixx3 reported a {width}x{height} camera image")
    flat = np.ctypeslib.as_array(pointer, shape=(height * width,))
    return flat.view(np.uint8).reshape(height, width).copy()


def shrink_step(pixels: np.ndarray, max_px: int = CAMERA_MAX_PX) -> int:
    """The k of ``shrink_image``: how many camera px one px of the shrunk
    image stands for, along each side. 1 for an image that already fits."""
    longer = max(pixels.shape[:2])
    return max(1, math.ceil(longer / max_px))


def shrink_image(pixels: np.ndarray, max_px: int = CAMERA_MAX_PX) -> np.ndarray:
    """Every k-th pixel in each direction, so the longer side fits ``max_px``.

    Point sampling rather than averaging, on purpose: this is a camera image
    somebody judges a pupil edge and a corneal reflection from, and blurring
    it would smooth away exactly the thing they are looking for.
    """
    step = shrink_step(pixels, max_px)
    return np.ascontiguousarray(pixels[::step, ::step])


def camera_eyes(
    libdpx: Any,
    height: int,
    width: int,
    step: int,
    camera_left_is: str | None = None,
    reflections_of: Callable[[], dict[str, tuple[float, float]] | None] | None = None,
) -> tuple[tuple[CameraEye, ...] | None, dict[str, tuple[float, float]]]:
    """Where the device found each eye in its camera image: (eyes, outside).

    ``eyes`` is one ``CameraEye`` per eye the device is fitting a pupil in
    (``eyes_detected``, the same test the "eyes:" line uses, so the circles
    and that line cannot disagree), in the px of the image as ``shrink_image``
    hands it on: the device's camera px divided by ``step``. It is None when
    this pypixxlib has no call for the pupil's place in the image.

    ``outside`` is each found eye whose centre the device put off its own
    ``width`` x ``height`` image, with that centre in camera px. Such an eye
    gets no marker, and the caller says so: a circle drawn at a place the
    image does not have would be a circle on the wrong thing.

    Three device answers are combined, all read from the register cache the
    caller has just refreshed:

    - ``TPxGetPupilCoordinatesInPixels``: each pupil's centre. Taken to be in
      camera px from the image's top-left corner, x to the right and y down,
      the frame ``TPxGetImagePtr``'s image is in. VPixx's docstring does not
      say (it calls them screen coordinates, which they are not). This is
      NOT yet checked against an eye on the rig; docs/eye-tracker.md has the
      check, which is to look at whether the circle sits on the pupil.
    - ``TPxGetPupilSize``: which eyes have a pupil at all.
    - ``TPxGetIrisExpectedSize``: the diameter the device searches for, which
      is the circle's diameter. It is the setting the camera panel adjusts,
      so the circle shows what a change to it did.

    Both per-eye arrays are read left camera eye first (PUPIL_EYE_ORDER),
    as pypixxlib documents them. Each eye found is named, in ``CameraEye.eye``
    and in ``outside``, as the subject's eye when ``camera_left_is`` says
    which is which, and as the camera's side otherwise.
    """
    read_centres = getattr(libdpx, "TPxGetPupilCoordinatesInPixels", None)
    if read_centres is None:
        return None, {}
    # One read of the pupil sizes says which eyes have a pupil (the test
    # eyes_detected makes) and gives each fitted pupil's semi-axes.
    sizes = split_by_eye(libdpx.TPxGetPupilSize(), 2, "pupil size", PUPIL_EYE_ORDER)
    left, right = sizes["left"][0] > 0.0, sizes["right"][0] > 0.0
    centres = split_by_eye(read_centres(), 2, "pupil centre", PUPIL_EYE_ORDER)
    iris_px = float(libdpx.TPxGetIrisExpectedSize())
    # Each eye's corneal reflection, for the mark the panel draws on it:
    # carried and scaled like the iris circle. None: this library cannot say.
    # ``reflections_of`` is the caller's own read of them (one that does not
    # raise), in place of ``read_reflections``.
    reflections = read_reflections(libdpx) if reflections_of is None else reflections_of()
    eyes: list[CameraEye] = []
    outside: dict[str, tuple[float, float]] = {}
    for eye, found in (("left", left), ("right", right)):
        if not found:
            continue
        x, y = centres[eye]
        # Written so that a NaN centre fails it too: no comparison with NaN
        # is true.
        name = shown_eye_of(eye, camera_left_is)
        if not (0.0 <= x < width and 0.0 <= y < height):
            outside[name] = (x, y)
            continue
        glint = reflections[eye] if reflections is not None else None
        # A reflection the device puts off its own image gets no mark, like
        # a pupil centre there.
        marked = (
            glint is not None
            and reflection_found(*glint)
            and 0.0 <= glint[0] < width
            and 0.0 <= glint[1] < height
        )
        eyes.append(
            CameraEye(
                eye=name,
                x=x / step,
                y=y / step,
                iris_px=iris_px / step,
                reflection_x=glint[0] / step if glint is not None and marked else None,
                reflection_y=glint[1] / step if glint is not None and marked else None,
                pupil_semi_px=(sizes[eye][0] / step, sizes[eye][1] / step),
            )
        )
    return tuple(eyes), outside


def evaluate_calibration(
    x: float, y: float, cx: Sequence[float], cy: Sequence[float]
) -> tuple[float, float]:
    """The screen position a TRACKPixx3 calibration fit gives a raw eye vector.

    The device fits, per eye and per screen axis, a polynomial with nine terms
    in the raw vector (x, y):
    b0 + b1·x + b2·y + b3·x² + b4·y² + b5·x³ + b6·xy + b7·x²y + b8·x²y².
    The form and the term order are VPixx's own, from pypixxlib's
    examples/TPxUtils.py ``evaluate_bestpoly``, which their calibration example
    uses to plot a result. ``cx`` and ``cy`` are the nine coefficients of each
    axis.
    """
    terms = (1.0, x, y, x * x, y * y, x**3, x * y, x * x * y, x * x * y * y)
    return (
        sum(c * t for c, t in zip(cx, terms, strict=True)),
        sum(c * t for c, t in zip(cy, terms, strict=True)),
    )


def raw_eye_measured(x: float, y: float) -> bool:
    """Did the device measure this eye? Its raw vector buffers start at zero,
    so an exact (0, 0) or a non-finite value is "not measured"."""
    return math.isfinite(x) and math.isfinite(y) and not (x == 0.0 and y == 0.0)


def read_keys(event: Any, key_list: Sequence[str], wait_s: float) -> list[str] | None:
    """Keys from ``key_list`` pressed since the keyboard was last cleared,
    waiting up to ``wait_s`` for the first of them; None when none came.

    Deliberately not ``event.waitKeys``'s default, which empties PsychoPy's
    keyboard buffer every time it starts waiting. The calibration screens
    wait in short slices, and between two slices they read the eye status,
    flip, and tell the live monitor. A SPACE pressed during that work was thrown
    away when the next slice began, so an experimenter had to press again and
    again until a press happened to land inside a wait. The buffer is cleared
    on purpose instead, once, when the guide or a new target first appears.
    """
    return event.waitKeys(maxWait=wait_s, keyList=list(key_list), clearEvents=False)


def poll_keys(event: Any, key_list: Sequence[str]) -> list[str] | None:
    """Keys from ``key_list`` pressed since the last read, without waiting;
    None when none were. Like :func:`read_keys`, it leaves every other key in
    PsychoPy's buffer. Not ``read_keys(..., 0)``: PsychoPy's waitKeys checks
    its timer before it reads the keyboard, so with no time to wait it never
    reads it at all."""
    keys = event.getKeys(keyList=list(key_list))
    return [str(key) for key in keys] or None


# How old the newest gaze report may be before get_gaze() calls it "no
# verifiable position". A reader thread that has fallen this far behind is a
# stalled USB call, and a position from before the stall is not this frame's.
#
# The floor, since dropout detection: with a longer eyetracker.max_sample_gap_ms
# the cutoff follows the limit, GAZE_STALE_MARGIN_S past it. The tracker health
# check runs before get_gaze() in every frame (core/engine.py), so a stalled
# reader is then always called a dropout — a system fault, served again —
# before get_gaze() turns it into a missing position a fixation phase would
# blame on the subject as a broken fixation.
GAZE_STALE_S = 0.1
GAZE_STALE_MARGIN_S = 0.005
# How long a call on the session's thread waits for the device lock before
# it calls the device stuck. A normal hold is one USB call — 2 ms as a rule,
# 20-40 ms at worst on the rig — or one drain; a call that has not returned
# in two seconds is a USB transfer to a device that went away mid-call, and a
# plain wait behind it would hang the session with a window nobody can close.
LOCK_TIMEOUT_S = 2.0
# How long stop() waits for the gaze reader thread to finish its read and
# end. A read that has not returned by then is the same stuck USB transfer
# LOCK_TIMEOUT_S describes; the thread is abandoned, said at ERROR, and ends
# by itself if the read ever returns (GazeReader.stop).
READER_JOIN_S = 2.0
# The schedule recording's check at configure(): how long the device has to
# write this many frames into the ring (at 2 kHz, 10 ms), and how far the
# newest frame's timestamp may sit from the device's clock read just after.
RECORDING_PROBE_S = 1.0
RECORDING_PROBE_FRAMES = 4
RECORDING_PROBE_CLOCK_S = 1.0
GAZE_REPORT_SCHEMA_VERSION = 1
# Reads made at configure() to start the running clock fit.
CLOCK_PRIME_READS = 8
# How often the calibration walk rereads the eye status between keys (for
# the live monitor and auto advance; nothing of it is drawn).
STATUS_REFRESH_S = 0.1


class WalkLooks:
    """What a calibration walk's eye looks saw of each camera eye: how many
    looks there were, in how many each eye had a pupil, and in how many a
    pupil and a corneal reflection. Counted from the looks the walk makes
    for its eye line; nothing is read for it."""

    def __init__(self) -> None:
        self.n = 0
        self.reflection_read = False
        self._pupil = dict.fromkeys(PUPIL_EYE_ORDER, 0)
        self._both = dict.fromkeys(PUPIL_EYE_ORDER, 0)

    def add(self, eyes: tuple[bool, bool], glints: dict[str, bool] | None) -> None:
        """One look: ``eyes`` in PUPIL_EYE_ORDER, ``glints`` by camera eye
        (None when the reflection was not read)."""
        self.n += 1
        self.reflection_read = self.reflection_read or glints is not None
        for eye, found in zip(PUPIL_EYE_ORDER, eyes, strict=True):
            if found:
                self._pupil[eye] += 1
                if glints is not None and glints[eye]:
                    self._both[eye] += 1

    def pupil_fraction(self, eye: str) -> float | None:
        return self._pupil[eye] / self.n if self.n else None

    def reflection_fraction(self, eye: str) -> float | None:
        if not self.n or not self.reflection_read:
            return None
        return self._both[eye] / self.n


def _no_release() -> None:
    return None


def request_fine_timer() -> Callable[[], None]:
    """Ask Windows for 1 ms scheduler ticks; returns the call that gives them
    back. A no-op elsewhere, and on a Windows that refuses.

    Windows sleeps in 15.6 ms ticks unless asked otherwise, which turned the
    reader's 1 ms pause between reads into ~67 reads/s on the rig.
    """
    windll = getattr(ctypes_module(), "windll", None)
    if sys.platform != "win32" or windll is None:
        return _no_release
    winmm = windll.winmm
    if winmm.timeBeginPeriod(1) != 0:
        return _no_release

    def release() -> None:
        winmm.timeEndPeriod(1)

    return release


def ctypes_module() -> Any:
    import ctypes

    return ctypes


@dataclass(frozen=True)
class StampedReport:
    """One gaze report with its number and its time on the session clock.

    ``t`` is the sample's time and ``time_base`` what kind (protocol.py
    TIME_BASE_*): the device's timestamp mapped by the running clock fit, or
    ``read_t``, the session clock when the reader took the report. A report
    the device did not replace keeps its number; on device time it keeps its
    ``t`` too, while ``read_t`` moves on with every read.
    """

    report: DeviceGaze
    read_t: float
    seq: int
    t: float
    time_base: str


class GazeReader:
    """Reads the device's gaze report (a :class:`DeviceGaze`) on its own
    thread, so a frame never waits on USB.

    One ``TPxBestPolyGetEyePosition`` is a USB round trip: 2 ms as a rule,
    but 20-40 ms on one call in five on the rig (measured 2026-09-01), and a
    frame at 120 Hz is 8.3 ms. Read on the render thread, that tail dropped
    thirty frames in every trial. Read here, the render thread only copies
    the newest report, and a slow read costs staleness — a sample a frame or
    two old — rather than a dropped frame.

    ``lock`` serialises every call into libdpx across the session: the
    library keeps global state (its register cache, the selected device, the
    sticky error flag) and says nothing about threads. The reader holds it
    for one read at a time and sleeps between reads, so the render thread's
    own calls (messages, drains) get in promptly.

    A read that raises stops the thread, and the next ``latest()`` re-raises
    it on the caller's thread: a tracker that stops answering must abort
    loudly (invariant 6), not quietly report "no eye" for the rest of the
    session. During a trial the tracker health check sees it first
    (``fault``) and ends the trial as a dropout; ``restart()`` is how the next
    trial brings the reader back, if the device answers again.

    ``check`` is the reader's second job, for dropout detection: a question
    to the device about its *recording* — is it still sampling into the
    session's ring? — asked every ``check_every_s`` after a read, under the
    same lock, and kept with the time it was asked (``device_check``). The
    gaze report cannot answer that: the live position and the recorded
    samples are separate paths through the device, and the first carries on
    when the second stops. Asked here, off the render thread, because it is
    a USB round trip like the read itself.

    ``clock_fit`` is the running device-to-session clock fit. Given one, the
    reader feeds it the pair each read brings and stamps each new report
    with the device's own timestamp mapped through it (``latest_stamped``);
    ``ages`` counts how old each was and why any fell back to its read time.
    Without one every report is stamped when it was read.
    """

    def __init__(
        self,
        read: Callable[[], DeviceGaze],
        clock: Clock,
        lock: threading.Lock,
        interval_s: float = 0.004,
        check: Callable[[], str | None] | None = None,
        check_every_s: float = 0.05,
        read_fault: Callable[[], str | None] | None = None,
        clock_fit: RunningClockFit | None = None,
        ages: SampleAgeLog | None = None,
    ) -> None:
        self._read = read
        self._clock_fit = clock_fit
        self._ages = ages if ages is not None else SampleAgeLog()
        self._stamped: StampedReport | None = None
        self._warned_future = False
        self._clock = clock
        self._lock = lock
        self._interval = interval_s
        self._check = check
        self._check_every_s = check_every_s
        # Asked right after each read, in the same hold of the lock: what the
        # read left in libdpx's sticky error, if anything. Read there and
        # nowhere later, because the lock is shared with the DATAPixx3
        # reward gate and sync lines, whose next DPxSelectDevice clears any
        # error left unread (devices/vpixx.py). A fault found this way is
        # kept, as (what, when), until a fresh device answer replaces it
        # (note_check) or the reader is restarted.
        self._read_fault = read_fault
        self._gaze_fault: tuple[str, float] | None = None
        self._latest: tuple[DeviceGaze, float] | None = None
        # The newest report with its number: a counter that advances only
        # when the device returned new data (same_report).
        # The read time above is new on every read, whatever the device
        # returned; this is what tells a device that answers with the same
        # report again and again from one that is sampling (GazeSample.seq).
        self._numbered: tuple[DeviceGaze, float, int] | None = None
        # The device's latest answer to `check` — None (recording) or what is
        # wrong — and the session time it was asked; None before the first.
        self._checked: tuple[str | None, float] | None = None
        self._fault: BaseException | None = None
        # The running thread's own stop request. Each start() makes a new
        # one, so a thread abandoned by stop() keeps the request made of it:
        # with one shared Event, the next start() cleared it, and the
        # abandoned thread, once its read returned, read on beside the new one.
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._thread: threading.Thread | None = None
        self._release_timer: Callable[[], None] = _no_release

    def start(self) -> None:
        self._stop = threading.Event()
        self._release_timer = request_fine_timer()
        self._thread = threading.Thread(
            target=self._run, args=(self._stop,), name="trackpixx-gaze", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=READER_JOIN_S)
            if thread.is_alive():
                # Stuck in a USB read that has not returned. Nothing can
                # interrupt it; its own stop Event is set, so it ends when
                # the read returns, and a later start() cannot revive it.
                log.error(
                    "TRACKPixx3 gaze reader thread did not stop within %g s (a device read "
                    "has not returned); abandoning it",
                    READER_JOIN_S,
                )
        self._release_timer()
        self._release_timer = _no_release

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def pause(self) -> None:
        """Leave the device to the caller (a calibration) until resume()."""
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def read_now(self) -> None:
        """One read, on the calling thread — and the device check, when one
        is due: what the loop does, and what a caller with no thread running
        does to refresh. A read or a check that fails is recorded as the
        reader's fault and raised as a TrackerError."""
        try:
            with self._lock:
                report = self._read()
                fault = self._read_fault() if self._read_fault is not None else None
        except Exception as e:  # pypixxlib's exception type cannot be named off the rig
            self._fault = e
            raise TrackerError(f"the TRACKPixx3 stopped answering: {e}") from e
        if fault is not None and self._gaze_fault is None:
            self._gaze_fault = (fault, self._clock.now())
        read_t = self._clock.now()
        previous = self._numbered
        if previous is None:
            seq = 1
        elif same_report(previous[0], report):
            seq = previous[2]
        else:
            seq = previous[2] + 1
        self._numbered = (report, read_t, seq)
        self._latest = (report, read_t)
        self._stamped = self._stamp(report, read_t, seq)
        checked = self._checked
        if self._check is not None and (
            checked is None or self._clock.now() - checked[1] >= self._check_every_s
        ):
            self.check_now()

    def check_now(self) -> None:
        """Ask the device about its recording now, and keep the answer.

        One more hold of the lock, taken separately from the read's so the
        render thread's own calls can get in between the two. The answer is
        kept before the lock is released: whoever asked the device last —
        this thread, or start_trial on the session's (note_check) — is then
        the one whose answer stands, and an answer from before a start's
        check can never land after it.
        """
        if self._check is None:
            return
        try:
            with self._lock:
                verdict = self._check()
                self._checked = (verdict, self._clock.now())
        except Exception as e:  # pypixxlib's exception type cannot be named off the rig
            self._fault = e
            raise TrackerError(f"the TRACKPixx3 stopped answering: {e}") from e

    def note_check(self, verdict: str | None) -> None:
        """Keep an answer the caller got from the device on its own thread
        (start_trial asks before a trial relies on the recording), so a
        verdict from before it is never read as the device's latest. Call it
        with the device lock still held, for the reason check_now gives.

        It also replaces a gaze-read fault kept from before it: start_trial's
        own question to the device is the answer that stands from then on."""
        self._checked = (verdict, self._clock.now())
        self._gaze_fault = None

    @property
    def fault(self) -> BaseException | None:
        """What the reader died of — its last device call raised — or None
        while it has not. Read without raising, unlike latest()."""
        return self._fault

    @property
    def device_check(self) -> tuple[str | None, float] | None:
        """The device's latest answer about its recording — None while it
        records, else what is wrong — with the session time it was asked;
        None before the first answer.

        A fault a gaze read left (``read_fault``) is a wrong answer too, and
        the first fault found is the one reported: a gaze read that failed
        before the recording check asked is what stopped first. Kept apart
        from the check because the check runs in a separate hold of the
        shared lock, by which time another libdpx user (the DATAPixx3 reward
        gate's DPxSelectDevice) may have cleared the read's error."""
        checked = self._checked
        gaze_fault = self._gaze_fault
        if gaze_fault is not None and (
            checked is None or checked[0] is None or gaze_fault[1] <= checked[1]
        ):
            return gaze_fault
        return checked

    @property
    def newest_read_t(self) -> float | None:
        """The session time of the newest report, without raising on a
        reader that died (the dropout check reports that itself); None
        before the first read."""
        latest = self._latest
        return None if latest is None else latest[1]

    def restart(self, *, background: bool) -> None:
        """Bring back a reader that died, if the device answers again.

        One read on the calling thread first, which raises TrackerError if the
        device still does not answer — so a caller finds out now, loudly, and
        the reader stays stopped. Only then is the fault cleared for good and,
        for a background reader, the thread started again. The device's old
        answer about its recording is dropped: it predates the fault.
        """
        self.stop()
        self._fault = None
        self._checked = None
        self._gaze_fault = None
        self.read_now()
        if background:
            self.start()

    def latest(self) -> tuple[DeviceGaze, float] | None:
        """The newest (report, session time) pair, or None before the first
        read. Raises what the reader thread died of, if it did."""
        if self._fault is not None:
            raise TrackerError(f"the TRACKPixx3 stopped answering: {self._fault}") from self._fault
        return self._latest

    def latest_numbered(self) -> tuple[DeviceGaze, float, int] | None:
        """latest(), with the report's number: the same number as the read
        before when the device returned the same data again."""
        if self._fault is not None:
            raise TrackerError(f"the TRACKPixx3 stopped answering: {self._fault}") from self._fault
        return self._numbered

    def latest_stamped(self) -> StampedReport | None:
        """latest_numbered(), with the sample's time and what kind it is."""
        if self._fault is not None:
            raise TrackerError(f"the TRACKPixx3 stopped answering: {self._fault}") from self._fault
        return self._stamped

    def _stamp(self, report: DeviceGaze, read_t: float, seq: int) -> StampedReport:
        """The report's time on the session clock.

        The device's timestamp for the sample, through the running fit, when
        there is both; the read time otherwise, and the count of why. A
        mapped time later than the read that returned the sample is the
        fit's error and is held to that read; one further ahead than the fit
        can be wrong is a timestamp from some other clock, and the read time
        is used. Times never run backwards from one report to the next: a
        phase that measures speed divides by their difference.
        """
        fit, ages, previous = self._clock_fit, self._ages, self._stamped
        if (
            fit is not None
            and report.refresh_t is not None
            and report.refresh_before is not None
            and report.refresh_after is not None
        ):
            fit.add(report.refresh_t, report.refresh_before, report.refresh_after)
        if previous is not None and previous.seq == seq:
            if previous.time_base == TIME_BASE_DEVICE_SAMPLE:
                return StampedReport(report, read_t, seq, previous.t, previous.time_base)
            return StampedReport(report, read_t, seq, read_t, TIME_BASE_READ)
        by_read = StampedReport(report, read_t, seq, read_t, TIME_BASE_READ)
        if fit is None:
            return by_read
        ages.n_read_time += 1
        if report.sample_t is None:
            ages.n_no_stamp += 1
            return by_read
        mapped = fit.to_session(report.sample_t)
        if mapped is None:
            ages.n_no_fit += 1
            return by_read
        reference = report.refresh_after if report.refresh_after is not None else read_t
        if mapped - reference > FUTURE_TOLERANCE_S:
            ages.n_future += 1
            if not self._warned_future:
                self._warned_future = True
                log.warning(
                    "a TRACKPixx3 gaze timestamp maps to %.1f ms after the read that returned "
                    "it: it is not on the clock the session is fitted to. Such samples are "
                    "stamped with their read time (time base 'read'), and counted",
                    (mapped - reference) * 1000,
                )
            return by_read
        t = min(mapped, reference)
        if previous is not None and t <= previous.t:
            step = None
            if previous.report.sample_t is not None:
                step = report.sample_t - previous.report.sample_t
            held = previous.t + step if step is not None and step > 0 else previous.t
            t = min(held, max(reference, read_t))
            if t <= previous.t:
                t = math.nextafter(previous.t, math.inf)
            ages.n_held_in_order += 1
        ages.n_read_time -= 1
        ages.note(reference - t)
        return StampedReport(report, read_t, seq, t, TIME_BASE_DEVICE_SAMPLE)

    def _run(self, stop: threading.Event) -> None:
        # `stop` is this thread's own request (start()), never self._stop,
        # which a later start() replaces.
        # The waits are on the stop request, not time.sleep: the thread ends
        # as soon as it is asked to, and its pace is its own (each read moves
        # the schedule recording's ring on).
        while not stop.is_set():
            if self._paused.is_set():
                stop.wait(self._interval * 10)
                continue
            try:
                self.read_now()
            except TrackerError:
                return  # recorded as the fault; latest() re-raises it on the caller
            stop.wait(self._interval)


def is_tracking_lost(x: float, y: float) -> bool:
    """True when a reported coordinate is the device's "no eye" report.

    A blink is *data arriving that says "no eye"*, not an absence of data:
    the TRACKPixx3 keeps streaming at full rate and parks the coordinate at
    ±9000 px — or hands back NaN, when the calibration polynomial cannot be
    evaluated at all. Read as a position, 9000 px is roughly a couple of
    hundred degrees off screen, and any phase that latches "the last known
    gaze" then records that as the trial's measurement. Subjects blink
    constantly; this is not an edge case.

    A free function, not an inlined check, precisely so the decision is
    testable on a machine with no VPixx hardware attached.
    """
    return (
        math.isnan(x) or math.isnan(y) or abs(x) >= TRACKING_LOST_PX or abs(y) >= TRACKING_LOST_PX
    )


def select_eye(positions: Sequence[float], eye: str) -> tuple[float, float] | None:
    """Reduce the device's binocular report to the one gaze a sample carries.

    ``eye`` is a CAMERA eye, VPixx's own name for a side of the camera image:
    the backend converts the rig's ``eye`` first (``camera_eye_of``).
    ``positions`` is the device's calibrated gaze report
    (``DeviceGaze.screen``): four values in VPixx's own order, right camera
    eye first (NATIVE_EYE_ORDER) — ``[x_right, y_right, x_left, y_left]``,
    centered px. Returns None when the requested eye is not being tracked,
    which the caller passes on as "no verifiable position" (protocol.py).

    ``average`` requires *both* eyes on purpose. Falling back to whichever
    eye is still tracked would change what the number means partway through
    a trial — a cyclopean estimate for some samples and a monocular one for
    others — with nothing in the data saying which is which. A subject whose
    second eye drops out for a moment is exactly the case the blink rule
    already handles correctly.

    **Before 2.2.1 this read the first pair as the left eye**, as pypixxlib's
    docstring for ``getEyePosition`` says. VPixx's recording, its calibration
    calls and the device's own calibration fits all say that pair is the
    right eye (NATIVE_EYE_ORDER has the evidence), so the same name now
    reads the other camera channel: ``left`` is the eye VPixx calls left,
    the one its recording files under ``Left ...``.
    Runs recorded before 2.2.1 say so by their EYE_USED mark having no
    ``file:`` word, and the offline reader reads them accordingly.
    """
    eyes = split_by_eye(positions, 2, "gaze")
    left = (eyes["left"][0], eyes["left"][1])
    right = (eyes["right"][0], eyes["right"][1])
    left_lost = is_tracking_lost(*left)
    right_lost = is_tracking_lost(*right)

    if eye == "left":
        return None if left_lost else left
    if eye == "right":
        return None if right_lost else right
    if eye == "average":
        if left_lost or right_lost:
            return None
        return ((left[0] + right[0]) / 2.0, (left[1] + right[1]) / 2.0)
    raise TrackerError(f"unknown eyetracker.eye {eye!r} — expected left, right or average")


def eye_in_raw(raw: Sequence[float], eye: str) -> bool:
    """Did the camera measure this camera eye, calibration or not?

    ``raw`` is the uncalibrated vector from :func:`read_device_gaze`, in the
    device's own order, right eye first (NATIVE_EYE_ORDER): ``[x_right,
    y_right, x_left, y_left]``. An eye counts as measured when its vector is
    a finite number that is neither the lost sentinel nor the exact zero the
    ctypes buffer started with — a call that wrote nothing leaves zeros, and
    reading those as "an eye at the origin" would defeat the point of reading
    them. ``average`` needs both eyes, as :func:`select_eye` does.
    """
    eyes = split_by_eye(raw, 2, "raw eye vector")

    def measured(vector: list[float]) -> bool:
        x, y = vector
        return not is_tracking_lost(x, y) and not (x == 0.0 and y == 0.0)

    return eye_in_view((measured(eyes["left"]), measured(eyes["right"])), eye)


def eye_in_view(eyes: tuple[bool, bool], eye: str) -> bool:
    """Is the eye the session reads in the camera image? ``eyes`` is what
    :func:`eyes_detected` returned and ``eye`` the camera eye, both in
    VPixx's names.

    What auto advance waits for before accepting a target. ``average`` needs
    both, for the reason :func:`select_eye` gives: a calibration point taken
    with one eye missing fits half of what the session will later read.
    """
    left, right = eyes
    if eye == "left":
        return left
    if eye == "right":
        return right
    if eye == "average":
        return left and right
    raise TrackerError(f"unknown eyetracker.eye {eye!r} — expected left, right or average")


def calibration_targets(
    calibration_type: str, screen: Screen, area: float
) -> list[tuple[float, float]]:
    """Where the calibration targets go, in centered px (y up).

    The EyeLink's Host PC owns its own target grid; the TRACKPixx3 has no
    Host PC, so alhazen lays this one out. ``area`` is the fraction of the
    screen the grid spans, matching what the EyeLink backend sends as
    ``calibration_area_proportion`` — a subject calibrated over a smaller
    effective field on one rig gets the same field on the other.

    Centre first, then outward. The order matters to the experimenter, not
    the fit: starting at the centre gives them one target to confirm the
    subject is even being tracked before the grid walks off to a corner.
    """
    w = (screen.width_px / 2.0) * area
    h = (screen.height_px / 2.0) * area
    centre = (0.0, 0.0)
    if calibration_type == "HV5":
        # A plus: centre, up, down, left, right.
        return [centre, (0.0, h), (0.0, -h), (-w, 0.0), (w, 0.0)]
    if calibration_type in ("HV9", "HV13"):
        grid = [
            centre,
            (0.0, h),
            (0.0, -h),
            (-w, 0.0),
            (w, 0.0),
            (-w, h),
            (w, h),
            (-w, -h),
            (w, -h),
        ]
        if calibration_type == "HV9":
            return grid
        # HV13 adds four points at half eccentricity, which is what makes the
        # fit describe the middle of the field rather than interpolating it.
        return [*grid, (-w / 2, h / 2), (w / 2, h / 2), (-w / 2, -h / 2), (w / 2, -h / 2)]
    raise TrackerError(
        f"calibration_type {calibration_type!r} has no target layout for the viewpixx "
        f"backend. This should have been rejected when the config loaded "
        f"(config/models.py); reaching here means those two lists disagree."
    )


class ViewPixxTracker:
    """pypixxlib-backed EyeTracker for a VPixx TRACKPixx3.

    Like EyeLinkTracker, the device-touching methods need pypixxlib and a
    DATAPixx3 to be exercised for real; the suite runs them against a
    stand-in pypixxlib (tests/fake_sdk.py). Everything that is a *decision*
    rather than a device call (which eye, what counts as a blink, where the
    targets go, what lands in the run directory, when a recording counts as
    dropped out) is a free function above or plain bookkeeping below, and
    those are tested.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    # What the live monitor's Trial view says in place of a live camera image
    # (session/eyetracker.py EyeTrackerMonitor.trial_camera). camera_frame()
    # could be called mid-trial, but it is a register read on the device that
    # streams the samples, and such a read has re-pointed the sample ring
    # during a recording (recording_armed). docs/live_monitor.md, "Trial view".
    camera_while_recording = (
        "The TRACKPixx3 image is read only while paused or calibrating: reading it means "
        "a register read on the device that is recording the samples."
    )

    def __init__(
        self,
        cfg: EyeTrackerConfig,
        display: DisplayBackend | None,
        screen: Screen,
        clock: Clock,
        *,
        background_gaze: bool = True,
        calibration_rng: np.random.Generator | None = None,
        subject_kind: str | None = None,
    ) -> None:
        self._cfg = cfg
        # Whose left and right. ``cfg.eye`` is the subject's eye when the rig
        # says which side of the camera image is which, and the camera's side
        # when it does not; ``_camera_eye`` is what the device is asked for
        # and read by either way, and ``_eye_words`` how a text names
        # ``cfg.eye`` ("left", or "camera's left"). eye_naming.py converts.
        self._camera_left_is = cfg.camera_left_is
        # The camera setup's reads and writes, made on first use.
        self._camera: TrackPixxCamera | None = None
        # Camera px per px of the image last sent to the live monitor.
        self._camera_step: int | None = None
        self._camera_eye = camera_eye_of(cfg.eye, cfg.camera_left_is)
        self._eye_words = eye_words(cfg.eye, cfg.camera_left_is)
        # Who the session's subject is, as its task declares ("human",
        # "monkey"), or None when nobody said. Only a declared monkey on a
        # rig that says species: nhp may be given an IR level above the
        # human range (config/models.py led_intensity_range); anyone else,
        # the undeclared included, is held to it, at connect(), configure()
        # and set_led_intensity().
        self._subject_kind = subject_kind
        # The species mode this tracker sent the device (TPxSpecies), None
        # when it sent none: the rig named none, or the library has no call.
        self._species_applied: str | None = None
        # How the calibration walk advances: the rig's setting until the live
        # monitor chooses otherwise (set_calibration_advance).
        self._advance: str = cfg.calibration_advance
        # What the calibration target looks like, the pictures it may show
        # and the record of every target shown (calibration_targets.py).
        # ``calibration_rng`` is the session seed's calibration_target stream,
        # read only by a random picture order.
        self._targets = CalibrationTargets(cfg.calibration_target, calibration_rng)
        # None is legitimate: check-rig constructs this class to exercise the
        # real open()/close() path without opening a subject window. Only
        # calibrate() needs the window.
        self._display = display
        self._screen = screen
        self._clock = clock
        # Everything below is hardware-derived state; the sentinels are how
        # stop_trial()/shutdown() know whether there is anything real to undo.
        self._tracker: Any = None  # pypixxlib TRACKPixx3 handle, once open
        self._libdpx: Any = None  # pypixxlib's free functions, once imported
        # The fixed pupil threshold this tracker last set, 0 for automatic;
        # None until it sets one. The device cannot be asked which mode it is
        # in (TPxGetFixedPupilThreshold reads the value, not whether it is used).
        self._pupil_threshold: int | None = None
        # One lock around every call into the device library (see GazeReader).
        # Until connect() this one is private; connect() replaces it with the
        # lock of the DATAPixx3 link (devices/vpixx.py), which the reward gate
        # and DATAPixx3 sync lines take too: libdpx is one process-wide state.
        self._device_lock = threading.Lock()
        self._link: DpxLink | None = None
        # False only for callers that want every read on their own thread —
        # the unit tests, which then see exactly the report they queued.
        self._background_gaze = background_gaze
        self._reader: GazeReader | None = None
        self._recording = False
        # Where the device library is writing its CSV, and the scratch
        # directory it chose that name inside. Both are None until configure()
        # starts a recording.
        self._samples_path: Path | None = None
        self._scratch_dir: Path | None = None
        # The schedule recording (eyetracker.recording_path: schedule); None
        # before configure() and on the legacy path.
        self._recorder: ScheduleRecorder | None = None
        # The running device-to-session clock fit and the sample-age record
        # (trackpixx_clock.py). The fit is None with eyetracker.sample_time:
        # read, where no sample is stamped from device time.
        self._clock_fit: RunningClockFit | None = (
            RunningClockFit() if cfg.sample_time == "device" else None
        )
        self._ages = SampleAgeLog()
        # The newest drained frames (_NATIVE_COLUMNS of each), oldest first,
        # for native_samples(); at most NATIVE_KEEP_FRAMES in all.
        self._native: list[np.ndarray] = []
        # One entry per message: the session clock just before the device was
        # asked its time, and that device time on the session clock by the
        # running fit (None without one).
        self._message_stamps: list[tuple[float, float | None]] = []
        # (device clock seconds, session clock seconds, text) for every
        # message, held until shutdown writes them beside the samples.
        self._messages: list[tuple[float, float, str]] = []
        # One entry per message, beside it: (trial_index, event_index,
        # event time on the session clock) for a task event, None for a mark
        # of the backend's own.
        self._message_marks: list[tuple[int, int, float] | None] = []
        # Where the calibration walk reads the live monitor's commands
        # (set_command_source); None: the keyboard alone.
        self._commands: CommandSource | None = None
        self._keyboard_pause_keys = PAUSE_KEYS
        self._read_session_keys: Callable[[], list[str]] | None = None
        # Where the calibration walk reports its progress (set_progress_hook);
        # None until the session's eye-tracker monitor installs one.
        self._progress: ProgressHook | None = None
        self._on_calibration_target: TargetAcceptedHook | None = None
        # When an experimenter's accept is told to it
        # (set_calibration_accept_pays).
        self._accept_pays: AcceptPays = PAYS_MEASURED
        self._targets_taken: frozenset[int] = frozenset()
        # True while calibrate() is walking the targets. The device's own
        # per-target call un-arms the sample ring for the whole walk
        # (recording_armed), and calibrate() re-arms it once at the end;
        # anything that reads the device meanwhile (the camera image the
        # live monitor shows) must leave the ring alone.
        self._calibrating = False
        # Whether the device holds a calibration: read from it at
        # configure() (it keeps one across runs) and after every
        # calibrate(); None until asked. Every gaze read is gated on it.
        self._calibrated: bool | None = None
        # The "no calibration" warning is said once per uncalibrated stretch,
        # not once per frame.
        self._warned_uncalibrated = False
        # Why the camera image's eye markers are missing, when they are
        # (_camera_eyes). Kept so the reason is warned about once, not at
        # every one of the fifteen frames a second it stays true.
        self._marker_problem: str | None = None
        # The device state the current calibration walk started from
        # (_clear_device_calibration); None before the first walk.
        self._walk_state: dict[str, Any] | None = None
        # When the eye look last refreshed the register cache, on the
        # session clock (_refresh_for_eye_look); None before the first.
        self._eye_look_refreshed: float | None = None
        # Whether "no corneal reflection call in this pypixxlib" was logged.
        self._warned_no_reflection_call = False
        # The advisory device reads that have failed (by vendor call), each
        # logged once; and whether the last reflection read gave an answer.
        self._advisory_warned: set[str] = set()
        self._reflections_read = False
        # The camera eyes a calibration walk requires a measurement from.
        self._required_eyes = required_camera_eyes(cfg.eye, cfg.monocular, cfg.camera_left_is)
        # Dropout detection (recording_fault). How long the gaze reader may
        # go without a new report mid-trial (eyetracker.max_sample_gap_ms);
        # the age at which get_gaze() stops calling a report a position, which
        # never undercuts that limit (GAZE_STALE_S explains why); and when
        # this trial's segment opened.
        self._max_gap_s = cfg.sample_gap_limit_s
        self._gaze_stale_s = max(GAZE_STALE_S, self._max_gap_s + GAZE_STALE_MARGIN_S)
        # How old a sample may be, by its own time, and still be a position
        # (eyetracker.max_sample_age_ms; the read-age cutoff when unset).
        self._max_age_s = (
            cfg.max_sample_age_ms / 1000.0
            if cfg.max_sample_age_ms is not None
            else self._gaze_stale_s
        )
        self._segment_t = 0.0
        # What recording_fault() reported for the open segment, once it has:
        # the dropout, kept until the next start_trial(). Also what lets
        # stop_trial() and send_message() log, rather than raise, a device
        # failure that the dropout already explains (see there).
        self._dropout: str | None = None

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """Open the link to the DATAPixx3 and wake its tracker."""
        # Before the device is opened: a rig's IR level this subject may not
        # be given refuses the session with nothing sent.
        self._refuse_ir_above_range(self._cfg.led_intensity)
        try:
            from pypixxlib import _libdpx as libdpx
            from pypixxlib.tracker import TRACKPixx3
        except ImportError as e:
            raise pypixxlib_missing() from e

        link = dpx_link(libdpx)
        # Opened under the link's lock: TRACKPixx3() selects its own device
        # before wake_tracker() selects the DATAPixx3 again, and a reward gate
        # or sync line on the same DATAPixx3 must not write a register in
        # between (devices/vpixx.py).
        link.acquire("opening the TRACKPixx3", TrackerError)
        try:
            if link.opened_by_link_for_others(self):
                # pypixxlib's TRACKPixx3() calls DPxOpen on a library a
                # DATAPixx3 reward gate or sync line already opened, which
                # VPixx does not document. Refused before that call; the
                # session builder connects the tracker first for this reason.
                raise TrackerError(
                    "the TRACKPixx3 must be connected before the DATAPixx3 reward gate or "
                    "sync lines open the same DATAPixx3: pypixxlib's TRACKPixx3() would open "
                    "the device a second time, which VPixx does not document. Close them, "
                    "connect the tracker, then open them again"
                )
            try:
                self._tracker = TRACKPixx3()
                self._libdpx = libdpx
                wake_tracker(libdpx)
                fault = dpx_fault(libdpx)
            except Exception as e:
                # Deliberately broad: pypixxlib signals device faults with its own
                # DpxException, which cannot be imported here to name in an
                # `except` clause — this module must import on machines with no
                # VPixx software at all. `from e` keeps the original traceback, so
                # nothing is hidden by the widening.
                raise TrackerError(_OPEN_FAILED.format(reason=e)) from e
            if fault is not None:
                raise TrackerError(_OPEN_FAILED.format(reason=fault))
            # pypixxlib's constructor opened the device (DPxOpen); the link
            # records this tracker as one of its holders, so a reward gate
            # released before or after it never closes it under the other.
            link.adopt(self)
        finally:
            link.lock.release()
        self._link = link
        self._device_lock = link.lock

    def configure(self, screen: Screen, clock: Clock) -> None:
        """Apply the rig's tracker settings and start the device recording.

        The clock arrives here as well as at construction so every backend's
        configure step has the same shape. Every gaze time is on it
        (invariant 2): the device's own timestamp is mapped to it by the
        running clock fit, never reported as it is.

        Recording starts *now*, for the whole session, rather than per trial.
        That is what the device library's own buffer/writer pair supports, and
        it matches what an EyeLink EDF actually contains: one continuous
        recording with the trial boundaries marked inside it.
        """
        self._screen = screen
        self._clock = clock
        # Again, for a tracker connected by other means: before any setting
        # is written.
        self._refuse_ir_above_range(self._cfg.led_intensity)
        # The calibration target is checked first — that it fits the screen
        # at the outermost point, and every picture it may show decoded —
        # before the device is touched, so a bad choice is refused at session
        # build and never in front of a subject.
        self._targets.prepare(screen, self._cfg.calibration_area)
        if not self._cfg.calibration_target.is_default:
            log.info("TRACKPixx3 calibration target: %s", self._targets.style)
        if self._cfg.species is not None:
            self._configure_species(self._cfg.species)
        else:
            log.warning("TRACKPixx3: %s.", unset_species_notice(self._subject_kind))
        if self._cfg.led_intensity is not None:
            # Only when the rig asked. Left alone, the illuminator keeps
            # whatever VPixx's own camera-setup tool left on the device —
            # the same division of labour as the EyeLink, whose camera setup
            # lives on the Host PC and not in alhazen's config.
            self._tracker.setLEDintensity(self._cfg.led_intensity)
        # The expected iris size, the same way: applied when the rig asks,
        # otherwise left as the device holds it, and written to the log either
        # way, because it decides whether the device finds a pupil at all.
        if self._cfg.iris_size_px is not None:
            held = self.set_iris_size(self._cfg.iris_size_px)
            log.info("TRACKPixx3 expected iris size set to %d camera px (rig config)", held)
        else:
            log.info(
                "TRACKPixx3 expected iris size is %d camera px, as the device holds it",
                self.iris_size(),
            )
        suggestion = self.iris_suggestion()
        log.info(
            "TRACKPixx3 expected iris size: the device holds %s px. %s. %s%s",
            suggestion["held_px"],
            suggestion["text"],
            IRIS_GUIDANCE,
            f" {suggestion['note']}" if suggestion["note"] else "",
        )
        # What an earlier session or VPixx's own tools left on the device and
        # this session did not make: a pupil-size calibration (a correction
        # to the raw eye vector by pupil size, cleared when a calibration
        # walk begins) and the camera's search limits (kept).
        with self._device_lock:
            pupil_size_calibrated = self._pupil_size_calibrated()
            limits = self._read_search_limits()
        if pupil_size_calibrated:
            log.warning(
                "the TRACKPixx3 holds a PUPIL-SIZE calibration from BEFORE this session: the "
                "device applies it to every raw eye vector until a calibration walk clears "
                "it. Calibrate again before trusting a gaze position."
            )
        self._log_search_limits(limits, "on the device before this session")
        # The fixed pupil threshold likewise: only when the rig asks.
        if self._cfg.pupil_threshold is not None:
            held = self.set_pupil_threshold(self._cfg.pupil_threshold)
            log.info(
                "TRACKPixx3 pupil threshold set to %s (rig config)",
                "automatic" if held == 0 else held,
            )
        # Which eyes a calibration fits. Every calibration call passes the
        # mask itself (_sample_calibration_target); it is also set on
        # pypixxlib's tracker object, whose own calibration helpers read it,
        # so nothing on this device calibrates the eye a monocular rig
        # ignores.
        self._tracker.eye_to_verify = eyes_to_verify(self._cfg)
        if self._cfg.monocular:
            log.info(
                "TRACKPixx3 is MONOCULAR: only the %s eye is calibrated and read "
                "(eyeToVerify %d). The camera still images both eyes and the device's CSV "
                "keeps both, the other uncalibrated.",
                self._eye_words,
                self._tracker.eye_to_verify,
            )
        if self._camera_left_is is None:
            log.warning("TRACKPixx3: %s.", unknown_eyes_notice())
        else:
            log.info("TRACKPixx3 %s", set_eyes_line(self._cfg.eye, self._camera_left_is))

        # The device library picks its own filename inside whatever folder it
        # is given (``<folder>/data/TPx_<timestamp>.csv``), and the run
        # directory is not known here — the tracker is built before the
        # session's paths are. So it writes into a scratch directory and
        # shutdown() moves the finished file into the run directory under the
        # run's own name.
        self._scratch_dir = Path(tempfile.mkdtemp(prefix="alhazen-trackpixx-"))
        scratch = str(self._scratch_dir)
        if self._cfg.recording_path == "legacy_csv":
            self._samples_path = Path(quietly(lambda: self._tracker.setUpDataRecording(scratch)))
            log.warning(
                "TRACKPixx3 is recording through pypixxlib's saveBufferedData "
                "(eyetracker.recording_path: legacy_csv): lost samples and ring overflow are "
                "not counted on this path"
            )
        else:
            self._start_schedule_recording(self._scratch_dir / "data" / "TPx_schedule.csv")
        log.info(
            "TRACKPixx3 is recording to %s; teardown moves it into the run directory",
            self._samples_path,
        )
        # What the device holds before this session touches it. It keeps a
        # calibration across runs, so "calibrated" here means "somebody's,
        # at some point" — said in the log, because a session that runs on
        # a previous subject's calibration looks exactly like one that ran
        # on its own.
        if self._read_calibration_state():
            log.warning(
                "the TRACKPixx3 holds a calibration from BEFORE this session (the device "
                "keeps one across runs). Nothing here knows whose it is: validate it, or "
                "calibrate again, before trusting a gaze position from it."
            )
        else:
            log.warning(
                "the TRACKPixx3 has NO calibration: every gaze read reports no position "
                "until one is done (press C while paused, or the live monitor's Calibrate)."
            )
        # Gaze is read off the render thread from here on (GazeReader),
        # through libdpx directly so the raw eye vectors come back too.
        # Looked up per read, not bound once: a swapped-in library (the
        # tests') must be honoured. The reader also asks the device whether
        # it is still recording, every half dropout limit, so a stopped
        # recording is reported within the limit (dropout detection).
        self._reader = GazeReader(
            lambda: read_device_gaze(self._libdpx, self._clock),
            clock,
            self._device_lock,
            check=self._check_recording,
            check_every_s=self._max_gap_s / 2,
            read_fault=self._gaze_read_fault,
            clock_fit=self._clock_fit,
            ages=self._ages,
        )
        self._prime_clock_fit()
        if self._background_gaze:
            self._reader.start()

    def _start_schedule_recording(self, path: Path) -> None:
        """Start the schedule recording and prove it delivers before the
        session relies on it.

        Refused here, with the legacy path named, when the library lacks the
        calls, the device does not start filling the ring, or what comes back
        is not frames on the device's clock. This path has not run on
        hardware; a rig where it does not work must find out now.
        """
        recorder = ScheduleRecorder(
            self._libdpx, path, self._tracker.buffer_base_addr, self._tracker.buffer_size
        )
        try:
            with self._locked("starting its schedule recording"):
                recorder.start()
                fault = dpx_fault(self._libdpx)
            if fault is not None:
                raise TrackerError(f"the device did not accept the schedule ({fault})")
            deadline = time.monotonic() + RECORDING_PROBE_S
            batches: list[np.ndarray] = []
            frames = 0
            while frames < RECORDING_PROBE_FRAMES and time.monotonic() < deadline:
                with self._locked("checking its schedule recording"):
                    batches.extend(recorder.read())
                    device_now = float(self._libdpx.DPxGetTime())
                frames = sum(len(batch) for batch in batches)
                if frames < RECORDING_PROBE_FRAMES:
                    time.sleep(0.005)
            if frames < RECORDING_PROBE_FRAMES:
                raise TrackerError(
                    f"the device wrote {frames} frames into the ring in "
                    f"{RECORDING_PROBE_S:g} s (at 2 kHz it writes a thousand)"
                )
            times = np.concatenate([batch[:, 0] for batch in batches])
            if not (np.all(np.isfinite(times)) and np.all(np.diff(times) > 0)):
                raise TrackerError("the frames read back do not carry increasing timestamps")
            if abs(float(times[-1]) - device_now) > RECORDING_PROBE_CLOCK_S:
                raise TrackerError(
                    f"the newest frame's timestamp ({times[-1]:.3f} s) is not the device's "
                    f"clock ({device_now:.3f} s)"
                )
            if recorder.problems:
                raise TrackerError(recorder.problems[0])
            recorder.write(batches)
        except TrackerError as e:
            raise TrackerError(
                f"the TRACKPixx3 schedule recording did not start: {e}. "
                f"Set eyetracker.recording_path: legacy_csv in the rig file to record through "
                f"pypixxlib's TRACKPixx3.saveBufferedData() as before."
            ) from e
        except Exception as e:  # pypixxlib's exception type cannot be named off the rig
            raise TrackerError(
                f"the TRACKPixx3 schedule recording did not start ({type(e).__name__}: {e}). "
                f"Set eyetracker.recording_path: legacy_csv in the rig file to record through "
                f"pypixxlib's TRACKPixx3.saveBufferedData() as before."
            ) from e
        self._recorder = recorder
        self._samples_path = path

    def _prime_clock_fit(self) -> None:
        """A few reads now, so the first sample of the first trial already
        has a clock fit to be stamped through. A device that does not answer
        here is left for the first real read to report."""
        reader = self._reader
        if reader is None or self._clock_fit is None:
            return
        try:
            for _ in range(CLOCK_PRIME_READS):
                reader.read_now()
        except TrackerError:
            return
        state = self._clock_fit.state
        if state is None:
            log.warning(
                "the TRACKPixx3 gave no device time to fit the session clock to; gaze "
                "samples keep their read time (time base 'read')"
            )
            return
        log.info(
            "TRACKPixx3 clock fit primed over %d reads: round trip %.2f ms, so the device "
            "time of a sample is known on the session clock to about %.2f ms",
            state.n_pairs,
            state.round_trip_s * 1000,
            state.round_trip_s * 500,
        )

    def _read_calibration_state(self) -> bool:
        """Ask the device whether it holds a calibration, and remember it."""
        with self._device_lock:
            self._calibrated = bool(self._tracker.isDeviceCalibrated())
        if self._calibrated:
            self._warned_uncalibrated = False
        return self._calibrated

    def set_calibration_rng(self, rng: np.random.Generator) -> None:
        """Optional capability (protocol.py): the random generator a random
        calibration picture order is dealt from — the session seed's
        ``calibration_target`` stream, handed over by the session builder."""
        self._targets.use_rng(rng)

    @property
    def calibration_targets(self) -> CalibrationTargets:
        """Optional capability (protocol.py): the target this tracker's
        calibration draws, which the session's validation and drift
        correction draw too (procedures.py)."""
        return self._targets

    def set_progress_hook(self, hook: ProgressHook | None) -> None:
        """Optional capability (protocol.py): where the calibration walk says
        which target it is on. None switches the reports off."""
        self._progress = hook

    def set_calibration_target_hook(self, hook: TargetAcceptedHook | None) -> None:
        """Optional capability (protocol.py): report a successfully sampled target."""
        self._on_calibration_target = hook

    def set_calibration_accept_pays(self, mode: AcceptPays) -> None:
        """Optional capability (protocol.py): when an experimenter's accept
        is told to the target hook, at the press or when measured."""
        self._accept_pays = mode

    def set_command_source(self, source: CommandSource | None) -> None:
        """Optional capability (protocol.py): where the calibration walk reads
        the live monitor's Resume, Back and Pause. None: the keys alone."""
        self._commands = source

    def set_calibration_advance(self, advance: str) -> None:
        """Choose how the calibration walk moves on, "manual" or "auto", for
        this session (the live monitor's routine choice). A walk already
        running follows it from its next refresh."""
        self._advance = advance

    def calibrate(self) -> CalibrationResult:
        """Show the guide, walk the target grid and fit the device's gaze
        model. Blocks until the experimenter finishes or aborts.

        Unlike the EyeLink — where ``doTrackerSetup()`` hands the whole
        procedure to the Host PC — nothing else can run this: the targets have
        to be drawn in the session's own window. In the default *manual* mode
        the experimenter drives it, one target at a time, rather than a
        heuristic deciding when a subject is looking at the right place: a
        wrong guess there fits the model to the wrong point and every gaze
        position in the session inherits the error. *auto* mode
        (``eyetracker.calibration_advance``) accepts a target once the camera
        has held the configured eye for a while — for a subject who cannot be
        watched, at that price.

        Aborting at the guide leaves the *previous* calibration on the device
        untouched. Once the first target is up the device has been cleared
        (_clear_device_calibration, as VPixx's own calibration does), so a
        walk aborted after that leaves it with none until one completes.
        """
        if self._display is None:
            raise TrackerError(
                "ViewPixxTracker.calibrate() needs an open display to draw its targets in; "
                "this instance was constructed without one (check-rig does that deliberately "
                "and never calibrates)."
            )
        from psychopy import event, visual

        # Everything buffered so far is saved BEFORE the device's calibration
        # routine re-points the ring (recording_armed): it is the only copy.
        self._drain_buffer()
        self._targets.begin_procedure()
        reader = self._reader
        if reader is not None:
            reader.pause()
        self._calibrating = True
        try:
            return self._walk_targets(event, visual)
        finally:
            # Whether the walk finished or aborted, the device is left
            # recording into this backend's ring again — a calibration that
            # got as far as one target has already switched it off.
            self._calibrating = False
            with self._device_lock:
                if not recording_armed(self._libdpx, self._tracker):
                    arm_recording(self._libdpx, self._tracker, self._recorder, "calibration")
            if reader is not None:
                reader.resume()

    def _sample_calibration_target(self, x: float, y: float) -> list[float] | None:
        """Hand one accepted target to the device, and keep the raw eye vectors
        it measured there, ``[x_right, y_right, x_left, y_left]``; None when
        this pypixxlib cannot return them.

        VPixx's per-target calibration call has a twin that returns those
        vectors (``TPxGetEyePositionDuringCalib_returnsRaw``), which their own
        calibration example uses to plot the result. Without it the calibration
        still runs through pypixxlib's usual call, and only the plot is missing
        (_fitted_calibration says so).
        """
        sample = getattr(self._libdpx, "TPxGetEyePositionDuringCalib_returnsRaw", None)
        with self._device_lock:
            # Which eyes the device calibrates here: both, or only the
            # session's eye on a monocular rig (eyes_to_verify), so that an
            # eye nobody reads can never hold up a target.
            verify = eyes_to_verify(self._cfg)
            if sample is None:
                self._tracker.getEyePositionDuringCalib(x, y, verify)
                return None
            raw = [float(value) for value in sample(x, y, verify)]
            # libdpx's free functions do not raise; pypixxlib's wrapper for the
            # usual call does, so this one has to be checked by hand.
            fault = dpx_fault(self._libdpx)
        if fault is not None:
            raise TrackerError(
                f"the TRACKPixx3 could not sample calibration target ({x:g}, {y:g}): {fault}"
            )
        return raw

    def _clear_device_calibration(self) -> None:
        """Clear the device's calibration before the first target, as VPixx's
        calibration demo and the TrackPixxToolbox both do
        (``TPxClearDeviceCalibration``, then the register write).

        The device's per-target call adds a point to the fit it is building.
        Left uncleared, what an earlier walk handed it — one aborted halfway,
        say — is still there when this one starts. So from here until
        ``finishCalibration()`` the device holds no calibration, and a walk
        aborted past this point leaves it with none: get_gaze() reports no
        position until a calibration completes.
        """
        clear = getattr(self._libdpx, "TPxClearDeviceCalibration", None)
        # The pupil-size calibration with it, in the same register write, as
        # VPixx's calibration example does (it calls the clear mandatory
        # before a new calibration): a correction the device applies to the
        # raw vector as a function of pupil size, and one left from an
        # earlier subject would be applied to this one.
        clear_pupil_size = getattr(self._libdpx, "TPxPpSizeCalibrationClear", None)
        # The search limits are the operator's camera set-up and are kept,
        # unless the rig asks for them cleared.
        clear_limits = (
            getattr(self._libdpx, "TPxClearSearchLimits", None)
            if self._cfg.clear_search_limits
            else None
        )
        state: dict[str, Any] = {
            "calibration": "cleared" if clear is not None else "call missing",
            "pupil_size_calibration": (
                "cleared" if clear_pupil_size is not None else "call missing"
            ),
            "search_limits_cleared": clear_limits is not None,
        }
        if clear is None:
            log.warning(
                "this pypixxlib has no TPxClearDeviceCalibration; calibrating on top of "
                "whatever the device holds"
            )
        if clear_pupil_size is None:
            log.warning(
                "this pypixxlib has no TPxPpSizeCalibrationClear; a pupil-size calibration "
                "the device holds from before stays in force for this calibration"
            )
        if self._cfg.clear_search_limits and clear_limits is None:
            log.warning(
                "this pypixxlib has no TPxClearSearchLimits; the search limits are kept "
                "(eyetracker.clear_search_limits: true)"
            )
        with self._device_lock:
            if clear is not None:
                clear()
            if clear_pupil_size is not None:
                clear_pupil_size()
            if clear_limits is not None:
                clear_limits()
            write = getattr(self._libdpx, "DPxWriteRegCache", None)
            if write is not None and (clear or clear_pupil_size or clear_limits):
                write()
            fault = dpx_fault(self._libdpx)
            limits = self._read_search_limits()
        if fault is not None:
            raise TrackerError(
                "the TRACKPixx3 could not clear its calibration and pupil-size "
                f"calibration: {fault}"
            )
        state["search_limits"] = limits
        self._log_search_limits(limits, "at the start of this calibration")
        self._walk_state = state
        if clear is not None:
            self._calibrated = False

    def _read_search_limits(self) -> dict[str, list[int]] | None:
        """The camera's search limits per eye, under shown names; None when
        they cannot be read. Called with the device lock held."""
        read = getattr(self._libdpx, "TPxGetSearchLimits", None)
        if read is None:
            return None
        try:
            # pypixxlib returns (leftRect, rightRect): camera eyes. Any other
            # shape fails here and is not read.
            left, right = read()
            limits = {
                shown_eye_of("left", self._camera_left_is): [int(v) for v in left],
                shown_eye_of("right", self._camera_left_is): [int(v) for v in right],
            }
            fault = dpx_fault(self._libdpx)
        except Exception as e:  # noqa: BLE001 - a record, never a failure
            self._advisory_read_failed("TPxGetSearchLimits", e)
            return None
        if fault is not None:
            self._advisory_read_failed("TPxGetSearchLimits", fault)
            return None
        return limits

    def _log_search_limits(self, limits: dict[str, list[int]] | None, when: str) -> None:
        if not search_limits_set(limits):
            return
        assert limits is not None
        log.info(
            "TRACKPixx3 search limits are set %s: %s. They are kept (set "
            "eyetracker.clear_search_limits: true to clear them at each calibration).",
            when,
            self.search_limits_text(limits),
        )

    def search_limits_text(self, limits: dict[str, list[int]]) -> str:
        """``left eye [x1, y1, x2, y2], right eye [...]``, in shown names:
        the eyes whose rectangle is set."""
        return ", ".join(
            f"{eye_words(eye, self._camera_left_is)} eye {rect}"
            for eye, rect in sorted(search_limits_in_use(limits).items())
        )

    def _pupil_size_calibrated(self) -> bool | None:
        """Whether the device holds a pupil-size calibration; None when this
        pypixxlib cannot say. Called with the device lock held."""
        ask = getattr(self._libdpx, "TPxIsPpSizeCalibrated", None)
        if ask is None:
            return None
        try:
            held = bool(ask())
            fault = dpx_fault(self._libdpx)
        except Exception as e:  # noqa: BLE001 - a record, never a failure
            self._advisory_read_failed("TPxIsPpSizeCalibrated", e)
            return None
        if fault is not None:
            self._advisory_read_failed("TPxIsPpSizeCalibrated", fault)
            return None
        return held

    def search_limits(self) -> dict[str, list[int]] | None:
        """The camera's search limits per eye, in shown names; None when
        they cannot be read. Optional capability, for the camera panel."""
        self._require_device("search_limits()")
        with self._device_lock:
            return self._read_search_limits()

    # The live monitor's Camera setup (trackpixx_camera.py).
    camera_unavailable = CAMERA_UNAVAILABLE

    def _camera_setup(self) -> TrackPixxCamera:
        self._require_device("the camera setup")
        return TrackPixxCamera(
            self._libdpx,
            locked=self._locked,
            vendor_function=self._vendor_function,
            eye=self._cfg.eye,
            monocular=self._cfg.monocular,
            camera_left_is=self._camera_left_is,
            species=self._cfg.species,
            image_step=lambda: self._camera_step,
        )

    def camera_capabilities(self, context: CameraContext) -> list[Capability]:
        """What the Camera setup shows beyond the numeric settings. Optional
        capability (protocol.py); reads only."""
        if self._camera is None:
            self._camera = self._camera_setup()
        return self._camera.capabilities(context)

    def camera_action(self, request: CameraRequest) -> CameraOutcome:
        """One named camera action, performed once. Optional capability."""
        if self._camera is None:
            self._camera = self._camera_setup()
        return self._camera.act(request)

    def iris_suggestion(self) -> dict[str, Any]:
        """The suggested expected iris size beside the held one
        (``iris_suggestion``), from the lens type, distance and pixel density
        the device reports. Optional capability, for the camera panel and
        the log; reads only."""
        self._require_device("iris_suggestion()")
        libdpx = self._libdpx

        def read(call: str) -> float | None:
            function = getattr(libdpx, call, None)
            if function is None:
                return None
            try:
                value = float(function())
                fault = dpx_fault(libdpx)
            except Exception as e:  # noqa: BLE001 - a suggestion, never a failure
                self._advisory_read_failed(call, e)
                return None
            if fault is not None:
                self._advisory_read_failed(call, fault)
                return None
            return value

        with self._device_lock:
            try:
                libdpx.DPxUpdateRegCache()
            except Exception as e:  # noqa: BLE001 - a suggestion, never a failure
                self._advisory_read_failed("DPxUpdateRegCache", e)
            held = read("TPxGetIrisExpectedSize")
            lens = read("TPxGetLens")
            distance = read("TPxGetDistance")
            density = read("TPxGetPixelDensity")
        record = iris_suggestion(
            self._cfg.species,
            None if lens is None or not math.isfinite(lens) else int(lens),
            distance,
            density,
            None if held is None or not math.isfinite(held) else int(held),
        )
        record["held_px"] = None if held is None or not math.isfinite(held) else int(held)
        return record

    def _advisory_read_failed(self, call: str, error: object) -> None:
        """A device read that only informs (the camera set-up, the corneal
        reflection) failed: a record, never a failure. The device's error is
        cleared and the reason logged, once per vendor call."""
        with contextlib.suppress(Exception):
            dpx_fault(self._libdpx)
        if call not in self._advisory_warned:
            self._advisory_warned.add(call)
            log.warning("%s failed (%s): what it reports is not read", call, error)

    def _reflections(self) -> dict[str, tuple[float, float]] | None:
        """``read_reflections`` that never raises: None when this pypixxlib
        has no call for it, and when the call fails (logged once). Called
        with the device lock held."""
        try:
            centres = read_reflections(self._libdpx)
        except Exception as e:  # noqa: BLE001 - the reflection is an aid
            self._advisory_read_failed(REFLECTION_CALL, e)
            centres = None
        self._reflections_read = centres is not None
        return centres

    def _reflections_available(self) -> bool:
        return getattr(self._libdpx, REFLECTION_CALL, None) is not None

    def _raw_eye_vectors(self, *, refresh: bool = True) -> tuple[float, float, float, float] | None:
        """The raw eye vectors right now, for the walk's fixation check; None
        when the read failed (the check then treats the eye as unmeasured,
        and the fault is not left for the next device call to trip over).
        ``refresh=False`` after an eye look in the same loop pass, which
        refreshed the register cache this read goes through (_eye_look)."""
        with self._device_lock:
            raw = read_device_gaze(self._libdpx, refresh=refresh).raw
            fault = dpx_fault(self._libdpx)
        return None if fault is not None else raw

    def _fitted_calibration(
        self,
        targets: Sequence[tuple[float, float]],
        raw_by_target: dict[int, list[float] | None],
    ) -> tuple[tuple[CalibrationTarget, ...], str | None]:
        """Each target's fitted gaze and error per eye, and why there is no plot
        when there is none.

        The device's fitted polynomial (TPxGetCalibCoeffs: nine coefficients
        each for the right eye's x and y, then the left eye's) is evaluated on
        the raw vectors measured at each target (evaluate_calibration), which
        is how VPixx's own calibration example plots a result. Both arrays are
        in NATIVE_EYE_ORDER, right camera eye first, and are split by it — the
        same order the gaze report is read in. Each target's ``left_*`` and
        ``right_*`` are then filed under the name the eye is shown by: the
        subject's when the rig says which is which, the camera's otherwise
        (``CalibrationResult.eye_naming`` says which). A calibration is a fit to
        these very fixations, so the errors flatter it; the validation that
        follows measures the fit on fresh ones.

        A plot that cannot be made never fails the calibration the device just
        kept: the reason is logged as an error and returned for the result's
        note, which the live monitor shows.
        """
        raws = [raw_by_target.get(index) for index in range(len(targets))]
        if any(raw is None for raw in raws):
            problem = (
                "calibration plot unavailable: this pypixxlib cannot return the raw eye "
                "vectors measured at each target"
            )
            log.warning("TRACKPixx3 %s", problem)
            return (), problem
        with self._device_lock:
            coefficients = [float(value) for value in self._libdpx.TPxGetCalibCoeffs()]
            fault = dpx_fault(self._libdpx)
        if fault is not None or len(coefficients) != 36:
            reason = fault if fault is not None else f"{len(coefficients)} coefficients, not 36"
            problem = (
                "calibration plot unavailable: the fitted coefficients could not be read "
                f"({reason})"
            )
            log.error("TRACKPixx3 %s", problem)
            return (), problem
        # Each eye's 18 coefficients: nine for its x, then nine for its y.
        fits = split_by_eye(coefficients, 18, "calibration coefficient")
        fitted: list[CalibrationTarget] = []
        for (tx, ty), raw in zip(targets, raws, strict=True):
            assert raw is not None  # checked above
            vectors = split_by_eye(raw, 2, "calibration raw vector")
            eyes: dict[str, tuple[tuple[float, float] | None, float | None]] = {}
            for eye in NATIVE_EYE_ORDER:
                rx, ry = vectors[eye]
                if self._cfg.monocular and eye != self._camera_eye:
                    # Not calibrated: whatever the device's coefficients for
                    # this eye hold, they are not a fit to these targets.
                    eyes[eye] = (None, None)
                    continue
                if not raw_eye_measured(rx, ry):
                    eyes[eye] = (None, None)
                    continue
                gx, gy = evaluate_calibration(rx, ry, fits[eye][:9], fits[eye][9:])
                eyes[eye] = ((gx, gy), self._screen.separation_deg((gx, gy), (tx, ty)))
            eyes = {shown_eye_of(eye, self._camera_left_is): fit for eye, fit in eyes.items()}
            fitted.append(
                CalibrationTarget(
                    target_px=(tx, ty),
                    left_px=eyes["left"][0],
                    right_px=eyes["right"][0],
                    left_error_deg=eyes["left"][1],
                    right_error_deg=eyes["right"][1],
                )
            )
        return tuple(fitted), None

    def _missing_reflection(self, glints: dict[str, bool] | None) -> tuple[str, ...]:
        """The required camera eyes with no corneal reflection, when the rig
        gates acceptance on it (``calibration_requires_reflection``) and the
        reflection can be read; empty otherwise."""
        if not self._cfg.calibration_requires_reflection or glints is None:
            return ()
        return tuple(eye for eye in self._required_eyes if not glints[eye])

    def _calibrated_eyes(self) -> tuple[str, ...]:
        """The camera eyes the device calibrates: the one the session reads
        on a monocular rig, both otherwise (in PUPIL_EYE_ORDER)."""
        return (self._camera_eye,) if self._cfg.monocular else PUPIL_EYE_ORDER

    def _required_eye_records(
        self,
        n: int,
        raw_by_target: dict[int, list[float] | None],
        reflection_by_target: dict[int, dict[str, bool | None]],
        fitted: Sequence[CalibrationTarget],
        looks: WalkLooks | None = None,
    ) -> tuple[CalibrationEye, ...]:
        """What the walk measured for each required eye, in shown names."""
        return self._eye_records(
            self._required_eyes, True, n, raw_by_target, reflection_by_target, fitted, looks
        )

    def _other_eye_records(
        self,
        n: int,
        raw_by_target: dict[int, list[float] | None],
        reflection_by_target: dict[int, dict[str, bool | None]],
        fitted: Sequence[CalibrationTarget],
        looks: WalkLooks | None = None,
    ) -> tuple[CalibrationEye, ...]:
        """The same for each calibrated eye the walk did not require."""
        others = tuple(e for e in self._calibrated_eyes() if e not in self._required_eyes)
        return self._eye_records(
            others, False, n, raw_by_target, reflection_by_target, fitted, looks
        )

    def _eye_records(
        self,
        camera_eyes: Sequence[str],
        required: bool,
        n: int,
        raw_by_target: dict[int, list[float] | None],
        reflection_by_target: dict[int, dict[str, bool | None]],
        fitted: Sequence[CalibrationTarget],
        looks: WalkLooks | None,
    ) -> tuple[CalibrationEye, ...]:
        """One record per camera eye given, under its shown name
        (shown_eye_of): the targets measured, the fitted errors, the
        reflection at each accept and the walk's looks."""
        records = []
        for eye in camera_eyes:
            shown = shown_eye_of(eye, self._camera_left_is)
            raws = {i: raw for i, raw in raw_by_target.items() if raw is not None}
            unmeasured = tuple(
                i + 1 for i, raw in sorted(raws.items()) if unmeasured_eyes(raw, (eye,))
            )
            errors = [
                (error, i + 1)
                for i, target in enumerate(fitted)
                if (error := getattr(target, f"{shown}_error_deg")) is not None
            ]
            # An error that is not a number is the worst there is.
            worst = max(errors, key=lambda e: (not math.isfinite(e[0]), e[0]), default=None)
            records.append(
                CalibrationEye(
                    eye=shown,
                    n_measured=len(raws) - len(unmeasured),
                    unmeasured_targets=unmeasured,
                    worst_error_deg=worst[0] if worst is not None else None,
                    worst_target=worst[1] if worst is not None else None,
                    mean_error_deg=(
                        sum(error for error, _ in errors) / len(errors) if errors else None
                    ),
                    reflection_at_accept=tuple(
                        reflection_by_target.get(i, {}).get(eye) for i in range(n)
                    ),
                    required=required,
                    n_looks=0 if looks is None else looks.n,
                    pupil_fraction=None if looks is None else looks.pupil_fraction(eye),
                    reflection_fraction=(None if looks is None else looks.reflection_fraction(eye)),
                )
            )
        return tuple(records)

    def _calibration_failure(
        self,
        n: int,
        raw_by_target: dict[int, list[float] | None],
        fitted: Sequence[CalibrationTarget],
    ) -> str | None:
        """Why a calibration the device holds is nevertheless failed, or None.

        Two rules, both about the required eyes alone: every target's last
        sample measured them, and, when the rig sets
        ``calibration_max_fit_error_deg``, no target's fitted error is over
        it (VPixx's own routine calls a calibration failed on that). The
        device keeps the fit either way; nothing is cleared to enforce this.
        """
        problems = []
        limit = self._cfg.calibration_max_fit_error_deg
        for record in self._required_eye_records(n, raw_by_target, {}, fitted):
            who = eye_words(record.eye, self._camera_left_is)
            if record.unmeasured_targets:
                numbers = ", ".join(str(i) for i in record.unmeasured_targets)
                problems.append(
                    f"the {who} eye was not measured at target"
                    f"{'s' if len(record.unmeasured_targets) > 1 else ''} {numbers} of {n}"
                )
            elif (
                limit is not None
                and record.worst_error_deg is not None
                and not record.worst_error_deg <= limit  # a NaN fails it too
            ):
                problems.append(
                    f"the {who} eye's fitted error at target {record.worst_target} of {n} is "
                    f"{record.worst_error_deg:.2f}°, over the {limit:g}° limit "
                    "(calibration_max_fit_error_deg)"
                )
        if not problems:
            return None
        return (
            "the device holds a calibration, but "
            + "; ".join(problems)
            + " — it is not a usable calibration: check the corneal reflection and the "
            "subject's fixation, then calibrate again"
        )

    def _eye_status(self) -> tuple[tuple[bool, bool], str]:
        """One look at the camera: which eyes it sees, and the line that says so."""
        eyes, _reflections, status = self._eye_look()
        return eyes, status

    def _refresh_for_eye_look(self) -> None:
        """Refresh the register cache the eye look reads through
        (``DPxUpdateRegCache``), as VPixx's examples do before every read, so
        the look is the device's state now and not that of whichever read
        last refreshed (with the camera stream off, none does). At most once
        per screen refresh: a second look within one frame of the last reads
        the cache that look left. Called with the device lock held. A refresh
        that fails is an advisory read that failed: the look then reads the
        cache as it stands."""
        now = self._clock.now()
        last = self._eye_look_refreshed
        if last is not None and 0.0 <= now - last < self._frame_s():
            return
        try:
            self._libdpx.DPxUpdateRegCache()
        except Exception as e:  # noqa: BLE001 - the eye line is an aid
            self._advisory_read_failed("DPxUpdateRegCache", e)
            return
        self._eye_look_refreshed = now

    def _frame_s(self) -> float:
        """One screen refresh in seconds, as the window measured it; 0 when
        there is no window or it does not say."""
        window = getattr(self._display, "window", None)
        period = getattr(window, "monitorFramePeriod", None)
        if isinstance(period, int | float) and math.isfinite(period) and period > 0:
            return float(period)
        return 0.0

    def _eye_look(self) -> tuple[tuple[bool, bool], dict[str, bool] | None, str]:
        """(pupils, reflections, line): which camera eyes have a pupil, which
        have a corneal reflection (by camera eye; None when this pypixxlib
        cannot say), and the line that says both in shown names. Read from a
        register cache this look refreshed itself (_refresh_for_eye_look)."""
        with self._device_lock:
            self._refresh_for_eye_look()
            eyes = eyes_detected(self._libdpx)
            centres = self._reflections()
        glints = (
            None
            if centres is None
            else (reflection_found(*centres["left"]), reflection_found(*centres["right"]))
        )
        if (
            glints is None
            and not self._reflections_available()
            and not self._warned_no_reflection_call
        ):
            self._warned_no_reflection_call = True
            log.info(
                "this pypixxlib has no %s: the corneal reflection is not read, and an eye "
                "counts as tracked when a pupil is fitted",
                REFLECTION_CALL,
            )
        # The line names eyes as they are shown; ``eyes`` stays the camera's.
        seen = dict(zip(PUPIL_EYE_ORDER, eyes, strict=True))
        shown = {shown_eye_of(eye, self._camera_left_is): found for eye, found in seen.items()}
        reflections = (
            None if glints is None else dict(zip(REFLECTION_EYE_ORDER, glints, strict=True))
        )
        shown_glints = (
            None
            if reflections is None
            else {shown_eye_of(eye, self._camera_left_is): f for eye, f in reflections.items()}
        )
        return (
            eyes,
            reflections,
            eye_status_text(
                shown["left"],
                shown["right"],
                only=self._cfg.eye if self._cfg.monocular else None,
                camera_names=self._camera_left_is is None,
                reflections=(
                    None if shown_glints is None else (shown_glints["left"], shown_glints["right"])
                ),
            ),
        )

    def calibration_targets_taken(self) -> frozenset[int]:
        """The layout's targets (from 0) the running calibration walk has
        taken so far: a skipped one is not among them until it comes back
        and is taken."""
        return self._targets_taken

    def _report(self, stage: str, detail: str) -> None:
        """Tell the progress hook, if there is one — outside the device lock,
        because the hook publishes to the live monitor and must not hold up the
        gaze reader for that."""
        if self._progress is not None:
            self._progress(stage, detail)

    def _show_guide(self, event: Any, n_targets: int) -> bool:
        """The wait before the first target: SPACE starts, ESC (or a pause
        key) aborts.

        The subject's screen stays empty — nothing but targets is ever drawn
        there during a calibration (user decision, 2026-10-15). The guide's
        facts (eye, layout, advance mode, keys) go to the session log once,
        and the live eye line to the live monitor on every refresh, with the
        keys that answer it. True to start the walk, False to abort. The
        window closing (waitKeys returning nothing with the window gone) is
        an abort, never a start.
        """
        assert self._display is not None  # calibrate() checked
        cfg = self._cfg
        window = self._display.window
        stop_label = " or ".join([*(key.upper() for key in self._keyboard_pause_keys), "ESC"])
        start_line = f"press SPACE to start, {stop_label} to go back to the pause menu"
        _eyes, status = self._eye_status()
        body = calibration_guide(
            tracker="TRACKPixx3",
            # Binocular, the device fits both eyes whatever the session reads;
            # what the experimenter has to know is which one the trial logic
            # (fixation windows, gaze contingency) will be judged on.
            # Monocular, only that eye is calibrated at all.
            eye=(
                f"{self._eye_words.upper()} eye only (monocular): only this eye is "
                "calibrated and read"
                if cfg.monocular
                else f"{self._eye_words.upper()} eye read by the session; both eyes are calibrated"
            ),
            layout=cfg.calibration_type,
            n_targets=n_targets,
            area=cfg.calibration_area,
            advance=self._advance,
            keys=(*GUIDE_KEYS[:-1], (stop_label, GUIDE_KEYS[-1][1])),
            status=status,
            start_line=start_line,
        )
        log.info("%s\n%s", GUIDE_TITLE, body)
        # Whatever was on the screen (the pause menu, the last trial) is
        # taken down: the subject sees the empty background until the first
        # target.
        window.flip()
        # A press from before the wait began (the C that opened it) is not
        # an answer to it. Cleared once, here, and never again while it
        # waits (read_keys).
        event.clearEvents("keyboard")
        guide_keys = [ACCEPT_KEYS[0], ABORT_KEY, *PAUSE_KEYS]
        while True:
            self._report("calibration guide", f"{status} · {start_line}")
            keys = command_keys(self._commands, guide_keys) or self._read_walk_keys(
                event, guide_keys, STATUS_REFRESH_S
            )
            if keys:
                return keys[0] == ACCEPT_KEYS[0]
            if getattr(window, "_closed", False):
                return False
            _eyes, status = self._eye_status()

    def set_keyboard_pause_keys(
        self,
        keys: tuple[str, ...],
        read_keys: Callable[[], list[str]],
        _bindings: tuple[str, ...] = (),
    ) -> None:
        self._keyboard_pause_keys = tuple(
            key for key in keys if key not in WALK_KEYS or key in PAUSE_KEYS
        )
        self._read_session_keys = read_keys

    def _read_walk_keys(
        self, event: Any, allowed: Sequence[str], wait_s: float = 0
    ) -> list[str] | None:
        if self._read_session_keys is None:
            return read_keys(event, allowed, wait_s) if wait_s else poll_keys(event, allowed)
        deadline = time.monotonic() + wait_s
        while True:
            keys = [
                PAUSE_KEYS[0] if key in self._keyboard_pause_keys else key
                for key in self._read_session_keys()
                if key in self._keyboard_pause_keys or (key in allowed and key not in PAUSE_KEYS)
            ]
            if keys or time.monotonic() >= deadline:
                return keys or None
            time.sleep(0.005)

    def _wait_for_keys(self, event: Any, window: Any, target: TargetPresenter) -> list[str] | None:
        """One refresh's wait for the experimenter's keys, between two reads
        of the eye status.

        A still target waits as it always has: one ``read_keys`` of
        ``STATUS_REFRESH_S``, the target left as drawn. A pulsating one is
        redrawn every frame meanwhile — keys polled without waiting, then the
        target drawn at the current size and flipped, the
        flip pacing the loop — until the same refresh interval has passed on
        the session clock or a key arrives. Either way the eye status, the
        auto-advance count and the live-monitor report keep their one-per-
        refresh rhythm, so what decides when a target is accepted is unchanged.
        """
        commanded = command_keys(self._commands, WALK_KEYS)
        if commanded:
            return commanded
        if not target.animated:
            return self._read_walk_keys(event, WALK_KEYS, STATUS_REFRESH_S)
        deadline = self._clock.now() + STATUS_REFRESH_S
        while True:
            keys = self._read_walk_keys(event, WALK_KEYS) or command_keys(self._commands, WALK_KEYS)
            if keys or getattr(window, "_closed", False) or self._clock.now() >= deadline:
                return keys
            target.draw()
            window.flip()

    def _settle_target(self, target: TargetPresenter, window: Any) -> None:
        """Bring a pulsating target to its minimum size and hold it there,
        drawn, for the sample that follows. Nothing for a still one or a
        picture (``TargetPresenter.settles``)."""
        if not target.settles:
            return
        deadline = self._clock.now() + target.to_minimum_s()
        while self._clock.now() < deadline and not getattr(window, "_closed", False):
            before = self._clock.now()
            target.draw()
            window.flip()
            if self._clock.now() <= before:
                break  # a flip that takes no time cannot pace the wait
        target.hold_minimum()
        target.draw()
        window.flip()

    def _walk_targets(self, event: Any, visual: Any) -> CalibrationResult:
        """The guide and the target walk; calibrate() owns the recording around it."""
        assert self._display is not None  # calibrate() checked
        cfg = self._cfg
        window = self._display.window
        targets = calibration_targets(cfg.calibration_type, self._screen, cfg.calibration_area)
        n = len(targets)
        # The target: the standard disc with a hole, or a picture; still or
        # pulsating (calibration_targets.py). Every stimulus is made here,
        # before the guide, so the walk only moves and resizes them.
        target = self._targets.presenter(visual, window, self._screen, self._clock.now)
        # Nothing but the target is drawn on the subject's screen (user
        # decision, 2026-10-15). Which eyes the camera sees — the
        # experimenter's only view of it, since the TRACKPixx3 has no Host PC
        # and VPixx's own viewer must not run alongside a session — goes to
        # the live monitor with every refresh (_report, which also streams
        # the camera) and to the log, per target and whenever it changes.
        logged_status: str | None = None

        required = self._required_eyes
        # The raw eye vectors the device measured at each accepted target, by
        # target index: a redo or a re-sample overwrites, so each target
        # keeps its last. And, beside them, whether the device reported a
        # corneal reflection for each required eye when the target was
        # accepted (None: this pypixxlib cannot say).
        raw_by_target: dict[int, list[float] | None] = {}
        reflection_by_target: dict[int, dict[str, bool | None]] = {}
        self._walk_state = None
        # The eyes the device calibrates (the required ones, and on a
        # binocular rig the other too), and what the walk's eye looks saw of
        # each: counted from looks the walk makes anyway.
        fitted_eyes = self._calibrated_eyes()
        looks = WalkLooks()

        def result(
            ok: bool | None,
            note: str,
            *,
            aborted: bool = False,
            fitted: tuple[CalibrationTarget, ...] = (),
        ) -> CalibrationResult:
            walked = bool(raw_by_target)
            verified = (
                None if not walked else all(raw is not None for raw in raw_by_target.values())
            )
            return CalibrationResult(
                required_eyes=(
                    self._required_eye_records(
                        n, raw_by_target, reflection_by_target, fitted, looks
                    )
                    if walked
                    else ()
                ),
                other_eyes=(
                    self._other_eye_records(n, raw_by_target, reflection_by_target, fitted, looks)
                    if walked
                    else ()
                ),
                targets_verified=verified,
                max_fit_error_deg=cfg.calibration_max_fit_error_deg,
                device_state=self._walk_state,
                ok=ok,
                layout=cfg.calibration_type,
                n_targets=n,
                eye=(
                    f"{self._eye_words} (monocular: only this eye calibrated)"
                    if cfg.monocular
                    else f"{self._eye_words} (both eyes calibrated)"
                ),
                eye_naming=eye_naming(self._camera_left_is),
                camera_eye=self._camera_eye,
                advance=self._advance,
                t=self._clock.now(),
                note=note,
                aborted=aborted,
                targets=fitted,
                target_style=self._targets.style,
                shown=self._targets.shown_since_begin(),
            )

        if not self._show_guide(event, n):
            note = "aborted at the guide; the device keeps its previous calibration"
            log.warning("TRACKPixx3 calibration %s", note)
            window.flip()
            return result(None, note, aborted=True)

        self._clear_device_calibration()
        gate = (
            FixationGate(
                self._camera_eye,
                cfg.calibration_auto_settle_ms / 1000.0,
                cfg.calibration_fixation_tolerance_deg,
                self._screen,
            )
            if cfg.calibration_fixation_check
            else None
        )
        warned_unverifiable = False

        # The targets in the order they are walked: a skipped one goes to
        # the end, because the device's fit needs every target sampled.
        order = list(range(n))
        step = 0
        # Why the last accept was refused, shown on the status line until the
        # target is taken or left; and how often auto advance has sampled
        # each target without a measurement.
        refusal: str | None = None
        resamples: dict[int, int] = {}
        rewarded: set[int] = set()
        hook = self._on_calibration_target
        while step < n:
            index = order[step]
            self._targets_taken = frozenset(order[:step])
            x, y = targets[index]
            # A new target only when the walk moved to another point (on, or
            # back with BACKSPACE). Staying on this one — a target refused
            # with no eye in view, a redo at the first — keeps the target on
            # screen as it is: the same picture, its pulse uninterrupted.
            target.show((x, y))
            shown_at = self._clock.now()
            if gate is not None:
                gate.new_target(shown_at)
            # A SPACE that came before the eye had settled on the target:
            # kept until it has, or dropped at this time.
            armed_until: float | None = None
            # auto mode: since when the configured eye has been in view without a gap
            steady_since: float | None = None
            logged_status = None  # each target's eye line is logged once, then on change
            pressed: str | None = None
            by_auto = False  # the accept came from auto advance, not a key
            eyes = (False, False)
            glints: dict[str, bool] | None = None
            shown = False
            while pressed is None:
                eyes, glints, status = self._eye_look()
                looks.add(eyes, glints)
                if gate is not None:
                    gate.add(
                        self._clock.now(),
                        eye_in_view(eyes, self._camera_eye),
                        # Through the cache this pass's eye look refreshed:
                        # one refresh a pass.
                        self._raw_eye_vectors(refresh=False),
                    )
                if status != logged_status:
                    log.info("TRACKPixx3 calibration, target %d of %d: %s", index + 1, n, status)
                    logged_status = status
                target.draw()
                window.flip()
                if not shown:
                    # The target is on screen now. A press from before it
                    # appeared belongs to the previous target (an impatient
                    # second SPACE while the device sampled that one), and
                    # would accept this target before the subject has looked
                    # at it. Cleared once per target, never again while it
                    # waits (read_keys).
                    event.clearEvents("keyboard")
                    shown = True
                self._report(
                    "calibrating",
                    f"target {index + 1} of {n} · {status}"
                    + (f" · {refusal}" if refusal is not None else ""),
                )
                keys = self._wait_for_keys(event, window, target)
                if self._advance != "auto":
                    steady_since = None  # a switch to auto starts its count afresh
                now = self._clock.now()
                # The gate reads the raw eye signal: it says the eye is
                # holding still, not that it is on the target, so a ring
                # that runs until fixation is not stopped by it. With no
                # position estimate in this walk the ring stops when the
                # target is taken (the accept below, or the device's sample).
                held = gate is None or gate.held(now)
                if keys and keys[0] == NEW_PICTURE_KEY:
                    if not target.new_picture():
                        log.info("new picture ignored: the target is not a picture")
                    keys = None
                if (
                    keys
                    and keys[0] in ACCEPT_KEYS
                    and eye_in_view(eyes, self._camera_eye)
                    and not self._missing_reflection(glints)
                ):
                    # The experimenter's accept, with the eye in the image:
                    # paid at the press (``press``), the reward belongs to
                    # this moment, before the fixation wait and the device's
                    # sample; otherwise (``measured``) it is paid once the
                    # device has sampled the target, below. (An accept with
                    # no eye or no reflection is refused below, and pays
                    # nothing.)
                    target.stop_motion()
                    if (
                        self._accept_pays == PAYS_AT_PRESS
                        and index not in rewarded
                        and hook is not None
                    ):
                        rewarded.add(index)
                        hook(index + 1, MANUAL)
                if keys and keys[0] in ACCEPT_KEYS and not held:
                    # Too early: the sample waits for the fixation (a second
                    # SPACE meanwhile changes nothing).
                    if armed_until is None:
                        armed_until = now + FIXATION_WAIT_S
                        log.info(
                            "target %d of %d: accept waits for a steady fixation", index + 1, n
                        )
                elif keys:
                    pressed = keys[0]
                elif getattr(window, "_closed", False):
                    # The window went away: abort, never accept.
                    pressed = ABORT_KEY
                elif armed_until is not None:
                    if held:
                        pressed = ACCEPT_KEYS[0]
                    elif now >= armed_until:
                        armed_until = None
                        log.warning(
                            "target %d of %d not accepted: the %s eye did not hold still on "
                            "it within %g s of the key; press SPACE again",
                            index + 1,
                            n,
                            self._eye_words,
                            FIXATION_WAIT_S,
                        )
                elif self._advance == "auto":
                    # The configured eye has to stay in the image, without
                    # a gap, for the fixation time; one lost refresh restarts it.
                    if not eye_in_view(eyes, self._camera_eye) or self._missing_reflection(glints):
                        steady_since = None
                    elif steady_since is None:
                        steady_since = now
                    if held and auto_fixation_held(now, shown_at, steady_since, cfg):
                        pressed = ACCEPT_KEYS[0]
                        by_auto = True
            if gate is not None and gate.unverifiable and not warned_unverifiable:
                warned_unverifiable = True
                log.warning(
                    "TRACKPixx3 calibration: the device reports no raw eye vector for an "
                    "eye it has a pupil for, so the fixation check is only the wait after "
                    "each target appears"
                )
            if pressed == ABORT_KEY or pressed in PAUSE_KEYS:
                how = "stopped for the pause menu" if pressed in PAUSE_KEYS else "aborted"
                note = (
                    f"{how} at target {index + 1} of {n}; the device holds NO calibration now "
                    f"(the previous one was cleared when the walk began) — calibrate again"
                )
                log.warning("TRACKPixx3 calibration %s", note)
                window.flip()
                return result(None, note, aborted=True)
            if pressed == REDO_KEY:
                # Step back rather than re-showing this one: the point the
                # experimenter wants to redo is almost always the one just
                # accepted, not the one still on screen.
                step = max(0, step - 1)
                refusal = None
                continue
            if pressed == SKIP_KEY:
                # Left unsampled and unpaid, and walked again after the
                # others: the device fits only a walk in which every target
                # was sampled.
                log.info(
                    "TRACKPixx3 calibration: target %d of %d skipped; it comes back after "
                    "the others",
                    index + 1,
                    n,
                )
                target.skipped()
                target.hide()
                order.append(order.pop(step))
                refusal = None
                continue
            if not eye_in_view(eyes, self._camera_eye):
                # A target accepted with no eye in the image fits the model
                # to nothing, and the device reports the whole calibration as
                # absent at the end (it did, on the rig). Stay on this one.
                # The eye that must be there is the one the session reads,
                # whether or not the other is calibrated too: a target fitted
                # without it is a region of the screen where that eye's gaze
                # is a guess. (Until 3.17 a binocular walk took either eye.)
                log.warning(
                    "target %d of %d not accepted: %s",
                    index + 1,
                    n,
                    "an eye is missing from the camera image (eye: average needs both)"
                    if cfg.eye == "average"
                    else f"no {self._eye_words} eye in the camera image",
                )
                continue
            no_glint = self._missing_reflection(glints)
            if no_glint:
                # eyetracker.calibration_requires_reflection: refused the
                # way a missing pupil is.
                refusal = (
                    f"not accepted: no corneal reflection for the "
                    f"{eyes_phrase(no_glint, self._camera_left_is)} eye"
                )
                log.warning("target %d of %d %s", index + 1, n, refusal)
                continue
            # Screen coordinates here are the device's own frame — centered
            # px, y up — which is the frame the targets were drawn in, so the
            # position passes through unconverted.
            #
            # A pulsating target is sampled small, as VPixx's calibration
            # shrinks each target before its sample, so the eye is on the
            # centre: it pulsates on to its minimum size (under one pulse
            # period), is held and drawn there, and only then does the device
            # sample. A still target and a still picture are sampled as they
            # stand, with no wait and no further flip.
            self._settle_target(target, window)
            raw = self._sample_calibration_target(x, y)
            target.sampled()
            # A re-sample of this target is what a step back and redo is: the
            # target keeps its last sample, and the fixation gate learns it.
            # ASSUMED, not verified on hardware: the device replaces the
            # target's point on a second sample rather than adding one.
            raw_by_target[index] = raw
            reflection_by_target[index] = {
                eye: (None if glints is None else glints[eye]) for eye in fitted_eyes
            }
            if gate is not None:
                gate.learn((x, y), raw)
            missing = unmeasured_eyes(raw, required) if raw is not None else ()
            if missing:
                # The device had a pupil and handed back no raw vector for an
                # eye the session reads: not a calibration point. On a
                # tabletop TRACKPixx3 rig, accepting these is what made
                # calibrations that the device kept fail their validation.
                who = eyes_phrase(missing, self._camera_left_is)
                refusal = (
                    f"not measured: the tracker had a pupil but returned no measurement "
                    f"for the {who} eye (most often the corneal reflection)"
                )
                if by_auto:
                    resamples[index] = resamples.get(index, 0) + 1
                log.warning("target %d of %d %s", index + 1, n, refusal)
                if by_auto and resamples[index] >= AUTO_RESAMPLE_LIMIT:
                    target.hide()
                    window.flip()
                    note = (
                        f"target {index + 1} of {n} was not measured for the {who} eye in "
                        f"{AUTO_RESAMPLE_LIMIT} automatic samples; the walk ended there and "
                        "the device holds NO calibration now — check the corneal reflection "
                        "in the camera image (illuminator, position, focus, glasses), then "
                        "calibrate again"
                    )
                    log.error("TRACKPixx3 calibration FAILED: %s", note)
                    self._report("calibration failed", note)
                    return result(False, note)
                # Refused: the target pulsates again until its next accept.
                target.release()
                continue
            refusal = None
            # Sampled: a ring still running stops, and the target is paid
            # now, unless the experimenter's accept was paid at the press.
            target.stop_motion()
            if index not in rewarded and hook is not None:
                rewarded.add(index)
                hook(index + 1, AUTO if by_auto else MANUAL)
            step += 1

        target.hide()
        with self._device_lock:
            self._tracker.finishCalibration()
        calibrated = self._read_calibration_state()
        window.flip()
        if calibrated:
            fitted, problem = self._fitted_calibration(targets, raw_by_target)
            failure = self._calibration_failure(n, raw_by_target, fitted)
            if failure is not None:
                log.error("TRACKPixx3 calibration FAILED: %s", failure)
                self._report("calibration failed", failure)
                return result(False, failure, fitted=fitted)
            log.info("TRACKPixx3 calibrated over %d targets", n)
            note = "the device reports a calibration"
            if any(raw is None for raw in raw_by_target.values()):
                # Nothing could be checked: ``ok`` is the device's word.
                note += "; the targets were NOT verified as measured"
            return result(True, f"{note}; {problem}" if problem else note, fitted=fitted)
        # The fit was submitted and the device did not keep it — every gaze
        # read from here would be the tracking-lost sentinel, and a session
        # that looks calibrated but is not is exactly what must not happen
        # quietly. Said where the experimenter looks (the log, the live
        # monitor, and the pause menu that follows, headed by this result's
        # note), never on the subject's screen, which stays empty.
        log.error(
            "TRACKPixx3 calibration did NOT take: the device reports no calibration after "
            "%d targets. Check that the camera sees the eyes (position, focus, LED) and "
            "calibrate again.",
            n,
        )
        self._report("calibration failed", "the tracker reports no calibration")
        return result(
            False,
            "the device reports NO calibration after the walk — check the camera sees the "
            "eyes (position, focus, LED), then calibrate again",
        )

    # ------------------------------------------------------------------
    # Optional capabilities (protocol.py): the camera and the eye line
    # ------------------------------------------------------------------

    def _require_device(self, what: str) -> None:
        if self._tracker is None or self._libdpx is None:
            raise TrackerError(f"{what} before connect(): the TRACKPixx3 is not open")

    def eye_status(self) -> str:
        """Which eyes the camera sees right now, in the calibration screen's words."""
        self._require_device("eye_status()")
        return self._eye_status()[1]

    def calibration_state(self) -> bool:
        """Does the device hold a calibration right now? A fresh read.

        Optional capability: the session runner asks before trial 1 and
        pauses with the reason when the answer is no, and measure mode
        refuses to call an uncalibrated read an accuracy. Whose calibration
        it is, the device cannot say — see :meth:`configure`.
        """
        self._require_device("calibration_state()")
        return self._read_calibration_state()

    def gaze_status(self) -> str:
        """Why the newest gaze read is, or is not, a position — in words.

        Optional capability, for whoever is looking at "no gaze" and needs
        to know which of the three different things it means: no calibration
        on the device (the camera may see the eye perfectly well), no eye in
        the image, or a reader that has stalled. ``get_gaze()`` returns None
        for all three, as the protocol requires; this says which.
        """
        reader = self._reader
        if reader is None:
            return "not reading gaze: configure() has not run"
        report = reader.latest()
        if report is None:
            return "no gaze report yet"
        gaze, t = report
        now = self._clock.now()
        if now - t > self._gaze_stale_s:
            return "gaze reader stalled: the newest report is too old to use"
        stamped = reader.latest_stamped()
        if (
            stamped is not None
            and stamped.time_base == TIME_BASE_DEVICE_SAMPLE
            and now - stamped.t > self._max_age_s
        ):
            return (
                f"the newest sample is {(now - stamped.t) * 1000:.0f} ms old by the device's "
                f"own timestamp (limit {self._max_age_s * 1000:g} ms): too old to be a position"
            )
        eye = self._camera_eye
        raw_seen = eye_in_raw(gaze.raw, eye)
        if self._calibrated is False:
            seen = "the camera SEES the eye" if raw_seen else "and no eye in the camera image"
            return f"NO CALIBRATION on the device — {seen}; calibrate before reading gaze"
        if select_eye(gaze.screen, eye) is not None:
            return "tracked"
        if raw_seen:
            return (
                "eye in the camera image but no calibrated position for it — the "
                "calibration does not cover this eye; calibrate again"
            )
        return "no eye in the camera image (blink, or the eye is lost)"

    def camera_frame(self) -> CameraFrame:
        """The tracker's current eye image, shrunk for the live monitor.

        Raises ``TrackerError`` rather than returning an empty frame when the
        rig turned the image off, the device is not open, or the device hands
        back no image: the live monitor shows the reason in place of a picture,
        and an experimenter never mistakes "no image" for "no eye".
        """
        if not self._cfg.camera_image:
            raise TrackerError(
                "the camera image is off in the rig config (eyetracker.camera_image: false)"
            )
        self._require_device("camera_frame()")
        with self._device_lock:
            # The register cache is refreshed first so the image header the
            # library reads (size, buffer address) is this frame's, not the
            # one cached at the last gaze read.
            self._libdpx.DPxUpdateRegCache()
            pointer, height, width = self._libdpx.TPxGetImagePtr()
            fault = dpx_fault(self._libdpx)
            if fault is not None:
                raise TrackerError(f"the TRACKPixx3 camera image could not be read: {fault}")
            pixels = image_from_pointer(pointer, int(height), int(width))
            # Where the device found each eye, read under the same lock and
            # from the same register cache as the image, so the circles the
            # live monitor draws belong to this picture. Read before the
            # ring check below, which then covers these reads too.
            step = shrink_step(pixels)
            self._camera_step = step
            eyes = self._camera_eyes(int(height), int(width), step)
            # A register-level read on this device has re-pointed the sample
            # ring before (recording_armed); if this one did, the ring is put
            # back now rather than at the next drain, so fewer samples are
            # lost. Only once there is a recording to protect (configure()),
            # and never during a calibration walk: there the ring is un-armed
            # by the device's own per-target call, from the first accepted
            # target to the end, and calibrate() re-arms it once when the
            # walk is over. Re-arming here — which the live monitor's camera
            # refresh would do every half second of the walk — would blame
            # this read for it and toggle the device's ring between its own
            # calibration calls.
            if (
                self._samples_path is not None
                and not self._calibrating
                and not recording_armed(self._libdpx, self._tracker)
            ):
                log.warning(
                    "reading the TRACKPixx3 camera image re-pointed the sample ring; re-arming"
                )
                arm_recording(self._libdpx, self._tracker, self._recorder, "camera image read")
        return CameraFrame(
            pixels=shrink_image(pixels),
            t=self._clock.now(),
            eyes=eyes,
            reflections_read=eyes is not None and self._reflections_read,
            # On the pixels just read, at full resolution, outside the device
            # lock: no device call is made for it.
            grey=self._grey_levels(pixels, eyes, step),
        )

    def _grey_levels(
        self, pixels: Any, eyes: tuple[CameraEye, ...] | None, step: int
    ) -> CameraGrey | None:
        """The frame's grey levels (``grey_levels``) from the full-resolution
        image and the eyes found in it, whose places and sizes are brought
        back from the shrunk frame's px to the camera's. An aid: a failure
        leaves the frame without them."""
        try:
            return grey_levels(
                pixels,
                [
                    (
                        eye.eye,
                        eye.x * step,
                        eye.y * step,
                        eye.pupil_semi_px[0] * step,
                        eye.pupil_semi_px[1] * step,
                        eye.iris_px * step,
                    )
                    for eye in eyes or ()
                    if eye.pupil_semi_px is not None
                ],
            )
        except Exception as e:  # noqa: BLE001 - the grey levels are an aid
            self._marker_warning(f"grey: {e}", f"grey levels left off the camera image: {e}")
            return None

    def _camera_eyes(self, height: int, width: int, step: int) -> tuple[CameraEye, ...] | None:
        """The eye markers for one camera frame (``camera_eyes``), or None.

        Called with the device lock held. The markers are an aid on top of the
        image, so nothing that goes wrong with them takes the image away: the
        frame is sent without them, or without the one that is wrong, and the
        reason is logged as a warning. It is logged once for as long as it
        stays the same, because this runs for every frame.
        """
        try:
            eyes, outside = camera_eyes(
                self._libdpx,
                height,
                width,
                step,
                self._camera_left_is,
                reflections_of=self._reflections,
            )
        except TrackerError as e:
            # A per-eye array shorter than two eyes' worth (split_by_eye).
            self._marker_warning(f"read: {e}", f"eye markers left off the camera image: {e}")
            return None
        fault = dpx_fault(self._libdpx)
        if fault is not None:
            self._marker_warning(
                f"fault: {fault}",
                f"eye markers left off the camera image: the TRACKPixx3 could not say where "
                f"the pupils are ({fault})",
            )
            return None
        if eyes is None:
            self._marker_warning(
                "no call",
                "eye markers left off the camera image: this pypixxlib has no "
                "TPxGetPupilCoordinatesInPixels()",
            )
            return None
        if self._cfg.monocular:
            # Only the eye being tracked is marked: a circle on the other eye
            # would say it is tracked, and monocular it is not. The markers
            # carry shown names, and so does the eye that is kept.
            only = shown_eye_of(self._camera_eye, self._camera_left_is)
            eyes = tuple(eye for eye in eyes if eye.eye == only)
            outside = {eye: at for eye, at in outside.items() if eye == only}
        if outside:
            places = ", ".join(
                f"{eye_words(eye, self._camera_left_is)} eye at ({x:.0f}, {y:.0f})"
                for eye, (x, y) in outside.items()
            )
            self._marker_warning(
                # Keyed on which eyes, not on where: the place changes with
                # every frame, and that would repeat the warning every frame.
                "outside: " + ",".join(sorted(outside)),
                f"the TRACKPixx3 fits a pupil but puts its centre outside its own "
                f"{width}x{height} camera image ({places}, camera px); no marker is drawn "
                f"for it. If this is every frame, the centres are not in the frame this "
                f"backend takes them to be in (camera_eyes).",
            )
        else:
            self._marker_problem = None
        return eyes

    def _marker_warning(self, key: str, message: str) -> None:
        """Warn about the eye markers, unless the last warning had this ``key``."""
        if key != self._marker_problem:
            log.warning("%s", message)
        self._marker_problem = key

    def _refuse_ir_above_range(self, level: int | None) -> None:
        """Raise before anything is sent when ``level`` is outside what this
        session's subject may be given. Never lowers the level instead."""
        refusal = ir_refusal(self._cfg.species, self._subject_kind, level)
        if refusal is not None:
            raise TrackerError(f"TRACKPixx3 {refusal}")

    def _configure_species(self, species: str) -> None:
        set_species = getattr(self._libdpx, "TPxSpecies", None)
        if set_species is None:
            log.warning(
                "TRACKPixx3 species %s not applied: this VPixx library has no TPxSpecies",
                species,
            )
            return
        with self._device_lock:
            set_species(1, _SPECIES_MODES[species])
            self._libdpx.DPxUpdateRegCache()
            fault = dpx_fault(self._libdpx)
        if fault is not None:
            raise TrackerError(f"the TRACKPixx3 refused species {species}: {fault}")
        self._species_applied = species
        log.info(
            "TRACKPixx3 species %s requested (rig config). libdpx cannot read the mode "
            "back, so the run records it as asked for, not as reported",
            species,
        )

    def reported_settings(self) -> ReportedSettings:
        """What the device and the VPixx library say the tracker is set to.

        Optional capability (protocol.py), for the run's record (settings.py).
        Each register is read on its own: one that cannot be read, or that
        this pypixxlib has no call for, is listed with the reason and the
        rest are still read. The species optimization, the gaze vector mode
        and the fixation and saccade detection have setters only in libdpx
        (``TPxSpecies(setter, mode)`` returns nothing), so the device cannot
        say them; they are listed as such, never filled in from the rig.
        """
        self._require_device("reported_settings()")
        libdpx = self._libdpx
        values: dict[str, Any] = {}
        missing: dict[str, str] = {}
        read_by: dict[str, str] = {}

        def read(name: str, calls: tuple[str, ...], convert: Callable[[Any], Any]) -> None:
            call = next((c for c in calls if getattr(libdpx, c, None) is not None), None)
            if call is None:
                missing[name] = f"this VPixx library has no {calls[0]}"
                return
            try:
                raw = getattr(libdpx, call)()
                fault = dpx_fault(libdpx)
                value = None if fault is not None else convert(raw)
            except Exception as e:  # noqa: BLE001 - a record, never a failure
                dpx_fault(libdpx)
                missing[name] = f"{call} failed: {e}"
                return
            if fault is not None:
                missing[name] = f"{call} failed: {fault}"
                return
            values[name] = value
            read_by[name] = call

        with self._device_lock:
            try:
                libdpx.DPxUpdateRegCache()
                refresh_fault = dpx_fault(libdpx)
            except Exception as e:  # noqa: BLE001 - a record, never a failure
                refresh_fault = str(e)
            if refresh_fault is not None:
                return ReportedSettings(
                    not_reported={
                        "all": f"the TRACKPixx3's registers could not be read: {refresh_fault}"
                    }
                )
            read("led_intensity", ("TPxGetLEDIntensity",), int)
            read("iris_size_px", ("TPxGetIrisExpectedSize",), int)
            read("median_filter", ("TPxIsMedianFilterEnabled",), bool)
            # pypixxlib names the wrapper TPxIsHDREnabledCall; the C call is
            # TPxIsHDREnabled.
            read("hdr", ("TPxIsHDREnabled", "TPxIsHDREnabledCall"), bool)
            read("pupil_size_calibrated", ("TPxIsPpSizeCalibrated",), bool)
            # TPxGetDistance answers in mm: pypixxlib's tracker.py reads it
            # as "dist = TPxGetDistance() # this is in mm", and VPixx's
            # TPxCalibrationTesting.py shows TPxGetDistance() // 10 as cm.
            read("distance_mm", ("TPxGetDistance",), int)
            read("lens", ("TPxGetLens",), int)
            read(
                "search_limits",
                ("TPxGetSearchLimits",),
                lambda both: {
                    "left": [int(v) for v in both[0]],
                    "right": [int(v) for v in both[1]],
                },
            )
            # The DATAPixx3 that hosts the camera: the device every call here
            # finds selected (HOST_DEVICE).
            read("firmware_revision", ("DPxGetFirmwareRev",), int)
            read("part_number", ("DPxGetPartNumber",), int)
        if "distance_mm" in values:
            values["distance_cm"] = values["distance_mm"] / 10
            read_by["distance_cm"] = "from distance_mm"
        elif "distance_mm" in missing:
            missing["distance_cm"] = missing["distance_mm"]
        if "lens" in values:
            values["lens_mm"] = _LENS_MM.get(values["lens"])
            read_by["lens_mm"] = "from lens (pypixxlib's TPxSetLens lens types)"
        applied: dict[str, Any] = {}
        measured: dict[str, Any] = {}
        # Not readbacks, and never listed among them: what this session
        # wrote to the device (``applied``) and what it worked out from the
        # recording (``measured``).
        if self._species_applied is not None:
            applied["species"] = self._species_applied
        if self._pupil_threshold is not None:
            applied["pupil_threshold"] = self._pupil_threshold
        missing["pupil_threshold"] = (
            "the device cannot report whether its pupil threshold is fixed or automatic"
            + (
                "; this session set one (applied)"
                if self._pupil_threshold is not None
                else ", and this session set none"
            )
        )
        missing["sampling_rate_hz"] = "libdpx has no call that reports it"
        estimate = self._recorder.continuity.rate_estimate() if self._recorder is not None else None
        if estimate is not None:
            measured["sampling_rate_hz"] = estimate
            missing["sampling_rate_hz"] += "; estimated from the recording (measured)"
        try:
            from importlib.metadata import version

            values["pypixxlib_version"] = version("pypixxlib")
        except Exception as e:  # noqa: BLE001 - a record, never a failure
            missing["pypixxlib_version"] = f"not installed as a distribution ({e})"
        setter_only = "libdpx only sets it ({call}); the device cannot report it"
        missing["species"] = setter_only.format(call="TPxSpecies")
        missing["gaze_vector_mode"] = setter_only.format(call="TPxTrackingMode")
        missing["fixation_detection"] = setter_only.format(
            call="TPxSetFixationSpeed, TPxSetFixationSamples"
        )
        missing["saccade_detection"] = setter_only.format(
            call="TPxSetSaccadeSpeed, TPxSetSaccadeSamples"
        )
        return ReportedSettings(
            values=values,
            not_reported=missing,
            read_by=read_by,
            applied=applied,
            measured=measured,
        )

    def iris_size(self) -> int:
        """The expected iris size the device holds now, in camera px.

        Optional capability (protocol.py), for the live monitor's camera panel.
        """
        self._require_device("iris_size()")
        with self._device_lock:
            self._libdpx.DPxUpdateRegCache()
            value = self._libdpx.TPxGetIrisExpectedSize()
            fault = dpx_fault(self._libdpx)
        if fault is not None:
            raise TrackerError(f"the TRACKPixx3 iris size could not be read: {fault}")
        return int(value)

    def set_iris_size(self, px: int) -> int:
        """Set the expected iris size, in camera px; returns what the device holds.

        The diameter the device searches its camera image for when it fits
        each pupil, which is LabMaestro's own setting. The value is read back
        after writing, and a device that holds anything else is an error: a
        register that clamped or wrapped the value would leave the
        experimenter adjusting a number that is not the one in use.
        """
        low, high = IRIS_SIZE_RANGE_PX
        if isinstance(px, bool) or not isinstance(px, int) or not low <= px <= high:
            raise ValueError(
                f"iris size must be a whole number of camera px in [{low}, {high}], got {px!r}"
            )
        self._require_device("set_iris_size()")
        with self._device_lock:
            self._libdpx.TPxSetIrisExpectedSize(px)
            # Written to the register cache; the update sends it to the device
            # and reads the registers back, so the get below is the device's.
            self._libdpx.DPxUpdateRegCache()
            fault = dpx_fault(self._libdpx)
            held = None if fault is not None else int(self._libdpx.TPxGetIrisExpectedSize())
        if fault is not None:
            raise TrackerError(f"the TRACKPixx3 refused iris size {px} px: {fault}")
        if held != px:
            raise TrackerError(
                f"asked the TRACKPixx3 for an iris size of {px} px; it holds {held} px"
            )
        return held

    def led_intensity(self) -> int:
        """The infrared illuminator level the device holds now (1-8; to 15
        in the non-human-primate species mode, for a monkey).

        Optional capability (protocol.py), for the live monitor's camera panel.
        """
        self._require_device("led_intensity()")
        with self._device_lock:
            self._libdpx.DPxUpdateRegCache()
            value = self._libdpx.TPxGetLEDIntensity()
            fault = dpx_fault(self._libdpx)
        if fault is not None:
            raise TrackerError(f"the TRACKPixx3 IR intensity could not be read: {fault}")
        return int(value)

    def set_led_intensity(self, level: int) -> int:
        """Set the infrared illuminator level; returns what the device holds.

        Read back after writing, like the iris size: a device holding any
        other level is an error rather than a number on the page that is not
        the one in use.
        """
        if isinstance(level, bool) or not isinstance(level, int):
            raise ValueError(f"IR intensity must be a whole number, got {level!r}")
        refusal = ir_refusal(self._cfg.species, self._subject_kind, level)
        if refusal is not None:
            raise ValueError(refusal)
        self._require_device("set_led_intensity()")
        with self._device_lock:
            self._libdpx.TPxSetLEDIntensity(level)
            self._libdpx.DPxUpdateRegCache()
            fault = dpx_fault(self._libdpx)
            held = None if fault is not None else int(self._libdpx.TPxGetLEDIntensity())
        if fault is not None:
            raise TrackerError(f"the TRACKPixx3 refused IR intensity {level}: {fault}")
        if held != level:
            raise TrackerError(f"asked the TRACKPixx3 for IR intensity {level}; it holds {held}")
        return held

    def pupil_threshold(self) -> int | None:
        """The fixed pupil threshold this tracker set, 0 for automatic, or None
        when it has set none (the device's own mode, which it cannot report).

        Optional capability (protocol.py), for the live monitor's camera panel.
        """
        self._require_device("pupil_threshold()")
        return self._pupil_threshold

    def set_pupil_threshold(self, value: int) -> int:
        """Set the fixed pupil threshold (LabMaestro's pupil black level
        threshold), or 0 to return to automatic; returns the value now in use.

        pypixxlib 1.9 does not wrap these functions; libdpx exports them
        (libtpx.h: TPxSetFixedPupilThreshold(unsigned int),
        TPxGetFixedPupilThreshold(), TPxDisableFixedPupilThreshold()), so they
        are called through the library pypixxlib already loaded. A fixed value
        is read back; automatic cannot be, since the device does not say which
        mode it is in.
        """
        low, high = PUPIL_THRESHOLD_RANGE
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(
                f"pupil threshold must be a whole number in [{low}, {high}] "
                f"(0 = automatic), got {value!r}"
            )
        self._require_device("set_pupil_threshold()")
        with self._device_lock:
            if value == 0:
                self._vendor_function("TPxDisableFixedPupilThreshold", [], None)()
                self._libdpx.DPxUpdateRegCache()
                fault = dpx_fault(self._libdpx)
                held: int | None = 0
            else:
                self._vendor_function("TPxSetFixedPupilThreshold", [ctypes.c_uint], None)(value)
                self._libdpx.DPxUpdateRegCache()
                fault = dpx_fault(self._libdpx)
                getter = self._vendor_function("TPxGetFixedPupilThreshold", [], ctypes.c_uint)
                held = None if fault is not None else int(getter())
        if fault is not None:
            shown = "automatic" if value == 0 else value
            raise TrackerError(f"the TRACKPixx3 refused pupil threshold {shown}: {fault}")
        if held != value:
            raise TrackerError(f"asked the TRACKPixx3 for pupil threshold {value}; it holds {held}")
        self._pupil_threshold = held
        return held

    def _vendor_function(self, name: str, argtypes: list[Any], restype: Any) -> Callable[..., Any]:
        """A libdpx function by name: pypixxlib's wrapper when it has one,
        otherwise the export from the DLL pypixxlib loaded (``DPxDll``).
        A library without it raises TrackerError naming the update needed."""
        wrapped = getattr(self._libdpx, name, None)
        if callable(wrapped):
            return wrapped
        dll = getattr(self._libdpx, "DPxDll", None)
        try:
            function = dll[name] if dll is not None else None
        except (AttributeError, KeyError, OSError):
            function = None
        if function is None:
            raise TrackerError(
                f"this VPixx library has no {name}; update VPixx Software Tools "
                "(pypixxlib and libdpx) to change the pupil threshold"
            )
        function.argtypes = argtypes
        function.restype = restype
        return function

    # ------------------------------------------------------------------
    # Per trial
    # ------------------------------------------------------------------

    def start_trial(self, trial_index: int, status: str) -> None:
        """Open this trial's segment in the message record.

        There is no per-trial hardware start to make: the device has been
        free-running since configure(). What a trial opens is the span the
        analysis will cut out of the continuous sample file, which is exactly
        what the messages mark.

        What there is to do is check the live path before a trial relies on
        it (_reopen_live_path) — which is also where a device that dropped
        out on an earlier trial is found to be back, or not. One that does
        not answer refuses the trial with a TrackerError saying what to check.
        """
        previous = self._dropout
        self._reopen_live_path(trial_index)
        self._recording = True
        self._dropout = None
        self._segment_t = self._clock.now()
        try:
            # The only durable record, inside the run's own files, of which
            # eye each trial's samples came from. Written per trial rather
            # than once, so a trial's segment is self-describing — the same
            # reason the EyeLink backend re-sends EYE_USED every trial. It
            # names the recording's columns too (eye_used_message), and
            # SUBJECT_EYES says which of the subject's eyes each side of the
            # file is, or that the rig does not say.
            self.send_message(f"TRIAL {trial_index} {status}")
            self.send_message(eye_used_message(self._cfg.eye, self._camera_eye))
            self.send_message(subject_eyes_message(self._camera_left_is))
            if self._cfg.monocular:
                # The other eye is in the CSV but was never calibrated; this
                # is what tells analysis so (analysis/io/viewpixx.py).
                self.send_message(calibrated_eye_message(self._cfg.eye, self._camera_eye))
        except Exception as e:  # pypixxlib's exception type cannot be named off the rig
            # The device answered the check a moment ago and not these. The
            # segment is open, and the runner's finally will drain it from
            # the same device: kept as this segment's dropout, so that drain
            # is logged rather than raised and never replaces this error.
            message = self._not_answering(trial_index, f"{type(e).__name__}: {e}", previous)
            self._dropout = message
            raise TrackerError(message) from e

    def _reopen_live_path(self, trial_index: int) -> None:
        """Make sure the gaze reader is alive and the device is recording
        into this session's ring before a trial starts — or refuse the trial.

        Two things a dropout on an earlier trial can have left behind:

        - a reader that died (its last device call raised). It is restarted
          only after one read on this thread proves the device answers again
          (GazeReader.restart); if it does not, the trial is refused, loudly.
        - a device not recording into the ring (free-run off, the ring
          moved). Re-armed here, with a warning, exactly as a drain would:
          the samples since the last drain are lost either way, and a trial
          started on a device that is not recording would be a dropout from
          its first frame.

        The answer is handed to the reader as its latest (note_check), so a
        verdict from before this check can never fault the new trial.
        Nothing to do before configure() has started the reader and the
        recording.
        """
        reader = self._reader
        if reader is None or self._samples_path is None:
            return
        # What the previous segment died of, if it did: every refusal below
        # says it, since a device that fails right after a dropout is almost
        # always failing the same way.
        previous = self._dropout
        if reader.fault is not None:
            log.warning(
                "the TRACKPixx3 gaze reader stopped on %r; trying the device again before trial %d",
                reader.fault,
                trial_index,
            )
            try:
                reader.restart(background=self._background_gaze)
            except TrackerError as e:
                raise TrackerError(self._not_answering(trial_index, str(e), previous)) from e
            log.info(
                "the TRACKPixx3 answers again: gaze reader restarted before trial %d", trial_index
            )
        try:
            with self._locked(f"checking its recording before trial {trial_index}"):
                problem = recording_problem(self._libdpx, self._tracker)
                fault = dpx_fault(self._libdpx)
                if fault is None and problem is not None:
                    log.warning(
                        "the TRACKPixx3 was not recording into the session's buffer before "
                        "trial %d (%s); recording re-armed, samples since the last drain are lost",
                        trial_index,
                        problem,
                    )
                    arm_recording(self._libdpx, self._tracker, self._recorder, problem)
                    fault = dpx_fault(self._libdpx)
                if fault is None:
                    # Kept under the lock (GazeReader.check_now says why), so
                    # an answer the reader got just before this one cannot
                    # land after it and fault the new trial on its first frame.
                    reader.note_check(None)
        except TrackerError as e:  # the lock was never freed: a device call is stuck
            raise TrackerError(self._not_answering(trial_index, str(e), previous)) from e
        except Exception as e:  # pypixxlib's exception type cannot be named off the rig
            raise TrackerError(
                self._not_answering(trial_index, f"{type(e).__name__}: {e}", previous)
            ) from e
        if fault is not None:
            raise TrackerError(self._not_answering(trial_index, fault, previous))

    def _not_answering(self, trial_index: int, what: str, previous: str | None) -> str:
        """The message a trial refused for a device that does not answer
        raises with: what failed, what to check, and what the previous
        trial's recording died of, if it did."""
        before = (
            f" The previous trial's recording had already been lost: {previous}."
            if previous
            else ""
        )
        return (
            f"the TRACKPixx3 is not answering at trial {trial_index}: {what}. Check that the "
            f"DATAPixx3 is powered and its USB cable connected, then start the session "
            f"again.{before}"
        )

    def stop_trial(self) -> None:
        """Close this trial's segment and drain the device's buffer.

        Idempotent: a trial can end before start_trial() ever set recording,
        and the runner calls this in a ``finally`` regardless.

        After a dropout (recording_fault() reported one on this segment), a
        drain that fails is logged at ERROR rather than raised. The device is
        already known to be failing and the trial's fault is on its row;
        raising in the runner's ``finally`` would throw that row away and end
        the session. The samples are not written off: teardown drains once
        more, and the next start_trial() refuses to go on with a device that
        does not answer. Without a dropout, a failed drain propagates as ever.
        """
        if not self._recording:
            return
        self._recording = False
        try:
            self._drain_buffer()
        except Exception as e:  # pypixxlib's exception type cannot be named off the rig
            if self._dropout is None:
                raise
            log.error(
                "the TRACKPixx3 samples buffered since the last drain could not be saved after "
                "this trial's dropout (%s): %s. Teardown drains once more — if the device answers "
                "by then they are saved, otherwise they are lost.",
                self._dropout,
                e,
            )

    def is_recording(self) -> bool:
        """True from start_trial() to stop_trial(): the segment flag, which
        asks the device nothing. Whether the device is still delivering is
        recording_fault()'s question."""
        return self._recording

    def recording_fault(self) -> str | None:
        """Optional capability (protocol.py): None while this trial's live
        path delivers, otherwise what failed — the tracker health check's
        detail.

        The session calls this every frame, and on the healthy path it
        touches no device: it reads what the gaze reader thread keeps current
        off the render thread. Three signals, each a different way to stop:

        - **the reader died** — its last device call raised: the device said
          no (GazeReader.fault);
        - **the reader stalled** — no new report for ``max_sample_gap_ms``:
          a device call that has not returned, a USB transfer to a device
          that went away mid-call;
        - **the device stopped recording** — the reader asks it, every half
          limit, whether it still samples into this session's ring and
          whether it answered at all (_check_recording). The gaze report
          alone cannot tell: the live position and the recorded samples are
          separate paths through the device, and the first carries on when
          the second stops.

        A blink is none of these: the device keeps reporting, with its
        tracking-lost sentinel in place of a position, and the reader keeps
        reading it.
        """
        if not self._recording:
            return None
        if self._dropout is not None:
            return self._dropout  # judged already: say it again, ask nothing again
        detail = self._live_path_fault()
        if detail is not None:
            self._dropout = detail
        return detail

    def _live_path_fault(self) -> str | None:
        """recording_fault()'s three questions, in order: dead, stalled,
        stopped recording."""
        reader = self._reader
        if reader is None:
            return "the gaze reader never started (configure() has not run)"
        if reader.fault is not None:
            return (
                f"the TRACKPixx3 stopped answering: the gaze reader's last device call "
                f"failed ({reader.fault})"
            )
        if not reader.running:
            # No reader thread (the tests, a synchronous caller): read here,
            # as get_gaze() does, so the age below is this frame's.
            try:
                reader.read_now()
            except TrackerError as e:
                return str(e)
        age = self.newest_sample_age_s()
        assert age is not None  # a segment is open
        if age > self._max_gap_s:
            return (
                f"no gaze report from the TRACKPixx3 for {age * 1000:.0f} ms (limit "
                f"{self._max_gap_s * 1000:g} ms): the gaze reader is stuck in a device call — "
                f"the USB link or the DATAPixx3 stopped responding"
            )
        checked = reader.device_check
        if checked is not None and checked[0] is not None:
            return f"the TRACKPixx3 {checked[0]}"
        return None

    def newest_sample_age_s(self) -> float | None:
        """Optional capability (protocol.py): seconds since the gaze reader's
        newest report was read — or since this segment opened, before any
        report. None with no segment open."""
        if not self._recording or self._reader is None:
            return None
        read_t = self._reader.newest_read_t
        return self._clock.now() - (read_t if read_t is not None else self._segment_t)

    def _check_recording(self) -> str | None:
        """The gaze reader's periodic question to the device: is it still
        recording samples into the ring this backend drains? None when it is,
        otherwise what is wrong, in words (recording_fault() says it).

        One register round trip, made on the reader thread with the device
        lock already held by the reader — so this must not take it again.
        libdpx's free functions do not raise (dpx_fault): a register read the
        USB link could not make shows only in the sticky error flag, which is
        how a device that went away is caught when the gaze read itself
        carries on without raising.
        """
        if self._calibrating:
            # The device's own calibration call un-arms the ring for the whole
            # walk, and calibrate() re-arms it when the walk is over. No trial
            # runs meanwhile (the reader is paused, too).
            return None
        problem = recording_problem(self._libdpx, self._tracker)
        fault = dpx_fault(self._libdpx)
        if fault is not None:
            return (
                f"did not answer a register read ({fault}): the USB link or the DATAPixx3 "
                f"stopped responding"
            )
        if problem is not None:
            return f"stopped recording samples into the session's buffer: {problem}"
        return None

    def _gaze_read_fault(self) -> str | None:
        """What the gaze read just left in libdpx's sticky error, in words, or
        None. Called by the reader in the read's own hold of the lock
        (GazeReader read_fault): the read is a USB transfer like any other,
        and a device that went away mid-session shows here first."""
        fault = dpx_fault(self._libdpx)
        if fault is None:
            return None
        return (
            f"did not answer a gaze read ({fault}): the USB link or the DATAPixx3 stopped "
            f"responding"
        )

    def simulate_dropout(self) -> str:
        """Optional capability (protocol.py), for ``alhazen check-rig`` only:
        switch the device's free-run sampling off through pypixxlib without
        telling this backend — what another program taking the device over
        does — so the check can prove recording_fault() notices that the
        device stopped recording."""
        if not self._recording:
            raise TrackerError("simulate_dropout() needs an open recording: start_trial() first")
        disable = getattr(self._libdpx, "TPxDisableFreeRun", None)
        if disable is None:
            raise TrackerError(
                "this pypixxlib has no TPxDisableFreeRun(), so check-rig cannot stop the "
                "TRACKPixx3's recording to test dropout detection"
            )
        with self._locked("stopping its recording for the dropout check"):
            disable()
            self._libdpx.DPxUpdateRegCache()
            fault = dpx_fault(self._libdpx)
        if fault is not None:
            raise TrackerError(f"the TRACKPixx3 refused to stop recording for the check: {fault}")
        return (
            "TPxDisableFreeRun() through pypixxlib, behind the session's back — the device "
            "stopped recording samples, as it does when another program takes it over"
        )

    @contextlib.contextmanager
    def _locked(self, doing: str) -> Iterator[None]:
        """Hold the device lock on the session's thread, or fail loudly.

        Every device call runs under the lock (GazeReader). A call that never
        returns holds it forever — and a plain ``with lock`` behind it hangs
        the session. Here the wait is LOCK_TIMEOUT_S, far past any normal
        hold, and then a TrackerError says what was waiting.
        """
        if not self._device_lock.acquire(timeout=LOCK_TIMEOUT_S):
            raise TrackerError(
                f"the TRACKPixx3 did not answer within {LOCK_TIMEOUT_S:g} s while {doing}: a "
                f"device call is stuck (the gaze reader's, most likely) — the USB link or the "
                f"DATAPixx3 stopped responding"
            )
        try:
            yield
        finally:
            self._device_lock.release()

    def get_gaze(self) -> GazeSample | None:
        """Newest sample for the configured eye, or None.

        None means "no verifiable position": the eye is not being tracked, or
        (with ``eye: average``) one of the two is not — or the device holds
        no calibration, in which case nothing it reports is a position at
        all. All are routine for the phases, which decide what a gap means;
        this method never guesses. :meth:`gaze_status` says which it was.

        The calibration gate uses the state read at configure() and after
        each calibrate(), not a device round trip per frame: the polynomial
        cannot change between those two moments.
        """
        reader = self._reader
        if reader is None:
            raise TrackerError("get_gaze() before configure(): the tracker is not recording")
        if not reader.running:
            reader.read_now()  # no thread (tests, synchronous callers): read here
        stamped = reader.latest_stamped()
        if stamped is None:
            return None  # nothing has been read yet
        gaze, seq = stamped.report, stamped.seq
        now = self._clock.now()
        if now - stamped.read_t > self._gaze_stale_s:
            # The reader is behind: a stalled USB call, no position for now.
            # During a trial the dropout check has already ended it by this
            # age (GAZE_STALE_S); this is for the calls outside one.
            return None
        if stamped.time_base == TIME_BASE_DEVICE_SAMPLE and now - stamped.t > self._max_age_s:
            # Read in time, but the sample itself is old: where the eye was
            # then is not where it is now (eyetracker.max_sample_age_ms).
            self._ages.n_missing_by_age += 1
            return None
        if self._calibrated is False:
            # Whatever the array holds, it is not a gaze position. Said once
            # per uncalibrated stretch — loud, but not once per frame.
            if not self._warned_uncalibrated:
                self._warned_uncalibrated = True
                log.warning(
                    "get_gaze(): the TRACKPixx3 has no calibration, so there is no gaze "
                    "position to report (%s). Calibrate before the trials that need it.",
                    "the camera sees the eye"
                    if eye_in_raw(gaze.raw, self._camera_eye)
                    else "and no eye is in the camera image",
                )
            return None
        chosen = select_eye(gaze.screen, self._camera_eye)
        if chosen is None:
            return None
        # The device speaks CENTERED, y-up px; every GazeSample in alhazen is
        # SCREEN px, y-down (protocol.py). Convert here, once, at this
        # boundary, so nothing downstream has to know which backend produced
        # a sample.
        gx, gy = self._screen.centered_to_screen(*chosen)
        # ``t`` is the sample's own time where the device gave one and the
        # clock fit could map it (time_base says), else when the reader took
        # this report; never now. A frame that finds no newer read gets the
        # same report with the same time, so it reads as the repeat it is
        # (protocol.py, GazeSample.t). ``seq`` is the report's number, which
        # a new read of the same device data does not advance: a read time
        # is new on every read.
        return GazeSample(
            gx=gx,
            gy=gy,
            t=stamped.t,
            seq=seq,
            time_base=stamped.time_base,
            t_read=stamped.read_t,
        )

    def send_message(self, text: str) -> None:
        """Record one marker against BOTH clocks.

        The EyeLink writes messages into the EDF, so an EDF carries its own
        alignment to the task. Nothing can be written into the TRACKPixx3's
        sample stream, so the alignment is recorded beside it instead: each
        message is stamped with the device clock (the one the sample file's
        timestamps are on) and the session clock (the one every event, flip
        and command is on) read at the same moment. Those pairs are what let
        an analysis put the two files together.

        Errors are not caught (invariant 6): if the device stops answering,
        the samples being written are losing their alignment marks, which
        must abort loudly rather than produce a session that only looks
        recorded. A device call stuck on the lock raises too, after
        LOCK_TIMEOUT_S, instead of hanging the session.

        One exception: right after a dropout on this trial, when the engine's
        own TRIAL_END is on its way here from a device the dropout already
        explains. Raising then would end the session inside the trial's own
        bookkeeping and lose its row. The message is logged instead, and left
        out of the record: a mark with no device time cannot align anything,
        and one written with a guess would pull the analysis's clock fit off
        (analysis/io/viewpixx.py fit_clock). The next start_trial() refuses
        to go on if the device still does not answer.
        """
        self._stamp_message(text, None)

    def send_event_message(
        self, text: str, *, trial_index: int, event_index: int, event_t: float
    ) -> None:
        """``send_message`` for a task event, recording beside the text what
        the message is about (devices/eyetracker/messages.py): the trial, the
        event's number, and the event's own time on the session clock — the
        flip's, for an event queued on a flip. The message is stamped after
        that flip, so ``session_time_s`` is later than ``event_time_s`` by
        however long the frame's bookkeeping took; the event's time is the
        one an analysis measures from (analysis/io/viewpixx.py event_times).
        """
        self._stamp_message(text, (trial_index, event_index, event_t))

    def _stamp_message(self, text: str, mark: tuple[int, int, float] | None) -> None:
        try:
            with self._locked(f"stamping message {text!r}"):
                # The session clock on either side of the device's answer:
                # the device latched its time somewhere between the two.
                before = self._clock.now()
                device_time = float(self._tracker.getTime())
        except Exception as e:  # pypixxlib's exception type cannot be named off the rig
            if self._dropout is None:
                raise
            log.warning(
                "TRACKPixx3 message %r at session time %.6f is left out of the message record: "
                "the device did not answer (%s) after this trial's dropout (%s)",
                text,
                self._clock.now(),
                e,
                self._dropout,
            )
            return
        self._messages.append((device_time, self._clock.now(), text))
        self._message_marks.append(mark)
        fit = self._clock_fit
        self._message_stamps.append(
            (before, fit.to_session(device_time) if fit is not None else None)
        )

    def draw_host_overlay(self, shapes: list[HostShape]) -> None:
        # No operator display exists to draw on. The device *can* put its eye
        # image on a monitor (showOverlay), but that monitor is the subject's
        # own screen — drawing fixation windows there would put them in front
        # of the subject, mid-trial.
        return

    # ------------------------------------------------------------------
    # Teardown
    # ------------------------------------------------------------------

    def _drain_buffer(self) -> None:
        """Append everything the device has buffered since the last drain.

        Not an optimisation. The DATAPixx3 buffers samples in a fixed-size
        ring, and a session longer than that ring silently overwrites its own
        oldest samples. Draining every trial is what keeps the written file
        complete.
        """
        if self._samples_path is None:
            return  # configure() never started a recording
        recorder = self._recorder
        batches: list[np.ndarray] = []
        with self._locked("draining its sample buffer"):
            problem = recording_problem(self._libdpx, self._tracker)
            if problem is not None:
                # Draining now would hand the library a read pointer into a
                # ring that is gone, and that call never returns. Re-arm and
                # say what was lost, rather than hang the session.
                log.warning(
                    "the TRACKPixx3's sample ring was reconfigured under the session (a "
                    "calibration does this); recording re-armed, samples since the last "
                    "drain are lost"
                )
                arm_recording(self._libdpx, self._tracker, recorder, problem)
                return
            if recorder is None:
                quietly(self._tracker.saveBufferedData)
                return
            batches = recorder.read()
            fault = dpx_fault(self._libdpx)
        if fault is not None:
            # libdpx's free functions do not raise: a read the device did not
            # answer shows only here, and what it returned is not samples.
            raise TrackerError(f"the TRACKPixx3 did not answer the drain ({fault})")
        self._keep_native(batches)
        try:
            recorder.write(batches)
        except OSError as e:
            # The file, not the device: said, and the session goes on. The
            # frames of this drain are not in the recording.
            lost = sum(len(batch) for batch in batches)
            recorder.problems.append(f"{lost} frames could not be written to the file: {e}")
            log.error(
                "the TRACKPixx3 samples of this drain (%d frames) could not be written to %s: %s",
                lost,
                recorder.path,
                e,
            )

    def _keep_native(self, batches: list[np.ndarray]) -> None:
        """Keep the gaze columns of the frames just drained, dropping the
        oldest batches past NATIVE_KEEP_FRAMES."""
        for batch in batches:
            if len(batch):
                self._native.append(batch[:, _NATIVE_COLUMNS].copy())
        total = sum(len(batch) for batch in self._native)
        while len(self._native) > 1 and total - len(self._native[0]) >= NATIVE_KEEP_FRAMES:
            total -= len(self._native.pop(0))

    def native_samples(self, t_start: float, t_end: float) -> NativeSamples | None:
        """Optional capability (protocol.py): the recording's own samples
        between two session-clock times, for the configured eye, at the
        device's rate.

        The frames are the schedule recording's, drained now so the window
        is complete, and their device timestamps are mapped to the session
        clock by the running fit. None when there is nothing to hand over:
        the legacy recording path (no frames pass through alhazen), no clock
        fit (``sample_time: read``), or no calibration.
        """
        fit = self._clock_fit
        state = fit.state if fit is not None else None
        if self._recorder is None or state is None or self._calibrated is False:
            return None
        self._drain_buffer()
        if not self._native:
            return None
        frames = np.concatenate(self._native)
        t = state.slope * frames[:, 0] + state.intercept
        inside = (t >= t_start) & (t <= t_end)
        frames, t = frames[inside], t[inside]
        lx, ly, rx, ry = frames[:, 1], frames[:, 2], frames[:, 3], frames[:, 4]

        def lost(x: np.ndarray, y: np.ndarray) -> np.ndarray:
            # is_tracking_lost, over arrays.
            return (
                np.isnan(x)
                | np.isnan(y)
                | (np.abs(x) >= TRACKING_LOST_PX)
                | (np.abs(y) >= TRACKING_LOST_PX)
            )

        eye = self._camera_eye
        if eye == "left":
            x, y, gone = lx, ly, lost(lx, ly)
        elif eye == "right":
            x, y, gone = rx, ry, lost(rx, ry)
        else:  # average: both eyes or no position, as select_eye
            x, y, gone = (lx + rx) / 2.0, (ly + ry) / 2.0, lost(lx, ly) | lost(rx, ry)
        period = self._recorder.continuity.period_s
        return NativeSamples(
            t=t,
            x=np.where(gone, np.nan, x),
            y=np.where(gone, np.nan, y),
            rate_hz=(1.0 / period) if period else None,
            time_base=TIME_BASE_DEVICE_SAMPLE,
            source="trackpixx_schedule",
        )

    def _write_messages(self, destination: Path) -> None:
        """Write the two-clock message record beside the samples."""
        with destination.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "device_time_s",
                    "session_time_s",
                    "message",
                    "trial_index",
                    "event_index",
                    "event_time_s",
                    "session_before_s",
                    "fit_session_time_s",
                ]
            )
            # A mark of the backend's own (TRIAL, EYE_USED) reports no event,
            # and a message a test or an older caller appended has no entry.
            marks = [*self._message_marks, *[None] * len(self._messages)]
            stamps = [*self._message_stamps, *[None] * len(self._messages)]
            for message, mark, stamp in zip(self._messages, marks, stamps, strict=False):
                before, fitted = stamp or ("", None)
                writer.writerow(
                    [*message, *(mark or ("", "", "")), before, "" if fitted is None else fitted]
                )

    def shutdown(self, recording_destination: Path | None) -> None:
        """Drain the device, move its recording into the run directory, and
        drop the link.

        A failed move *raises*: the samples file is the only full-rate record
        of the session's eye data, and until this runs it is sitting in a
        scratch directory. Swallowing a failure here is how a completed
        session's eye data quietly stays in a temp folder that the next
        reboot clears.

        A failed last drain raises too — but only after the delivery. A
        device that has stopped answering is exactly when a session ends
        early, and its failure must not keep what IS saved from the run
        directory: the samples of every earlier drain (already on disk) and
        the message record (held in memory, gone with the process).
        """
        if self._tracker is None:
            return  # connect() never ran: nothing was opened
        try:
            if self._reader is not None:
                self._reader.stop()  # before the drain: nothing else may touch the device

            # Held, not raised: the delivery below runs whatever happened here.
            drain_error: Exception | None = None
            try:
                if self._recording:
                    # The session can end mid-trial (quit, abort); stop_trial()
                    # owns the correct close-then-drain sequence, so delegate
                    # rather than re-deriving it here.
                    self.stop_trial()
                self._drain_buffer()
            except Exception as e:  # pypixxlib's exception type cannot be named off the rig
                drain_error = e

            self._log_report()
            try:
                delivered = self._hand_over_recording(recording_destination)
            except Exception:
                # The delivery's own error is the one that propagates (it says
                # where the samples are stranded). The drain's would be lost
                # with it, so it is logged here rather than raised.
                if drain_error is not None:
                    log.error(
                        "the TRACKPixx3's last drain had already failed before the delivery "
                        "did: %s",
                        drain_error,
                    )
                raise

            if drain_error is not None:
                kept = (
                    "Every earlier drain's samples and the message record were still "
                    "delivered to the run directory."
                    if delivered
                    else "No recording was asked for, so nothing else is missing."
                )
                raise TrackerError(
                    f"the TRACKPixx3's last drain failed at teardown ({drain_error}): the "
                    f"samples buffered since the drain before it are not in the recording. "
                    f"{kept}"
                ) from drain_error
        finally:
            # Whatever happened to the files, the device link is released —
            # a held DATAPixx3 blocks the next session from opening it.
            self._release_link()

    def _release_link(self) -> None:
        """Close the tracker, and the DATAPixx3 with it only as the link's
        last holder.

        Alone on the link (the usual rig) this is pypixxlib's own
        ``TRACKPixx3.close()``, exactly as before. With a reward gate or sync
        line still holding the same DATAPixx3, ``DPxClose`` would close the
        device under them (it closes the device, not the tracker), so the
        tracker runs the rest of pypixxlib's close — uninitialise the
        tracker, put the camera to sleep, write the registers — and leaves
        the device open for the last holder to close (devices/vpixx.py).
        """
        link = self._link
        if link is None:
            self._tracker.close()
            return
        if not link.lock.acquire(timeout=LINK_LOCK_TIMEOUT_S):
            # A libdpx call is stuck. Waiting behind it would hang teardown;
            # closing without the lock could interleave with it. Said loudly.
            log.error(
                "the TRACKPixx3 could not be closed: another call into the DATAPixx3 has "
                "not returned in %g s. Unplug and replug the DATAPixx3's USB before the "
                "next session.",
                LINK_LOCK_TIMEOUT_S,
            )
            return
        try:
            if link.release(self):
                self._tracker.close()
            else:
                libdpx = self._libdpx
                try:
                    # pypixxlib's TRACKPixx3.close() without its DPxClose.
                    libdpx.TPxUninitialize()
                    libdpx.TPxSetSleepPictureRequest()
                    libdpx.DPxUpdateRegCache()
                finally:
                    libdpx.DPxClearError()
                log.info(
                    "TRACKPixx3 closed; the DATAPixx3 stays open for the %d other holder(s) "
                    "on its link (reward gate, sync), which close it last",
                    link.holders(),
                )
        finally:
            link.lock.release()

    def _hand_over_recording(self, destination: Path | None) -> bool:
        """Deliver the recording to ``destination``, or discard it when there
        is none. True when a recording was delivered."""
        if self._samples_path is None:
            if self._scratch_dir is not None:
                try:
                    self._scratch_dir.rmdir()
                except OSError as e:
                    log.warning(
                        "the TRACKPixx3 recording setup did not finish; scratch directory "
                        "kept at %s: %s",
                        self._scratch_dir,
                        e,
                    )
                else:
                    self._scratch_dir = None
            return False
        if destination is not None:
            self._deliver_recording(destination)
            return True
        # Nothing asked for the recording: a check (check-rig's dropout test
        # records a second or two), not a session. Removed, and said so,
        # rather than left behind in the temp folder on every checkout.
        log.info("no destination for the TRACKPixx3 recording %s: discarded", self._samples_path)
        self._samples_path = None
        self._discard_scratch_dir()
        return False

    def _deliver_recording(self, destination: Path) -> None:
        """Move the device's CSV, and write the messages, into the run dir.

        ``destination`` is the path the runner hands every backend: the run
        directory's base name with the EyeLink's historical ``.edf`` suffix.
        This backend's recording is not an EDF, so it takes the stem and adds
        its own two files — which is the whole reason the suffix belongs to
        the backend and not to the runner.
        """
        samples_path = self._samples_path
        assert samples_path is not None  # only called when it is not
        samples_target = destination.with_name(f"{destination.stem}_gaze.csv")
        messages_target = destination.with_name(f"{destination.stem}_gaze-messages.csv")
        report_target = destination.with_name(f"{destination.stem}_gaze-report.json")

        # Messages first: they are held in memory and cost nothing to write,
        # so a failure moving the (large) samples file still leaves the
        # session's alignment marks on disk rather than losing both.
        self._write_messages(messages_target)
        # The record of the recording and of the sample times, likewise. A
        # failure to write it is said and never keeps the samples from the
        # run directory.
        try:
            report_target.write_text(
                json.dumps(self.timing_report(), indent=2) + "\n", encoding="utf-8"
            )
        except (OSError, TypeError, ValueError) as e:
            log.error("the TRACKPixx3 report %s could not be written: %s", report_target, e)

        if not samples_path.exists():
            raise TrackerError(
                f"the TRACKPixx3 recording {samples_path} does not exist at teardown, so "
                f"nothing was written to {samples_target}. No eye samples were saved for "
                f"this run; check the DATAPixx3's buffer configuration before running again."
            )
        try:
            # shutil.move, not Path.rename: the scratch directory and the data
            # root are routinely on different filesystems, which rename cannot
            # cross.
            shutil.move(str(samples_path), str(samples_target))
        except OSError as e:
            raise TrackerError(
                f"failed to move the TRACKPixx3 recording {samples_path} to "
                f"{samples_target}: {e}. The samples are still at {samples_path} — copy "
                f"them out before that directory is cleared."
            ) from e
        self._samples_path = None
        self._discard_scratch_dir()

    def timing_report(self) -> dict[str, Any]:
        """What ``<base>_gaze-report.json`` holds: how the samples were
        recorded and what is missing from them, and what time the live gaze
        samples carried (the clock fit, the sample-age distribution, and how
        many kept their read time and why)."""
        recorder = self._recorder
        fit = self._clock_fit
        return {
            "schema_version": GAZE_REPORT_SCHEMA_VERSION,
            "recording": recorder.report()
            if recorder is not None
            else {
                "path": "legacy_csv",
                "note": "written by pypixxlib's TPxSaveToCSV; lost samples and ring "
                "overflow are not counted on this path",
            },
            "sample_time": {
                "configured": self._cfg.sample_time,
                "max_sample_age_ms": self._max_age_s * 1000,
                "max_sample_age_from": "eyetracker.max_sample_age_ms"
                if self._cfg.max_sample_age_ms is not None
                else "the read-age cutoff (unset)",
                "clock_fit": None if fit is None else fit.summary(),
                **self._ages.summary(),
            },
        }

    def _log_report(self) -> None:
        recorder = self._recorder
        if recorder is not None:
            c = recorder.continuity
            level = (
                logging.WARNING
                if c.lost or recorder.overflows or recorder.problems
                else logging.INFO
            )
            log.log(
                level,
                "TRACKPixx3 recording: %d frames at %s Hz over %d drains; %d missing in %d "
                "gaps, %d ring overflows, %d re-arms, %d problems",
                c.frames,
                "?" if not c.period_s else f"{1.0 / c.period_s:.1f}",
                recorder.drains,
                c.lost,
                c.n_gaps,
                len(recorder.overflows),
                len(recorder.rearms),
                len(recorder.problems),
            )
        ages = self._ages.summary()
        age = ages["age_ms"]
        log.info(
            "TRACKPixx3 gaze samples: %d on device time%s, %d on read time, %d reads "
            "missing by age",
            ages["samples_on_device_time"],
            "" if age is None else f" (age mean {age['mean']:.1f} ms, max {age['max']:.1f} ms)",
            ages["samples_on_read_time"],
            ages["reads_missing_by_age"],
        )

    def _discard_scratch_dir(self) -> None:
        """Remove the scratch directory, once its file is safely elsewhere.

        Best effort, and loud about it: a leftover temp directory is untidy,
        never a data loss, so it must not turn a successful teardown into a
        failed one.
        """
        if self._scratch_dir is None:
            return
        try:
            shutil.rmtree(self._scratch_dir)
        except OSError as e:
            log.warning(
                "could not remove the tracker's scratch directory %s: %s", self._scratch_dir, e
            )
        self._scratch_dir = None
