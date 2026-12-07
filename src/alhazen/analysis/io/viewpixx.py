"""Reading a ViewPixx (TRACKPixx3) run's eye data, and putting it on the
session clock.

This module exists because a ViewPixx run has no EDF. The EyeLink writes its
messages *into* the sample stream, so an EDF carries its own alignment between
task time and sample time, and :mod:`alhazen.analysis.io.eyelink` can hand
back both together. Nothing can be written into the TRACKPixx3's stream, so
the backend records the alignment beside it instead: every task event is
stamped on the device clock and the session clock at the same moment, in
``<base>_gaze-messages.csv`` (devices/eyetracker/viewpixx.py).

So the alignment here is a **fit**, not a lookup — and a fit that is not tight
is not an alignment. :func:`fit_clock` reports its residual and refuses one
that is worse than a sample period: a drifting or nonlinear residual means the
two clocks were not measuring the same time, and every latency and every
landing time downstream would be quietly wrong.

**The column names are the device's, captured from a real recording.** The
header a TRACKPixx3 writes is ``REAL_HEADER`` below, verbatim: the values are
", "-separated, so every name after the first carries a leading space and the
first a tab, and ``Right Fixaion`` is VPixx's own typo. ``DEFAULT_COLUMNS``
maps this module's names onto those, and the match is case- and
separator-insensitive, so the whitespace never matters — but the *words* do:
an earlier guess (``Time``, ``LeftEyeX``) passed every test written against
fixtures that used the guessed names and could not open a real file. The
fixture in ``tests/fixtures/trackpixx3/`` is the real header, for that reason.

**Which eye is which.** The file's ``Left ...`` and ``Right ...`` columns are
VPixx's names, and VPixx's left and right are the sides of the camera image
(the camera eye), not the subject's eyes. On a rig whose camera faces the
subject the file's ``Left`` columns are the subject's RIGHT eye (the rig
measurement of 3 December 2026, a tabletop TRACKPixx3 rig;
docs/eye-tracker.md, "Which eye is which on a TRACKPixx3"). The rig file says
which it is (``eyetracker.camera_left_is``) and every trial records it:

- ``EYE_USED <eye> file:<Left|Right|Left+Right>``: the rig's ``eye`` and the
  columns the session read. The ``file:`` word decides which columns
  :func:`read_run` reads.
- ``SUBJECT_EYES file:Left=right file:Right=left`` (or ``file:Left=left
  file:Right=right``, or ``unknown``): which of the subject's eyes each side
  of the file is. :func:`read_run` reports the subject's eye read
  (``GazeRecording.subject_eye``) from it, and :func:`read_run_binocular`
  names its ``left_*`` and ``right_*`` columns by the subject's eyes.
- ``CALIBRATED_EYE <eye> file:<Left|Right>`` (monocular runs): the side of
  the file that was calibrated. The two-word form of earlier runs names the
  file's side by its eye word.

A run without ``SUBJECT_EYES``, or with ``unknown``, does not say whose eyes
its columns are. ``read_run_binocular(camera_left_is=...)`` states it for
such a run; without it the columns keep the file's names, the recording says
its names are the camera's, and a WARNING says the sign of left minus right
is not known. An explicit ``read_run(eye=...)`` always names the file's own
side, and :func:`file_columns` takes a side of the file.

An ``EYE_USED`` mark without the ``file:`` word was written before 2.2.1,
when the live backend read the device's gaze report left eye first while the
device puts the right eye first (devices/eyetracker/viewpixx.py,
``NATIVE_EYE_ORDER``, has the evidence): such a run's ``left`` tracked the
file's ``Right`` columns and its ``right`` the ``Left`` ones, and it is read
that way, with an INFO line saying so.

**Which way is up has now been measured.** The backend hands the device its
calibration targets in centered px with y up (the frame PsychoPy draws in),
and the device's polynomial maps raw eye vectors onto the frame the targets
were given in — so ``Left/Right Screen X/Y`` should be centered px, y up.
That is no longer only an argument. A calibrated accuracy check on the rig
(``--mode measure``, 2026-09-09) reports each target's position and the gaze
measured at it, and those gaze numbers *are* the device's own output: the
backend converts device→screen with ``Screen.centered_to_screen`` and the
check converts back with ``screen_to_centered``, which are exact inverses. At
a target on the screen's centre the device returned (1, 32) px; at targets
±293 px from it, (-293, 305), (299, 301), (-279, -274) and (300, -270), for
errors of 0.26 to 0.87 degrees. A top-left, y-down device would have answered
the centre target with roughly (960, 540) and every error would have been
tens of degrees.

``gaze_frame`` stays, because a recording calibrated by some other tool — one
that handed the device top-left-origin targets — is in the other frame, and
that is a fact about the recording rather than about the hardware. Reading
the wrong one is the quietest mistake available here: every position shifts
by half a panel while staying a tight, plausible-looking cluster, so nothing
downstream raises and every landing is wrong. :func:`read_run` therefore
checks how much of a run's tracked gaze falls outside the panel it was
recorded on, and refuses a run where most of it does.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
import yaml
from pydantic import ValidationError

from alhazen.analysis.io.drift import correction_at, correction_timeline
from alhazen.config.models import MonitorConfig
from alhazen.devices.eyetracker.eye_naming import (
    CAMERA_LEFT_IS,
    CAMERA_NAMING,
    SUBJECT_NAMING,
    camera_eye_of,
    subject_eye_of,
)
from alhazen.devices.eyetracker.trackpixx_recording import Continuity
from alhazen.devices.eyetracker.viewpixx import (
    RECORDED_COLUMNS,
    is_tracking_lost,
    parse_calibrated_eye,
    parse_eye_used,
    parse_subject_eyes,
)
from alhazen.display.screen import Screen
from alhazen.errors import DataError

log = logging.getLogger(__name__)

# One real TRACKPixx3 header, exactly as the device wrote it (pypixxlib 1.9.2,
# ``TPxSaveToCSV``). Kept so DEFAULT_COLUMNS can be resolved against the
# genuine article in a test, and so the synthetic fixtures write what the
# device writes rather than what the reader would like.
REAL_HEADER: tuple[str, ...] = (
    "Timestamp",
    "\tLeft Screen X",
    " Left Screen Y",
    " Left Pupil Diameter",
    " Right Screen X",
    " Right Screen Y",
    " Right Pupil Diameter",
    " Digital In",
    " Left Blink",
    " Right Blink",
    " Digital Out",
    " Left Fixation",
    " Right Fixaion",
    " Left Eye Saccade",
    " Right Eye Saccade",
    " MessageCode",
    " Left X Vector",
    " Left Y Vector",
    " Right X Vector",
    " Right Y Vector",
    " SoftState",
    " SoftStateStart",
)

# Every per-eye column a TRACKPixx3 recording holds, by side and by this
# module's name for the quantity. Spelled as REAL_HEADER spells them, leading
# whitespace aside, and that includes VPixx's ``Right Fixaion``: the column
# match forgives case and separators, not letters.
_FILE_EYE_COLUMNS: dict[str, dict[str, str]] = {
    "left": {
        "screen_x": "Left Screen X",
        "screen_y": "Left Screen Y",
        "pupil": "Left Pupil Diameter",
        "blink": "Left Blink",
        "fixation": "Left Fixation",
        "saccade": "Left Eye Saccade",
        "x_vector": "Left X Vector",
        "y_vector": "Left Y Vector",
    },
    "right": {
        "screen_x": "Right Screen X",
        "screen_y": "Right Screen Y",
        "pupil": "Right Pupil Diameter",
        "blink": "Right Blink",
        "fixation": "Right Fixaion",
        "saccade": "Right Eye Saccade",
        "x_vector": "Right X Vector",
        "y_vector": "Right Y Vector",
    },
}


def file_columns(side: str) -> dict[str, str]:
    """The recording's own column names for one side of it, ``left`` or
    ``right``.

    Each per-eye quantity (``screen_x``, ``screen_y``, ``pupil``,
    ``blink``, ``fixation``, ``saccade``, ``x_vector``, ``y_vector``) maps to
    the column the device wrote it in: ``file_columns("right")["saccade"]``
    is ``"Right Eye Saccade"``. The side is the file's own word, VPixx's
    name for a side of the camera image, which is what :func:`read_run`'s
    ``eye`` means; it is not the subject's eye. For code that reads one of
    the device's own columns directly — its saccade or fixation flags —
    beside the samples the readers return: ``GazeRecording.eye`` is the side
    to pass for a monocular read, and ``BinocularRecording.file_side(eye)``
    for one of a binocular recording's eyes, so the flags come from the
    channel the samples did.

    ``average`` is refused rather than answered: it is the mean of both
    sides and has no columns of its own. The dict is a new one on every
    call, so changing it cannot change what the readers read.
    """
    columns = _FILE_EYE_COLUMNS.get(side)
    if columns is None:
        raise DataError(
            f"file_columns() takes a side of the recording, 'left' or 'right'; got {side!r}. "
            f"'average' is the mean of both sides and has no columns of its own."
        )
    return dict(columns)


# How this module names the columns it needs, mapped to the device's own
# names. Overridable per call (``columns=``) for a firmware that renames one;
# the mapping fails loudly, naming both sides, when a name is not found.
DEFAULT_COLUMNS: dict[str, str] = {
    "device_time_s": "Timestamp",
    "left_x_px": file_columns("left")["screen_x"],
    "left_y_px": file_columns("left")["screen_y"],
    "right_x_px": file_columns("right")["screen_x"],
    "right_y_px": file_columns("right")["screen_y"],
}

# Read when the file has them, left out of the samples when it does not: the
# device writes them, but a recording made by another tool may not, and
# neither the clock fit nor a position depends on them.
OPTIONAL_COLUMNS: dict[str, str] = {
    "left_blink": file_columns("left")["blink"],
    "right_blink": file_columns("right")["blink"],
    "left_pupil": file_columns("left")["pupil"],
    "right_pupil": file_columns("right")["pupil"],
}

# Which side of the file an EYE_USED mark WITHOUT a ``file:`` word names. Such
# a mark was written before 2.2.1, by a live backend that read the device's
# gaze report left eye first while the device puts the right eye first
# (devices/eyetracker/viewpixx.py, NATIVE_EYE_ORDER): its ``left`` tracked the
# channel the file calls Right, and its ``right`` the one it calls Left. On the
# amodal-averaging pilot (EYE_USED left) the online gaze matches the file's
# Right Screen X/Y to a median 0.049 degrees over 128 completed trials, and
# its Left Screen X/Y only to 1.46. ``average`` is both either way.
_PRE_2_2_1_MARK_SIDE: dict[str, str] = {"left": "right", "right": "left", "average": "average"}

MESSAGE_COLUMNS = ("device_time_s", "session_time_s", "message")

# How much of a run's tracked gaze may sit outside the panel before the frame
# it was read in is in doubt. A subject looks away and a calibration
# extrapolates a little past the edges, so a few percent is ordinary; a
# quarter of a run is not, and reading the wrong frame puts most of a run
# there — offset by half a panel, and no less tightly clustered for it.
OFF_PANEL_WARN = 0.02
OFF_PANEL_REFUSE = 0.25

# The frame the device's ``Screen X/Y`` columns are in. ``centered_y_up`` is
# what a TRACKPixx3 calibrated by this backend reports, measured on the rig
# (module docstring); ``screen_y_down`` is the frame a GazeSample carries, for
# a recording calibrated by another tool that handed the device
# top-left-origin targets.
GazeFrame = Literal["centered_y_up", "screen_y_down"]


@dataclass(frozen=True)
class ClockFit:
    """The affine map from the device's clock to the session's.

    ``max_residual_s`` is the headline number: it is how far the worst
    alignment mark sits from the fitted line, and therefore the honest error
    bar on every time this module produces.
    """

    slope: float
    intercept: float
    max_residual_s: float
    n_marks: int
    # Marks left out of the fit as stamping delays (see fit_clock). Zero for
    # a run where every mark sat on the line.
    n_dropped: int = 0

    def to_session(self, device_time_s: np.ndarray | float) -> np.ndarray:
        return self.slope * np.asarray(device_time_s, dtype=float) + self.intercept


class RecordingViews:
    """The views every ViewPixx recording offers over its samples table.

    A plain mixin rather than a dataclass base, deliberately: the recordings
    below declare their own fields, and inheriting them from here would fix
    their order for anyone who ever constructed one positionally. What is
    shared is behavior, not layout.
    """

    samples: pd.DataFrame
    messages: pd.DataFrame

    @property
    def sample_rate_hz(self) -> float:
        """The device's rate, from its own timestamps."""
        # The same step rule the reader used to accept the file
        # (_sample_period_s), so the rate reported and the period the clock
        # fit was toleranced against cannot disagree.
        return 1.0 / _median_positive_step_s(self.samples["t_device"].to_numpy(dtype=float))

    def between(self, t0: float, t1: float) -> pd.DataFrame:
        """The samples with ``t0 <= t_session < t1``."""
        t = self.samples["t_session"]
        return self.samples[(t >= t0) & (t < t1)]

    def trial_spans(self) -> pd.DataFrame:
        """One row per trial segment the backend opened: ``trial_index``,
        ``status`` (the ``attempt N`` the backend wrote), ``t_start`` and
        ``t_end`` on the session clock.

        A segment starts at its ``TRIAL <index> <status>`` mark and ends at
        the ``trial_end`` mark that follows it — or, for a trial the session
        left without one (a quit, a crash), at the next trial's start, or at
        the last sample. Every trial the tracker was told about gets a row,
        including re-served attempts, so a trial index can appear twice.
        """
        indices: list[int] = []
        statuses: list[str] = []
        starts: list[float] = []
        ends: list[float | None] = []
        if len(self.messages):
            texts = self.messages["message"].astype(str)
            times = self.messages["session_time_s"].to_numpy(dtype=float)
            trial_mask = texts.str.startswith("TRIAL ")
            positions = np.flatnonzero(trial_mask)
            marks = texts[trial_mask]
            indices = marks.map(lambda text: _trial_index(text, "the messages table")).tolist()
            statuses = marks.str.split(n=2).str[2].fillna("").tolist()
            starts = times[positions].tolist()
            boundaries = np.flatnonzero(trial_mask | texts.eq("trial_end"))
            # The next trial start or trial_end closes each trial.
            next_positions = np.searchsorted(boundaries, positions, side="right")
            closed = next_positions < len(boundaries)
            end_times = np.full(len(positions), np.nan)
            end_times[closed] = times[boundaries[next_positions[closed]]]
            if len(positions) and not closed[-1] and len(self.samples):
                end_times[-1] = float(self.samples["t_session"].iloc[-1])
            ends = end_times.tolist()
        return pd.DataFrame(
            {"trial_index": indices, "status": statuses, "t_start": starts, "t_end": ends},
            columns=["trial_index", "status", "t_start", "t_end"],
        )


@dataclass(frozen=True)
class GazeRecording(RecordingViews):
    """One run's eye data for a single eye, ready to analyse.

    ``samples`` columns: ``t_session`` (seconds, the same clock as every event
    and flip in the run), ``t_device`` (the device's own clock, kept for
    cross-checking), ``x_dva``/``y_dva`` (degrees, relative to the screen
    centre, y up) and ``tracked`` (False where the device reported no eye or
    flagged a blink); ``pupil`` when the file carried a pupil diameter for the
    eye read. Lost samples are kept as rows with NaN positions rather than
    dropped: a blink is a *gap at a known time*, and deleting it would let a
    velocity differentiator interpolate straight across it and invent a
    saccade.

    **Drift corrections.** ``x_dva``/``y_dva`` are the positions the session
    acted on: the device's, plus the drift correction in force at each
    sample (:func:`read_run`, ``drift``). ``x_dva_raw``/``y_dva_raw`` are the
    device's own, and ``drift_x_dva``/``drift_y_dva`` what was added on that
    row (zero where nothing was), so ``x_dva == x_dva_raw + drift_x_dva`` on
    every row. ``drift`` is the corrections' timeline and ``drift_applied``
    whether they were applied. A run with no drift correction reads exactly
    as it always did.

    ``eye`` is the side read, in the file's own words (``right`` is the
    ``Right ...`` columns): the camera eye. ``subject_eye`` is the subject's
    eye that side is, from the run's ``SUBJECT_EYES`` marks, and None when
    the run does not say (the module docstring has both).
    """

    samples: pd.DataFrame
    messages: pd.DataFrame
    fit: ClockFit
    screen: Screen
    eye: str
    gaze_frame: GazeFrame
    # Every change of the session's drift correction (analysis/io/drift.py
    # correction_timeline), and whether ``x_dva``/``y_dva`` carry it.
    drift: pd.DataFrame = field(default_factory=lambda: correction_timeline(None))
    drift_applied: bool = False
    # The subject's eye read: left, right or average; None when the run does
    # not say which of the subject's eyes each side of the file is.
    subject_eye: str | None = None


@dataclass(frozen=True)
class BinocularRecording(RecordingViews):
    """One run's eye data with **both** eyes kept, from
    :func:`read_run_binocular`.

    ``samples`` carries the same ``t_session`` and ``t_device`` as the
    monocular form, then each eye's own columns: ``left_x_dva``,
    ``left_y_dva``, ``left_tracked``, ``left_pupil`` and the four ``right_``
    equivalents. Degrees from the screen centre with y up, exactly as
    :class:`GazeRecording` uses them, so a reader who knows one knows the
    other.

    **Whose left and right.** ``eye_naming`` says it. ``"subject"``:
    ``left_*`` is the subject's left eye and ``right_*`` the right, because
    the run says which side of the file each is (its ``SUBJECT_EYES`` marks;
    ``naming_source`` is ``"run"``) or the caller did
    (``read_run_binocular(camera_left_is=...)``; ``"caller"``). ``"camera"``:
    neither said, and ``left_*`` and ``right_*`` are the file's ``Left`` and
    ``Right`` columns, the sides of the camera image (``naming_source`` is
    None). ``file_sides`` maps each eye here to the side of the file it was
    read from; ``file_columns(recording.file_side("left"))`` are the device's
    own columns for this recording's left eye.

    **Two tracked flags, never one.** A single flag meaning "both eyes" would
    be a different predicate wearing the same name, and it would hide the case
    it is most important to see: one eye lost while the other is tracked. That
    case is neither hypothetical nor cheap. Measured on 500 samples with the
    left eye lost for 50 of them, encoding loss *only* as NaN leaves a version
    estimate (the mean of the two eyes) undefined for those 50 as well,
    because ``(finite + nan) / 2`` is nan — so the surviving eye's answer to
    "where was the subject looking" is discarded silently. A lost eye's
    position is NaN here, which makes naive arithmetic fail loudly rather than
    use a stale value; the boolean is what makes the loss *addressable*, so a
    consumer can tell one eye lost from both without recomputing finiteness
    for itself.

    **Vergence is not a column**, on purpose. It is ``left_x_dva -
    right_x_dva`` (positive for convergence, which follows from the frame) and
    computing it is one line — but its absolute value carries the subject's
    tonic vergence and both eyes' calibration offsets, so it means nothing
    until it is baseline-subtracted against a window the experiment defines. A
    column here would invite somebody to plot it raw. "Positive for
    convergence" holds when ``eye_naming`` is ``"subject"``. With
    ``"camera"`` the sign is not known: on a rig whose camera faces the
    subject the file's ``Left`` columns are the subject's right eye, and the
    difference has the opposite sign (docs/eye-tracker.md, "Which eye is
    which on a TRACKPixx3").
    """

    samples: pd.DataFrame
    messages: pd.DataFrame
    fit: ClockFit
    screen: Screen
    gaze_frame: GazeFrame
    # Whose left and right the columns are ("subject" or "camera"), who said
    # so ("run", "caller" or None), what was said (``camera_left_is``, None
    # when nobody did), and the side of the file each eye was read from.
    eye_naming: str = CAMERA_NAMING
    naming_source: str | None = None
    camera_left_is: str | None = None
    file_sides: dict[str, str] = field(default_factory=lambda: {"left": "left", "right": "right"})

    def file_side(self, eye: str) -> str:
        """The side of the file (``left`` or ``right``, for
        :func:`file_columns`) this recording's ``eye`` was read from."""
        if eye not in self.file_sides:
            raise DataError(f"a binocular recording has a left and a right eye, not {eye!r}")
        return self.file_sides[eye]


@dataclass(frozen=True)
class _Loaded:
    """A recording's file-level facts, before any eye is chosen.

    Everything here is shared by both readers, and it is the half that has
    been checked against a file a device really wrote: the header mapping,
    the clock fit, the device's own timestamps.
    """

    frame: pd.DataFrame
    mapping: dict[str, str]
    optional: dict[str, str]
    messages: pd.DataFrame
    messages_path: Path
    screen: Screen
    fit: ClockFit
    device_t: np.ndarray
    samples_path: Path


def _load_run(
    run_dir: str | Path, columns: dict[str, str] | None, max_residual_s: float | None
) -> _Loaded:
    """Open a run directory and do everything that does not depend on which
    eye is being read."""
    run_dir = Path(run_dir)
    samples_path = _one_file(run_dir, "*_gaze.csv")
    messages_path = _one_file(run_dir, "*_gaze-messages.csv")

    messages = _read_messages(messages_path)
    screen = _screen_from_snapshot(run_dir)

    frame = pd.read_csv(samples_path)
    mapping = _resolve_columns(frame, {**DEFAULT_COLUMNS, **(columns or {})}, samples_path)
    optional = _resolve_columns(frame, OPTIONAL_COLUMNS, samples_path, required=False)

    # Sample period, needed both to set the residual tolerance and to report
    # the rate. Taken from the device's own timestamps rather than assumed:
    # the TRACKPixx3 runs at whatever rate VPixx's tools left it at.
    device_t = frame[mapping["device_time_s"]].to_numpy(dtype=float)
    period_s = _sample_period_s(device_t, samples_path)
    # `is None`, not `or`: an explicit 0.0 is a (strict) tolerance the caller
    # asked for, and `or` would have quietly swapped it for the sample period.
    tolerance_s = period_s if max_residual_s is None else max_residual_s
    fit = fit_clock(messages, tolerance_s=tolerance_s)
    # Said on every read, not only when something went wrong. The worst
    # residual is the honest error bar on every session time this reader
    # produces — every latency, every event alignment, every saccade onset
    # measured against a stimulus — and it was computed and then thrown away.
    # A number nobody sees cannot be used, and "the fit passed" is not the
    # same fact as "the fit was tight to a tenth of a millisecond".
    log.info(
        "clock fit over %d alignment marks: worst residual %.3f ms, %d mark(s) dropped. "
        "Every session time in this run carries that as its floor.",
        fit.n_marks,
        fit.max_residual_s * 1000,
        fit.n_dropped,
    )
    return _Loaded(
        frame=frame,
        mapping=mapping,
        optional=optional,
        messages=messages,
        messages_path=messages_path,
        screen=screen,
        fit=fit,
        device_t=device_t,
        samples_path=samples_path,
    )


def _eye_in_dva(
    loaded: _Loaded, eye: str, gaze_frame: GazeFrame, check_bounds: bool
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]:
    """One eye as degrees from the screen centre: (x, y, tracked, pupil).

    The frame conversion and the bounds check live here so that both readers
    get them, and get them identically — a binocular run read in the wrong
    frame is wrong in exactly the way a monocular one is.
    """
    x_px, y_px, tracked, pupil = _select_eye(loaded.frame, loaded.mapping, loaded.optional, eye)
    screen = loaded.screen
    if gaze_frame == "screen_y_down":
        x_px = x_px - screen.width_px / 2.0
        y_px = screen.height_px / 2.0 - y_px
    elif gaze_frame != "centered_y_up":
        raise DataError(
            f"gaze_frame must be 'centered_y_up' or 'screen_y_down', got {gaze_frame!r}"
        )
    # Unconditional: an empty recording is worth a word whatever the caller
    # thinks about the panel's edges.
    _warn_if_nothing_tracked(tracked, loaded.samples_path, eye)
    if check_bounds:
        _check_on_panel(x_px, y_px, tracked, screen, gaze_frame, loaded.samples_path, eye)
    return (
        np.where(tracked, screen.px2deg_array(x_px), np.nan),
        np.where(tracked, screen.px2deg_array(y_px), np.nan),
        tracked,
        None if pupil is None else np.where(tracked, pupil, np.nan),
    )


def _samples_or_raise(data: dict[str, np.ndarray], samples_path: Path) -> pd.DataFrame:
    """The samples table, refused if the clock fit left it out of order."""
    samples = pd.DataFrame(data)
    if not samples["t_session"].is_monotonic_increasing:
        raise DataError(
            f"{samples_path} timestamps are not increasing after the clock fit; the "
            f"file is out of order or two recordings were concatenated"
        )
    return samples


def read_run(
    run_dir: str | Path,
    eye: str | None = None,
    columns: dict[str, str] | None = None,
    max_residual_s: float | None = None,
    gaze_frame: GazeFrame = "centered_y_up",
    check_bounds: bool = True,
    drift: Literal["apply", "raw"] = "apply",
) -> GazeRecording:
    """Read a run directory's ViewPixx eye data onto the session clock.

    ``eye`` names a side of the recording in the file's own words — ``left``
    is the ``Left ...`` columns, always — or ``average``. Left out, it is
    whatever the session actually tracked, which the backend wrote into the
    message stream every trial as its ``EYE_USED`` mark. Reading it from the
    data rather than from a config is deliberate: the config may have been
    edited since, and before 2.2.1 the config's ``left`` meant the file's
    ``Right`` columns. A mark written from 2.2.1 on names the columns
    (``EYE_USED left file:Left``) and is read as it says; one without the
    ``file:`` word is read through the old naming, with an INFO line saying
    which columns were read and why (module docstring). ``average`` is the
    mean of the two eyes where both were tracked, and a gap where either was
    not — the same rule the live backend applies (devices/eyetracker/
    viewpixx.py ``select_eye``), so online and offline never disagree about a
    sample.

    **This returns one eye.** The device always records both, and for most
    experiments one of them is the measurement; for a binocular one it is not
    a reduced version of the measurement but none of it — vergence is the
    difference between the eyes, and ``average`` is not vergence either. Use
    :func:`read_run_binocular` for that.

    ``check_bounds`` refuses a run whose tracked gaze mostly falls outside the
    panel, which is what reading the wrong ``gaze_frame`` looks like. Pass
    False for a recording that genuinely sits off-panel — and only once that
    is established, because the failure it guards against produces data that
    looks entirely reasonable.

    ``drift`` is what is done with the session's drift corrections, which
    the device's file does not hold (analysis/io/drift.py). ``"apply"``, the
    default, adds the correction in force at each sample, read from the
    run's ``_events.csv``, so ``x_dva``/``y_dva`` are what the session's
    fixation windows saw; ``"raw"`` leaves them the device's, as this reader
    returned them before review 2.3. Either way ``x_dva_raw``/``y_dva_raw``
    hold the device's positions and ``drift_x_dva``/``drift_y_dva`` what was
    added on each row. A correction is the session's for the eye it tracked
    online: read with another ``eye``, nothing is added (and an INFO line
    says so). A run with no events table has no corrections to read: said
    with a WARNING, and returned raw.
    """
    if drift not in ("apply", "raw"):
        raise DataError(f"drift must be 'apply' or 'raw', got {drift!r}")
    loaded = _load_run(run_dir, columns, max_residual_s)
    session_eye: str | None = None
    try:
        session_eye = _eye_used(loaded.messages, loaded.messages_path)[0]
    except DataError:
        if not eye:
            raise
    if not eye:
        eye, why = _eye_used(loaded.messages, loaded.messages_path)
        if why is not None:
            # Said on every read of such a run, once: the side read is not the
            # word its mark says, and whoever reads the result should know.
            log.info(why)
    if eye not in ("left", "right", "average"):
        raise DataError(f"eye must be 'left', 'right' or 'average', got {eye!r}")
    calibrated = _calibrated_eye(loaded.messages, loaded.messages_path)
    if calibrated is not None and eye != calibrated:
        raise DataError(
            f"{loaded.messages_path.name}: this run was MONOCULAR (CALIBRATED_EYE, the "
            f"file's {RECORDED_COLUMNS[calibrated]} columns): only that side of the file "
            f"was calibrated, so the file's {RECORDED_COLUMNS.get(eye, eye)} positions are "
            f"not gaze. Read eye={calibrated!r}."
        )
    stated = _subject_eyes(loaded.messages, loaded.messages_path)
    if len(stated) > 1:
        log.warning(
            "%s: its SUBJECT_EYES marks change within the run, so which of the subject's "
            "eyes was read is not known",
            loaded.messages_path.name,
        )
    run_says = next(iter(stated)) if len(stated) == 1 else None

    x_dva, y_dva, tracked, pupil = _eye_in_dva(loaded, eye, gaze_frame, check_bounds)
    t_session = loaded.fit.to_session(loaded.device_t)
    timeline = _drift_timeline(Path(run_dir))
    applied = drift == "apply" and len(timeline) > 0
    if applied and session_eye is not None and eye != session_eye:
        log.info(
            "%s: the session's drift corrections were measured on the %s eye; the %s eye "
            "is read without them",
            loaded.samples_path.name,
            session_eye,
            eye,
        )
        applied = False
    drift_x: np.ndarray = np.zeros(len(t_session))
    drift_y: np.ndarray = np.zeros(len(t_session))
    if applied:
        dx_px, dy_px = correction_at(timeline, t_session)
        if loaded.screen.model == "linear":
            drift_x = dx_px / loaded.screen.px_per_deg
            drift_y = dy_px / loaded.screen.px_per_deg
        else:
            # The offset is in px, and under the tangent model px do not add
            # in degrees: correct the position in px, convert that, and
            # report what it moved the angle by, so x_dva is still
            # x_dva_raw + drift_x_dva.
            d = loaded.screen.distance_px
            to_deg = loaded.screen.px2deg_array
            drift_x = to_deg(d * np.tan(np.radians(x_dva)) + dx_px) - x_dva
            drift_y = to_deg(d * np.tan(np.radians(y_dva)) + dy_px) - y_dva
        log.info(
            "%s: %d drift-correction change(s) applied; x_dva/y_dva are the corrected "
            "positions, x_dva_raw/y_dva_raw the device's",
            loaded.samples_path.name,
            len(timeline),
        )
    data = {
        "t_session": t_session,
        "t_device": loaded.device_t,
        "x_dva": x_dva + drift_x,
        "y_dva": y_dva + drift_y,
        "tracked": tracked,
        "x_dva_raw": x_dva,
        "y_dva_raw": y_dva,
        "drift_x_dva": drift_x,
        "drift_y_dva": drift_y,
    }
    if pupil is not None:
        data["pupil"] = pupil
    return GazeRecording(
        samples=_samples_or_raise(data, loaded.samples_path),
        messages=loaded.messages,
        fit=loaded.fit,
        screen=loaded.screen,
        eye=eye,
        gaze_frame=gaze_frame,
        drift=timeline,
        drift_applied=applied,
        subject_eye=subject_eye_of(eye, run_says),
    )


def _drift_timeline(run_dir: Path) -> pd.DataFrame:
    """The run's drift corrections, from its events table; empty, with a
    WARNING, for a run directory that has none."""
    matches = sorted(run_dir.glob("*_events.csv"))
    if len(matches) != 1:
        log.warning(
            "%s holds %d *_events.csv: the session's drift corrections cannot be read, so "
            "gaze is returned as the device recorded it",
            run_dir,
            len(matches),
        )
        return correction_timeline(None)
    try:
        events = pd.read_csv(matches[0])
    except pd.errors.EmptyDataError:
        events = pd.DataFrame()
    return correction_timeline(events)


def read_run_binocular(
    run_dir: str | Path,
    columns: dict[str, str] | None = None,
    max_residual_s: float | None = None,
    gaze_frame: GazeFrame = "centered_y_up",
    check_bounds: bool = True,
    *,
    camera_left_is: str | None = None,
) -> BinocularRecording:
    """Read a run keeping **both** eyes, for an experiment whose measurement
    is the relation between them.

    Vergence is ``left_x_dva - right_x_dva`` and version is their mean;
    neither survives the reduction :func:`read_run` performs, which is why
    this is a separate entry point rather than an argument to that one.

    ``left_*`` and ``right_*`` are the SUBJECT's eyes when the run says which
    side of the file each is, through its ``SUBJECT_EYES`` marks;
    ``left_x_dva - right_x_dva`` is then positive for convergence. The marks
    must agree across the run, or the read is refused. ``camera_left_is``
    (``"subject_right"`` or ``"subject_left"``, the rig file's
    ``eyetracker.camera_left_is``) states it for a run that does not say: one
    recorded before the mark existed, or on a rig whose file did not set the
    field. A run that does say is refused when the argument disagrees with
    it. With neither, the columns keep the file's names, the recording's
    ``eye_naming`` is ``"camera"``, and one WARNING says the sign of left
    minus right is not known for this run.

    It reads the file once and selects each eye from it, so the header mapping,
    the clock fit, the blink rule and the bounds check are literally the same
    code the monocular reader is tested through.

    There is no ``eye`` argument and no ``EYE_USED`` requirement: that mark
    records which eye the *session* read online, for its fixation windows and
    its drift correction, and the device recorded both regardless. A run whose
    online eye was the left one is still a perfectly good binocular recording.

    See :class:`BinocularRecording` for the columns, for why there are two
    tracked flags, and for why vergence is not one of them.

    Moving from two ``read_run`` calls to one of these is mechanical except
    for one rename: the monocular ``pupil`` column is ``left_pupil`` and
    ``right_pupil`` here, since a single unprefixed name would have had to
    pick an eye.
    """
    loaded = _load_run(run_dir, columns, max_residual_s)
    calibrated = _calibrated_eye(loaded.messages, loaded.messages_path)
    if calibrated is not None:
        # The device recorded both eyes, but calibrated one: the other eye's
        # columns hold positions from a fit nobody made for this subject.
        raise DataError(
            f"{loaded.messages_path.name}: this run was MONOCULAR (CALIBRATED_EYE, the "
            f"file's {RECORDED_COLUMNS[calibrated]} columns): only that side of the file "
            f"was calibrated, so there is no binocular recording to read. Use "
            f"read_run(..., eye={calibrated!r})."
        )
    if camera_left_is is not None and camera_left_is not in CAMERA_LEFT_IS:
        raise DataError(
            f"camera_left_is must be {' or '.join(repr(v) for v in CAMERA_LEFT_IS)}, or left "
            f"out; got {camera_left_is!r}"
        )
    stated = _subject_eyes(loaded.messages, loaded.messages_path)
    if len(stated) > 1:
        raise DataError(
            f"{loaded.messages_path} says which of the subject's eyes is which changed "
            f"within the run (SUBJECT_EYES: "
            f"{', '.join(sorted(str(value or 'unknown') for value in stated))}). Split the "
            f"run before analysing it; one table cannot name its eyes two ways."
        )
    run_says = next(iter(stated)) if stated else None
    if run_says is not None and camera_left_is is not None and camera_left_is != run_says:
        raise DataError(
            f"{loaded.messages_path.name}: the run's SUBJECT_EYES marks say camera_left_is "
            f"{run_says}, and camera_left_is={camera_left_is!r} was passed. The run's own "
            f"record is not overridden; leave the argument out, or find out which is wrong."
        )
    said = run_says or camera_left_is
    source = "run" if run_says is not None else "caller" if camera_left_is is not None else None
    if said is None:
        log.warning(
            "%s: the run does not say which of the subject's eyes each side of the file is "
            "(no SUBJECT_EYES mark, or 'unknown'), and no camera_left_is= was passed. left_* "
            "and right_* are the file's Left and Right columns, the sides of the camera "
            "image: the sign of left minus right (vergence) is not known for this run.",
            loaded.samples_path.name,
        )
    sides = {eye: camera_eye_of(eye, said) for eye in ("left", "right")}
    data: dict[str, np.ndarray] = {
        "t_session": loaded.fit.to_session(loaded.device_t),
        "t_device": loaded.device_t,
    }
    for eye in ("left", "right"):
        x_dva, y_dva, tracked, pupil = _eye_in_dva(loaded, sides[eye], gaze_frame, check_bounds)
        data[f"{eye}_x_dva"] = x_dva
        data[f"{eye}_y_dva"] = y_dva
        data[f"{eye}_tracked"] = tracked
        if pupil is not None:
            data[f"{eye}_pupil"] = pupil
    return BinocularRecording(
        samples=_samples_or_raise(data, loaded.samples_path),
        messages=loaded.messages,
        fit=loaded.fit,
        screen=loaded.screen,
        gaze_frame=gaze_frame,
        eye_naming=CAMERA_NAMING if said is None else SUBJECT_NAMING,
        naming_source=source,
        camera_left_is=said,
        file_sides=sides,
    )


# How many alignment marks a run may lose to stamping delays before the fit
# is refused rather than repaired. One in twenty is generous for what this is
# — the OS scheduler blocking between the two clock reads — and small enough
# that a clock which is genuinely drifting cannot be rescued by discarding
# the marks that show it.
OUTLIER_MARK_FRACTION = 0.05

# How many late marks in a row can still be stamping delays. A scheduler busy
# for a moment delays the two or three stamps written in that moment; a run
# longer than this is a clock that moved. Three, not two: a real run stamped
# `fix_acquired` and `stim_on` of one trial both about 1 ms late and was
# refused for it, with the mark after them back on the line.
MAX_LATE_RUN = 3


def read_gaze_report(run_dir: str | Path) -> dict[str, Any] | None:
    """The backend's own record of a run's recording and sample times
    (``<base>_gaze-report.json``, written from review 1.4), or None for a
    run recorded before it existed.

    ``recording`` says how the samples were recorded and what is missing
    from them (frames written, the sample period, gaps, lost samples, ring
    overflows, re-arms); ``sample_time`` says what time the session's live
    gaze samples carried (the running clock fit, the sample-age distribution,
    how many kept their read time and why).
    """
    matches = sorted(Path(run_dir).glob("*_gaze-report.json"))
    if not matches:
        return None
    report: dict[str, Any] = json.loads(matches[0].read_text(encoding="utf-8"))
    return report


def sample_continuity(run_dir: str | Path, columns: dict[str, str] | None = None) -> dict[str, Any]:
    """Whether a run's recorded samples form an unbroken run, from the
    file's own timestamps: how many there are, the sample period (the median
    step), every step longer than one and a half periods and how many
    samples are missing in it, and any sample with no time or out of order.

    Works on any recording, old or new; a recording made through the
    schedule path carries the same count in its report
    (:func:`read_gaze_report`), made as it was written. A gap here is not
    always a loss: the device stops recording during a calibration, and
    the report lists those breaks as segments.
    """
    samples_path = _one_file(Path(run_dir), "*_gaze.csv")
    frame = pd.read_csv(samples_path)
    mapping = _resolve_columns(frame, {**DEFAULT_COLUMNS, **(columns or {})}, samples_path)
    continuity = Continuity()
    kept = continuity.accept(frame[mapping["device_time_s"]].to_numpy(dtype=float))
    summary = continuity.summary()
    summary["frames_read"] = int(len(kept))
    return summary


def _runs_of(flags: np.ndarray) -> list[tuple[int, int]]:
    """Inclusive (start, end) index pairs of each run of True in ``flags``."""
    if not flags.any():
        return []
    padded = np.concatenate(([False], flags, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return [(int(a), int(b) - 1) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def fit_clock(messages: pd.DataFrame, tolerance_s: float) -> ClockFit:
    """Least-squares device→session map, refused if it is not tight.

    Two marks would fit any line exactly and prove nothing, so at least three
    are required. The residual check is the real content: it is what tells the
    difference between two clocks that ran together and two that merely
    started together.

    Not every mark off the line means the clocks disagree, though. The
    backend stamps each mark by reading the device clock and then the session
    clock, and on a desktop OS the scheduler occasionally blocks between the
    two reads. That leaves one mark a millisecond or two *late* on one side —
    one-sided, isolated, with every neighbour on the line — and a real run
    showed exactly that: 198 marks with a residual sd of 0.15 ms and a single
    mark at +1.75 ms, refused under a 0.5 ms tolerance. A stamping delay and a
    drifting clock are different in kind, and this can tell them apart: a
    few marks past the tolerance are dropped and the line refitted, and the
    refit has to bring every remaining mark inside the tolerance or the run
    is refused as before. The dropped marks are logged by name, and a refusal
    names the worst ones, so the operator can see one hiccup for what it is
    without fitting the line by hand.
    """
    if len(messages) < 3:
        raise DataError(
            f"the clock fit needs at least 3 alignment marks and this run has "
            f"{len(messages)}. Without them the two clocks cannot be checked against "
            f"each other, only assumed equal."
        )
    device = messages["device_time_s"].to_numpy(dtype=float)
    session = messages["session_time_s"].to_numpy(dtype=float)
    texts = [str(text) for text in messages["message"]]

    def fit(keep: np.ndarray) -> tuple[float, float, np.ndarray]:
        slope, intercept = np.polyfit(device[keep], session[keep], 1)
        return float(slope), float(intercept), session - (slope * device + intercept)

    def worst_marks(residuals: np.ndarray, count: int = 5) -> str:
        order = np.argsort(-np.abs(residuals))[:count]
        return ", ".join(
            f"{texts[i]!r} at {session[i]:.3f} s ({residuals[i] * 1000:+.2f} ms)" for i in order
        )

    keep = np.ones(len(device), dtype=bool)
    slope, intercept, residuals = fit(keep)
    outliers = np.abs(residuals) > tolerance_s
    n_dropped = 0
    if outliers.any():
        allowed = max(1, int(len(device) * OUTLIER_MARK_FRACTION))

        def refuse_count(count: int) -> None:
            raise DataError(
                f"the device and session clocks do not fit a straight line: "
                f"{count} of {len(device)} alignment marks are more than "
                f"{tolerance_s * 1000:.2f} ms off the fit, too many to be stamping delays "
                f"(at most {allowed} would be dropped). Worst: {worst_marks(residuals)}. "
                f"Every latency in this run would inherit that error. Check whether the "
                f"session was paused or the device re-clocked mid-run before analysing it."
            )

        # Drop and refit UNTIL THE LINE SETTLES, not once. The late marks pull
        # the first line toward themselves by a few hundredths of a
        # millisecond; the refit over the rest moves it back, and a mark that
        # sat just inside the tolerance against the pulled line can sit just
        # outside it against the true one (a real run: refused at 0.51 ms
        # over a 0.50 ms tolerance, with a residual sd of 0.03 ms and no step
        # or drift anywhere in it). Each pass may only ADD to the dropped set,
        # the budget bounds the total, and the loop ends when a pass finds
        # nothing new — so a drift, whose marks keep coming off the line pass
        # after pass, runs into the budget and is refused as before.
        while True:
            if int(outliers.sum()) > allowed or int((~outliers).sum()) < 3:
                refuse_count(int(outliers.sum()))
            keep = ~outliers
            slope, intercept, residuals = fit(keep)
            more = (np.abs(residuals) > tolerance_s) & keep
            if not more.any():
                break
            outliers = outliers | more
        # Being past the tolerance is not on its own a reason to drop a mark,
        # and dropping on size alone would let a real clock step through
        # whenever it happened to touch few enough marks. A stamping delay has
        # a shape, and the shape is checkable, so it is checked here rather
        # than asserted in the warning below:
        #
        #   - LATE, never early. The backend reads the device clock and then
        #     the session clock; a scheduler that blocks between the two reads
        #     can only make the session stamp look later than it was. An early
        #     mark is something else.
        #   - THE LINE RESUMES. The marks on either side of a late one, or of
        #     a short run of late ones, have to be on the line. A run of up to
        #     MAX_LATE_RUN marks is a scheduler busy for a moment — a real run
        #     stamped `fix_acquired` and `stim_on` half a second apart both
        #     about 1 ms late, with the next mark back at +0.03 ms — and a
        #     longer run, or one the line never comes back from, is a clock
        #     that moved. (Until 2.17 any two in a row were refused.)
        #   - INTERIOR. The first and last marks have no neighbour on one
        #     side, so nothing shows the line resumed after them — a step
        #     starting at the last mark looks exactly like one late mark.
        #
        # Residuals are taken from the REFIT, which the dropped marks did not
        # pull, so the signs and sizes here are the ones that mean something.
        edge = len(device) - 1
        unexplained = []
        for start, end in _runs_of(outliers):
            run = range(start, end + 1)
            where = "; ".join(
                f"{texts[i]!r} at {session[i]:.3f} s ({residuals[i] * 1000:+.2f} ms)" for i in run
            )
            if start == 0 or end == edge:
                side = "first" if start == 0 else "last"
                unexplained.append(
                    f"{where} is the run's {side} mark — nothing on the other side of it "
                    f"shows the clocks back on the line"
                )
            elif len(run) > MAX_LATE_RUN:
                unexplained.append(
                    f"{where}: {len(run)} off-line marks in a row is a clock that moved, "
                    f"not a stamp that was slow (up to {MAX_LATE_RUN} in a row can be)"
                )
            elif any(residuals[i] < 0 for i in run):
                unexplained.append(f"{where} is EARLY, and a stamping delay can only ever be late")
        if unexplained:
            raise DataError(
                "the device and session clocks fit a straight line only if marks are dropped "
                "that a stamping delay cannot explain: "
                + "; ".join(unexplained)
                + ". A clock that stepped mid-run fits the remaining marks perfectly and is "
                "still wrong for every sample on the other side of the step, so this run is "
                "refused rather than silently re-timed. Check whether the session was paused "
                "or the device re-clocked while it ran."
            )
        n_dropped = int(outliers.sum())
        log.warning(
            "clock fit dropped %d of %d alignment marks as stamping delays — late, "
            "past the %.2f ms tolerance, with the line resuming on either side: %s. The fit "
            "over the rest has a worst residual of %.3f ms.",
            n_dropped,
            len(device),
            tolerance_s * 1000,
            worst_marks(residuals, n_dropped),
            float(np.max(np.abs(residuals[keep]))) * 1000,
        )
    return ClockFit(
        slope=slope,
        intercept=intercept,
        max_residual_s=float(np.max(np.abs(residuals[keep]))),
        n_marks=int(keep.sum()),
        n_dropped=n_dropped,
    )


EVENT_TIME_COLUMNS = ("trial_index", "t_session", "t_message", "event_index", "time_base")


def event_times(messages: pd.DataFrame, event: str) -> pd.DataFrame:
    """Session times of one task event, one row per occurrence, with the trial
    it fell in.

    Events reach the tracker as their own name lowercased (``STIM_ON`` becomes
    ``stim_on``; devices/eyetracker/messages.py).

    ``t_session`` is the event's own time — the flip's, for an event queued
    on a flip — where the backend recorded it beside the message
    (``event_time_s``, since review 1.3), and ``time_base`` is then
    ``"event"``. A message is stamped after the flip it reports, by however
    long that frame's bookkeeping took, so a run recorded before the column
    existed has only the later time the message was stamped: ``t_session``
    is then that time and ``time_base`` is ``"message"``. ``t_message`` is
    the stamping time either way, and ``event_index`` the event's number in
    the session where it was recorded.

    The trial is the one the message names (``trial_index``) where it does.
    Otherwise it is the segment the message fell in: the backend opens each
    trial's segment with ``TRIAL <index> <status>``, and pairing the two is
    done here rather than by counting, so a trial that produced no such event
    simply has no row instead of shifting every later one by a place.
    """
    wanted = event.lower()
    empty = pd.DataFrame(columns=list(EVENT_TIME_COLUMNS))
    if not len(messages):
        return empty
    texts = messages["message"].astype(str)
    trial_mask = texts.str.startswith("TRIAL ")
    indices = texts[trial_mask].map(lambda text: _trial_index(text, "the messages table"))
    event_positions = np.flatnonzero(texts.eq(wanted) & ~trial_mask)
    if not len(event_positions):
        return empty
    segments = np.searchsorted(np.flatnonzero(trial_mask), event_positions, side="right")
    trial_indices = np.asarray([-1, *indices.tolist()], dtype=object)[segments].tolist()
    stamped = messages["session_time_s"].iloc[event_positions].astype(float).to_numpy()

    def recorded(column: str) -> np.ndarray:
        if column not in messages.columns:
            return np.full(len(event_positions), np.nan)
        return pd.to_numeric(messages[column].iloc[event_positions], errors="coerce").to_numpy(
            dtype=float
        )

    event_t = recorded("event_time_s")
    named = recorded("trial_index")
    numbers = recorded("event_index")
    has_event = np.isfinite(event_t)
    return pd.DataFrame(
        {
            "trial_index": [
                int(name) if np.isfinite(name) else segment
                for name, segment in zip(named, trial_indices, strict=True)
            ],
            "t_session": np.where(has_event, event_t, stamped).tolist(),
            "t_message": stamped.tolist(),
            "event_index": pd.array(
                [int(n) if np.isfinite(n) else pd.NA for n in numbers], dtype="Int64"
            ),
            "time_base": np.where(has_event, "event", "message").tolist(),
        }
    )


# ----------------------------------------------------------------------
# Loading helpers — each one fails loudly and says what to do about it
# ----------------------------------------------------------------------


def _one_file(run_dir: Path, pattern: str) -> Path:
    matches = sorted(run_dir.glob(pattern))
    if not matches:
        raise DataError(
            f"no file matching {pattern!r} in {run_dir}. A ViewPixx run writes "
            f"<base>_gaze.csv and <base>_gaze-messages.csv at teardown; if they are "
            f"missing, the session did not shut the tracker down cleanly."
        )
    if len(matches) > 1:
        raise DataError(
            f"{len(matches)} files match {pattern!r} in {run_dir}: "
            f"{', '.join(p.name for p in matches)}. A run directory holds one recording."
        )
    return matches[0]


def _read_messages(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    missing = [name for name in MESSAGE_COLUMNS if name not in frame.columns]
    if missing:
        raise DataError(
            f"{path} is missing {', '.join(missing)}; expected the header "
            f"{','.join(MESSAGE_COLUMNS)} written by alhazen's viewpixx backend"
        )
    # Every trial mark is parsed here, once, while the file's name is still
    # known. trial_spans and event_times parse them again later, but by then
    # all they hold is a DataFrame, and an error that cannot say which run's
    # file is malformed sends the reader hunting for it.
    for text in frame["message"]:
        if str(text).startswith("TRIAL "):
            _trial_index(str(text), str(path))
    return frame


def _trial_index(text: str, source: str) -> int:
    """The index out of a ``TRIAL <index> <status>`` mark.

    A mark that has no integer where the index belongs was not written by
    this backend (devices/eyetracker/viewpixx.py), and assigning events to
    trials by a guessed index would put every later event in the wrong
    trial — so it is refused, naming ``source`` and the mark as written.
    """
    parts = text.split()
    try:
        return int(parts[1])
    except (IndexError, ValueError) as error:
        raise DataError(
            f"{source} has a malformed trial mark {text!r}: expected 'TRIAL <index> <status>' "
            f"with an integer index, as alhazen's viewpixx backend writes it. Fix or remove "
            f"the mark before reading trials from this run."
        ) from error


def _eye_used(messages: pd.DataFrame, path: Path) -> tuple[str, str | None]:
    """The side of the file the session tracked, from its EYE_USED marks
    rather than from a config — and, for a run recorded before 2.2.1, the
    sentence saying why that side is not the word its mark says.

    Every mark is parsed by the live backend's own parser (parse_eye_used,
    beside the writer), so the two cannot drift apart; one this backend could
    not have written is refused here, where the file's name is known.
    """
    marks: dict[tuple[str, str | None], str] = {}
    for message in messages["message"]:
        text = str(message).strip()
        # split(), not startswith("EYE_USED "): a bare "EYE_USED" is a mark
        # with nothing in it, and has to be refused rather than skipped.
        if text.split()[:1] != ["EYE_USED"]:
            continue
        try:
            marks[parse_eye_used(text)] = text
        except ValueError as error:
            raise DataError(
                f"{path} has an EYE_USED mark alhazen's viewpixx backend could not have "
                f"written: {error}. Which eye these samples came from is unknown; pass eye= "
                f"explicitly only if you can establish it another way."
            ) from error
    if not marks:
        raise DataError(
            f"{path} contains no EYE_USED mark, so which eye these samples came from is "
            f"unknown. Pass eye= explicitly only if you can establish it another way."
        )
    if len(marks) > 1:
        raise DataError(
            f"{path} says the recorded eye changed mid-session "
            f"({', '.join(sorted(marks.values()))}). Split the run before analysing it; "
            f"a single gaze table cannot mix two eyes."
        )
    (eye, side), text = marks.popitem()
    if side is not None:
        return side, None  # written from 2.2.1 on: it names the columns itself
    side = _PRE_2_2_1_MARK_SIDE[eye]
    if side == eye:
        return side, None  # `average`: both sides, whichever way the eyes were named
    return side, (
        f"{path.name}: {text!r} has no 'file:' word, so the run was recorded before alhazen "
        f"2.2.1, whose TRACKPixx3 backend named VPixx's eyes the other way round; that "
        f"session tracked the file's {RECORDED_COLUMNS[side]} columns, so those are read "
        f"(eye={side!r})."
    )


def _subject_eyes(messages: pd.DataFrame, path: Path) -> set[str | None]:
    """What the run's SUBJECT_EYES marks say ``camera_left_is`` is: every
    distinct value, None standing for ``unknown``. Empty for a run without
    the mark. A mark the backend could not have written is refused.
    """
    stated: set[str | None] = set()
    for message in messages["message"]:
        text = str(message).strip()
        if text.split()[:1] != ["SUBJECT_EYES"]:
            continue
        try:
            stated.add(parse_subject_eyes(text))
        except ValueError as error:
            raise DataError(
                f"{path} has a SUBJECT_EYES mark alhazen's viewpixx backend could not have "
                f"written: {error}."
            ) from error
    return stated


def _calibrated_eye(messages: pd.DataFrame, path: Path) -> str | None:
    """The side of the file a monocular run calibrated (its CALIBRATED_EYE
    marks), or None for a binocular run, which writes no such mark.

    A mark the backend could not have written, or marks naming two eyes, is
    refused: which eye has calibrated positions would then be unknown.
    """
    eyes: set[str] = set()
    for message in messages["message"]:
        text = str(message).strip()
        if text.split()[:1] != ["CALIBRATED_EYE"]:
            continue
        try:
            eyes.add(parse_calibrated_eye(text))
        except ValueError as error:
            raise DataError(
                f"{path} has a CALIBRATED_EYE mark alhazen's viewpixx backend could not have "
                f"written: {error}."
            ) from error
    if len(eyes) > 1:
        raise DataError(
            f"{path} says the calibrated eye changed mid-session ({', '.join(sorted(eyes))}). "
            f"Split the run before analysing it."
        )
    return eyes.pop() if eyes else None


def _normalise(name: str) -> str:
    """Strip everything but letters and digits, and lowercase the rest."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _resolve_columns(
    frame: pd.DataFrame, mapping: dict[str, str], path: Path, *, required: bool = True
) -> dict[str, str]:
    """Map this reader's names onto the file's actual headers.

    Matched on the normalised name rather than exactly, because VPixx owns
    this layout and the difference between ``Left Screen X``, ``\\tLeft
    Screen X`` and ``left_screen_x`` is a naming style, not a different
    measurement. Anything the normalisation cannot reach is an error naming
    both what was wanted and what the file actually holds — never a guess
    and never a silent skip — unless ``required`` is False, in which case
    the unmatched names are simply left out of the result.
    """
    available = {_normalise(column): column for column in frame.columns}
    resolved, missing = {}, {}
    for ours, theirs in mapping.items():
        actual = available.get(_normalise(theirs))
        if actual is None:
            missing[ours] = theirs
        else:
            resolved[ours] = actual
    if missing and required:
        raise DataError(
            f"{path} does not have the columns this reader expects: "
            + ", ".join(f"{theirs!r} (for {ours})" for ours, theirs in sorted(missing.items()))
            + f". The file has {', '.join(map(repr, frame.columns))}. VPixx owns this "
            f"layout, so confirm it against a recording and pass columns= for a name that "
            f"differs — do not guess."
        )
    return resolved


def _select_eye(
    frame: pd.DataFrame, mapping: dict[str, str], optional: dict[str, str], eye: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]:
    """The eye's positions, its tracked mask, and its pupil if recorded.

    The device reports a lost eye as data — +/-9000 px or NaN — not as an
    absent sample, and separately flags blinks. Read as a position, 9000 px
    is a couple of hundred degrees off screen, and any downstream mean or
    velocity that touched it would be nonsense. The lost rule is imported
    rather than re-implemented so the online and offline definitions of a
    blink cannot diverge.
    """

    def one(side: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]:
        x = frame[mapping[f"{side}_x_px"]].to_numpy(dtype=float)
        y = frame[mapping[f"{side}_y_px"]].to_numpy(dtype=float)
        lost = np.array([is_tracking_lost(a, b) for a, b in zip(x, y, strict=True)], dtype=bool)
        blink_column = optional.get(f"{side}_blink")
        if blink_column is not None:
            # The device's own blink flag: 1 during a blink. NaN (a file
            # without the flag, or an empty cell) is not a blink.
            blink = frame[blink_column].to_numpy(dtype=float)
            lost |= np.nan_to_num(blink, nan=0.0) == 1.0
        pupil_column = optional.get(f"{side}_pupil")
        pupil = frame[pupil_column].to_numpy(dtype=float) if pupil_column is not None else None
        return x, y, ~lost, pupil

    if eye in ("left", "right"):
        return one(eye)
    lx, ly, ltracked, lpupil = one("left")
    rx, ry, rtracked, rpupil = one("right")
    tracked = ltracked & rtracked
    pupil = None if lpupil is None or rpupil is None else (lpupil + rpupil) / 2.0
    return (lx + rx) / 2.0, (ly + ry) / 2.0, tracked, pupil


def _warn_if_nothing_tracked(tracked: np.ndarray, path: Path, eye: str) -> None:
    """Say so when a whole recording holds no usable gaze for this eye.

    Nearly always a device that was holding no calibration, and a reader who
    gets back a table of NaN deserves to be told why rather than left to work
    it out. Its own function, and called whether or not the bounds check is,
    because the two are different concerns: ``check_bounds=False`` means "I
    know this run legitimately goes off the panel", which is precisely the
    caller a vergence experiment is — and it must not also mean "do not tell
    me the recording is empty". It did, briefly, and that caller noticed.
    """
    if tracked.any():
        return
    log.warning(
        "no %s-eye sample in %s is tracked: every position is the device's lost "
        "sentinel or is flagged as a blink. On a TRACKPixx3 that is what a recording "
        "made with no calibration on the device looks like.",
        eye,
        path.name,
    )


def _check_on_panel(
    x_px: np.ndarray,
    y_px: np.ndarray,
    tracked: np.ndarray,
    screen: Screen,
    gaze_frame: GazeFrame,
    path: Path,
    eye: str,
) -> None:
    """Refuse a run whose tracked gaze does not lie on the panel it was
    recorded on, because that is what the wrong ``gaze_frame`` looks like.

    Positions arrive here already in centred px. Read in the wrong frame they
    are all displaced by half a panel — and displaced *together*, so the
    cluster stays as tight as ever, the clock fit stays as good as ever, and
    nothing else in this module has any reason to complain. That is why this
    check exists: not because off-panel gaze is impossible, but because a
    silently plausible answer is worse than a loud one.

    A run with no tracked samples at all says nothing about the frame, so it
    passes here; :func:`_warn_if_nothing_tracked` is what says so, and it is
    deliberately not this function's job — see there.
    """
    if not tracked.any():
        return
    x, y = x_px[tracked], y_px[tracked]
    off = (np.abs(x) > screen.width_px / 2.0) | (np.abs(y) > screen.height_px / 2.0)
    fraction = float(off.mean())
    if fraction <= OFF_PANEL_WARN:
        return
    other = "screen_y_down" if gaze_frame == "centered_y_up" else "centered_y_up"
    where = (
        f"{fraction:.0%} of the tracked {eye}-eye samples in {path.name} lie outside the "
        f"{screen.width_px}x{screen.height_px} px panel they were recorded on"
    )
    if fraction < OFF_PANEL_REFUSE:
        log.warning(
            "%s, read as %r. That is high enough to be worth a look: a subject who "
            "spent the run looking away, or a calibration extrapolating past the "
            "edges.",
            where,
            gaze_frame,
        )
        return
    raise DataError(
        f"{where}, read as gaze_frame={gaze_frame!r}. Almost certainly the frame: "
        f"the other one, {other!r}, moves every position by half a panel, and the "
        f"wrong one leaves the cluster looking perfectly tidy in the wrong place. "
        f"Read it as {other!r} if that is what the recording is, or pass "
        f"check_bounds=False once you have established that this gaze really was "
        f"off the panel."
    )


def _median_positive_step_s(device_t: np.ndarray) -> float:
    """The typical step between the device's timestamps, or NaN if none rises.

    Only positive steps count: a repeated or backwards timestamp is not a
    sample period, and the median keeps the odd dropped sample from moving
    the answer. The one rule behind both the reader's tolerance
    (:func:`_sample_period_s`) and the recording's reported rate.
    """
    steps = np.diff(device_t)
    positive = steps[steps > 0]
    return float(np.median(positive)) if positive.size else float("nan")


def _sample_period_s(device_t: np.ndarray, path: Path) -> float:
    if device_t.size < 2:
        raise DataError(f"{path} holds fewer than two samples")
    period = _median_positive_step_s(device_t)
    # `not > 0` rather than `<= 0` so that NaN — no rising step at all — is
    # refused too.
    if not period > 0:
        raise DataError(
            f"{path} has no increasing timestamps, so its sample rate cannot be "
            f"established. Check that the device's own writer produced this file."
        )
    return period


def _screen_from_snapshot(run_dir: Path) -> Screen:
    """The run's own monitor geometry, so px2deg is the exact inverse of the
    deg2px that placed the stimulus.

    Read from the run directory rather than from a config on disk today: that
    is not necessarily the config that ran the session, and every position in
    degrees depends on this number.
    """
    path = run_dir / "config_snapshot.yaml"
    if not path.exists():
        raise DataError(
            f"{path} is missing, so the monitor geometry this run used is unknown and "
            f"pixels cannot be converted to degrees. Do not substitute a current config: "
            f"it may not be the one that ran."
        )
    snapshot = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        monitor = snapshot["config"]["rig"]["monitor"]
    except (KeyError, TypeError) as e:
        raise DataError(f"{path} has no config.rig.monitor block: {e}") from e
    if not isinstance(monitor, dict):
        raise DataError(
            f"{path} config.rig.monitor is a {type(monitor).__name__}, not a mapping of "
            f"monitor fields, so this run's geometry cannot be read from it"
        )
    try:
        config = MonitorConfig(**monitor)
    except ValidationError as e:
        # The snapshot is a file on disk like the CSVs beside it, so what is
        # wrong with it is a DataError naming it — not a pydantic traceback
        # that does not say which run it came from.
        raise DataError(
            f"{path} config.rig.monitor is not a valid monitor config, so pixels cannot be "
            f"converted to degrees for this run: {e}"
        ) from e
    return Screen.from_monitor(config)
