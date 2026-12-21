"""Validation and drift correction: what a session does with a calibrated
tracker, the same way on every backend.

A calibration fits the tracker's gaze model and says nothing about how good
the fit is. The two procedures here are how a session finds out, and what it
does about a small error:

- **Validation** shows the calibration's targets again, one at a time, and
  measures where the tracker says the subject is looking while they fixate
  each. The per-target error, in degrees of visual angle, is the number that
  decides whether today's fixation window is generous or impossible — and it
  is reported on the live monitor, not just in the log.
- **Drift correction** shows one target at the screen centre, measures the
  offset between it and the reported gaze, and applies that offset to every
  gaze position from then on (:class:`GazeCorrection`, which the session's
  input provider consults). A headrest settles, a camera gets nudged, and a
  calibration that was right at 9 am is a degree off at 10; a drift
  correction is the thirty-second fix, a recalibration the five-minute one.
  An offset too large to be a drift is refused, because shifting a gaze
  model that no longer applies would only hide that it does not.

Both are generic on purpose: they use the ``EyeTracker`` protocol's
``get_gaze()``, the display, the screen and a key source, and nothing else —
so they run on an EyeLink, a TRACKPixx3, the mouse and a scripted replay
alike, and are tested on the last of those.

Coordinates: **centered px** (origin at the screen centre, y up) throughout.
Targets are drawn in that frame; a ``GazeSample`` arrives in screen px and is
converted here with ``Screen.screen_to_centered`` — the same conversion the
input provider makes, and then the same correction, so a validation measures
exactly what a phase would see.

Walking a target: the target appears, the first ``settle_s`` are ignored
(the saccade to it), and then a window of ``sample_s`` of gaze is averaged
into the measurement. How that window is chosen is ``advance``:

- ``manual``: the experimenter presses SPACE when the subject is on the
  target. In a validation the window is the ``sample_s`` before the press,
  and the press is taken only if that window is a fixation: full, measured
  (the two minimums below) and within ``stable_deg``. A press with no such
  window takes nothing, pays nothing and says why on the progress line
  (``ACCEPT NOT TAKEN: ...``); the target stays up. In a drift correction
  the window is the ``sample_s`` that follow the press;
- ``auto``: the newest ``sample_s`` of gaze is watched, and the first window
  in which every sample is within ``stable_deg`` of the window's mean is
  taken as the fixation. A target that never gets one within ``timeout_s``
  is recorded as missed — a fact about the subject, reported as such.

Only new samples are measurements. The tracker's newest sample is read once
per display frame, and a read is not evidence that a sample arrived: a link
that stalled goes on handing back its last position. Each read's sample is
told from the one before by its own identity (``GazeSample.t``, which a
repeat keeps; ``seq`` on a backend whose ``t`` cannot say — protocol.py), and
a repeat is not counted. A target counts as measured only with at least
``eyetracker.validation_min_unique_samples`` unique samples in its window and
a position in at least ``eyetracker.validation_min_valid_fraction`` of the
window's reads; short of either it is a miss, and each target's result says
how many unique samples it had, what fraction of its reads held a position,
and the span of sample times.

A tracker that stops delivering ends the procedure as a tracker fault, not
as a miss: every frame of the walk asks what a trial's health check asks
(``is_recording()``, then ``recording_fault()`` where the backend has one),
and a sample handed back unchanged for longer than the dropout limit
(``eyetracker.max_sample_gap_ms``) is a stalled stream. The result carries
the fault in words; a drift correction is never applied from one.

SPACE accepts in either mode (in ``auto``, it takes the window as it stands,
once there is a full one; in a validation that pays for the fixation, a
stable one), BACKSPACE steps back a target, ESC abandons the
procedure: the same three roles as the calibration walk, so the experimenter
learns one set of keys. Two more, the calibration walk's too: S skips the
target on screen (it is recorded as skipped, counts as missed and is not
paid), and N puts another picture on a picture target where it is.

Paying a validation target (``on_target_accepted(index, how)``, once per
target of a walk): a target is paid when its fixation is measured, never
before. An accept the experimenter presses (``manual``) is taken only on a
stable fixation before the press. With ``accept_pays`` ``measured`` the
window of gaze after the press is then the measurement, paid once it is
made; with ``press`` the fixation before the press is the measurement, and
is paid in the same moment. A target the automated routine takes is paid
when the routine measures it (``auto``). ``pays`` says what is paid:
``fixation`` — any target measured rather than missed, whatever its error —
or ``within_limit`` — only a target whose error is within the worst-target
limit (the rule before 3.24). A missed or skipped target is never paid, and
neither is a drift correction's target.

A target whose ring stops when it is fixated (``motion: ring_knock``) is
told so when the eye is first seen on it, or when the target is taken,
whichever is first. Seen on it (``on_target``): the newest ``sample_s`` of
gaze is a full window, the eye seen throughout, enough new samples, within
``stable_deg``, and its median within ``cue_on_target_deg`` of the target's
centre. An eye holding still somewhere else does not stop the ring. Taken
(``accepted``): the experimenter's accept, or the automated routine's
measurement, whatever its error. The cue's tolerance is only the cue's: it
gates no payment and no acceptance, and changes no error or pass/fail.
"""

from __future__ import annotations

import logging
import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from alhazen.config.models import SELF_DRIVEN_CALIBRATION_TYPES, EyeTrackerConfig
from alhazen.core.clock import Clock
from alhazen.devices.eyetracker.calibration_targets import CalibrationTargets, TargetPresenter
from alhazen.devices.eyetracker.data_quality import (
    SOURCE_FRAME_READS,
    held_out_targets,
    measure_quality,
    native_quality,
    physical_angle_deg,
)
from alhazen.devices.eyetracker.protocol import (
    AUTO,
    MANUAL,
    PAYS_AT_PRESS,
    PAYS_MEASURED,
    STOPPED_ACCEPTED,
    STOPPED_ON_TARGET,
    AcceptedHow,
    AcceptPays,
    EyeTracker,
    ProgressHook,
    TargetShown,
    sample_identity,
)
from alhazen.display.backend import DisplayBackend
from alhazen.display.screen import Screen
from alhazen.stimuli.base import NullStimulus, Stimulus

log = logging.getLogger(__name__)

# The three key roles every eye-tracker procedure in alhazen reads. The
# viewpixx calibration walk imports these, so the two never drift apart.
ACCEPT_KEYS = ("space", "return", "num_enter")
REDO_KEY = "backspace"
ABORT_KEY = "escape"
# Leave the target on screen unaccepted and unpaid, and put another picture
# on it where it is. Neither is a key of the pause menu, the session's
# commands (core/commands.py) or any walk's other roles.
SKIP_KEY = "s"
NEW_PICTURE_KEY = "n"
PROCEDURE_KEYS = (*ACCEPT_KEYS, REDO_KEY, ABORT_KEY, SKIP_KEY, NEW_PICTURE_KEY)

# What a validation or drift-correction target is paid for (the task's
# ``reward.validation_pays``).
ValidationPays = Literal["fixation", "within_limit"]
SKIPPED_REASON = "skipped by the experimenter"
# How long a refused accept's reason stays on the walk's progress line.
REFUSAL_SHOWN_S = 2.0

Advance = Literal["manual", "auto"]

# The procedures' "trial": recording segments a backend needs to hand out
# gaze (the EyeLink only samples while recording) are opened under this
# index. Real trials start at 1, so a reader cutting the eye record by trial
# can never mistake a validation's samples for a trial's.
PROCEDURE_TRIAL_INDEX = 0

# How long one sample may be handed back unchanged before the walk calls the
# stream stalled, on a tracker with no dropout limit of its own (the
# stand-ins: eyetracker.max_sample_gap_ms is the EyeLink's and TRACKPixx3's).
STAND_IN_STALL_S = 0.1

# The target is the calibration's own (eyetracker.calibration_target: the
# standard disc with a hole or a picture, still or pulsating), drawn by the
# same presenter the calibration draws it with (calibration_targets.py), so a
# subject sees one kind of target from the first calibration point to the
# last validation point. Nothing else is drawn: no text, no heading, no key
# hints — what the experimenter needs goes to the progress hook (the live
# monitor) and the log.


@dataclass(frozen=True)
class ProcedureTiming:
    """How long each part of a target's measurement takes. One object rather
    than five keyword arguments, so a test can shorten all of it at once."""

    settle_s: float = 0.5  # gaze ignored after a target appears: the saccade to it
    sample_s: float = 0.3  # the window of gaze averaged into a measurement
    stable_deg: float = 1.0  # auto: every sample within this of the window mean = fixating
    # A ring that runs until the target is fixated (motion: ring_knock)
    # stops once a stable window's median is this close to the target's
    # centre. Forgiving on purpose: the fit being validated may be a few
    # degrees off. Nothing but the ring reads it.
    cue_on_target_deg: float = 4.0
    timeout_s: float = 10.0  # auto: give up on a target after this long
    # auto: the settle and the window, when they differ from the two above
    # (the rig's calibration_auto_settle_ms and calibration_auto_fixation_ms).
    auto_settle_s: float | None = None
    auto_sample_s: float | None = None


def rig_timing(cfg: EyeTrackerConfig, timing: ProcedureTiming) -> ProcedureTiming:
    """``timing`` with the automated routine's settle and fixation times taken
    from the rig, unless the caller (a test) set its own."""
    if timing is not DEFAULT_TIMING:
        return timing
    return replace(
        timing,
        auto_settle_s=cfg.calibration_auto_settle_ms / 1000.0,
        auto_sample_s=cfg.calibration_auto_fixation_ms / 1000.0,
    )


def current_advance(advance: Advance | Callable[[], Advance]) -> Advance:
    """An advance mode given as itself or as where to read it now (the live
    monitor's routine choice, which may change while a walk runs)."""
    return advance() if callable(advance) else advance


# The timing every procedure runs with unless a caller (a test) says otherwise.
DEFAULT_TIMING = ProcedureTiming()


@dataclass(frozen=True)
class TargetError:
    """One target's measurement: where it was, where gaze landed, how far off.

    ``gaze_px`` and ``error_deg`` are None for a missed target — no usable
    gaze was measured while it was up — which is reported, never skipped.

    ``n_samples`` is how many samples the measurement is the median of: the
    unique ones, 0 for a miss. What the window held is reported separately,
    for a measured target and a missed one alike: ``n_unique`` samples that
    were new when read, ``valid_fraction`` of its reads holding a position
    (None when nothing was read), and ``sample_span``, the first and last of
    those samples' own times. ``reason`` says why a target was missed.
    """

    target_px: tuple[float, float]
    gaze_px: tuple[float, float] | None
    error_deg: float | None
    n_samples: int
    n_unique: int = 0
    valid_fraction: float | None = None
    sample_span: tuple[float, float] | None = None
    reason: str = ""
    # The angle at the eye between target and gaze (data_quality.py), beside
    # the nominal ``error_deg`` the limits are held to. None for a miss.
    physical_error_deg: float | None = None
    # Where the point came from (``PlannedTarget.source``) and whether the
    # calibration used it; None where that is not known.
    source: str = ""
    in_calibration: bool | None = None
    # Precision and data loss over the measurement window, and the sample
    # stream they were computed from (data_quality.measure_quality).
    quality: dict[str, Any] | None = field(default=None, compare=False)
    # The experimenter skipped it (S): a miss, by choice.
    skipped: bool = False

    def availability(self) -> dict[str, Any]:
        """The data-availability numbers, as an event carries them."""
        return {
            "n_unique_samples": self.n_unique,
            "valid_fraction": self.valid_fraction,
            "sample_t_span": list(self.sample_span) if self.sample_span is not None else None,
            "miss_reason": self.reason or None,
        }


@dataclass(frozen=True)
class ValidationResult:
    """Every target's error, and the verdict against the rig's threshold."""

    targets: tuple[TargetError, ...]
    threshold_deg: float  # the limit on the MEAN target error
    t: float  # session clock, when the procedure finished
    advance: str = "manual"
    aborted: bool = False  # ESC before the last target: what was measured is kept, no verdict
    # What the target looked like ("" when nothing was drawn: a simulated
    # display, or a caller's own make_target) and each one shown, in order.
    target_style: str = ""
    shown: tuple[TargetShown, ...] = ()

    # The limit on the WORST target (eyetracker.accuracy_worst_max_deg). None:
    # the worst is held to ``threshold_deg`` itself, the rule until 3.17 and
    # still the one for a result built without it.
    worst_threshold_deg: float | None = None
    # Where the worst limit came from (EyeTrackerConfig.accuracy_limit_rule):
    # "accuracy_max_deg/accuracy_worst_max_deg" or "default 2x". Empty for a
    # result built without it.
    limit_rule: str = ""
    # What the tracker fault was, when one stopped the walk (the stream
    # stalled, the recording died); such a result is also ``aborted``: what
    # was measured is kept, and there is no verdict.
    fault: str = ""
    # Which points were validated (eyetracker.validation_targets, plus
    # "+extra" / "+task" when more were added); "" for a caller's own list.
    target_set: str = ""
    # Why precision and data loss are from the walk's reads where the
    # tracker's own samples were asked for and not had.
    quality_note: str = ""

    @property
    def mean_physical_error_deg(self) -> float | None:
        errors = [t.physical_error_deg for t in self.targets if t.physical_error_deg is not None]
        return sum(errors) / len(errors) if errors else None

    @property
    def max_physical_error_deg(self) -> float | None:
        errors = [t.physical_error_deg for t in self.targets if t.physical_error_deg is not None]
        return max(errors) if errors else None

    @property
    def worst_limit_deg(self) -> float:
        if self.worst_threshold_deg is None:
            return self.threshold_deg
        return self.worst_threshold_deg

    @property
    def measured(self) -> list[TargetError]:
        return [target for target in self.targets if target.error_deg is not None]

    @property
    def n_missed(self) -> int:
        return len(self.targets) - len(self.measured)

    @property
    def mean_error_deg(self) -> float | None:
        errors = [t.error_deg for t in self.measured if t.error_deg is not None]
        return sum(errors) / len(errors) if errors else None

    @property
    def max_error_deg(self) -> float | None:
        errors = [t.error_deg for t in self.measured if t.error_deg is not None]
        return max(errors) if errors else None

    @property
    def accepted(self) -> bool:
        """Passed: every target measured, the mean error within the
        threshold and the worst target within its own, wider limit.

        A missed target fails the validation rather than being left out of
        the average: the region of the screen it stands for is unmeasured,
        and "accurate everywhere we could measure" is not the question.
        """
        mean, worst = self.mean_error_deg, self.max_error_deg
        return (
            not self.aborted
            and self.n_missed == 0
            and mean is not None
            and worst is not None
            and mean <= self.threshold_deg
            and worst <= self.worst_limit_deg
        )

    def summary(self) -> str:
        """One line for a log or a panel."""
        if self.fault:
            return (
                f"validation stopped by a tracker fault after {len(self.targets)} "
                f"target(s): {self.fault}"
            )
        if self.aborted:
            return f"validation aborted after {len(self.targets)} target(s)"
        mean, worst = self.mean_error_deg, self.max_error_deg
        if mean is None or worst is None:
            return f"validation FAILED: no target measured ({len(self.targets)} missed)"
        verdict = "passed" if self.accepted else "FAILED"
        limit = (
            f"limit {self.threshold_deg:g}°"
            if self.worst_limit_deg == self.threshold_deg
            else f"limits: mean {self.threshold_deg:g}°, worst {self.worst_limit_deg:g}°"
        )
        line = f"validation {verdict}: mean {mean:.2f}°, worst {worst:.2f}° ({limit})"
        if self.n_missed:
            line += f", {self.n_missed} target(s) missed"
        return line

    def payload(self) -> dict[str, Any]:
        """What the session event carries — the numbers, JSON-shaped."""
        return {
            "accepted": self.accepted,
            "aborted": self.aborted,
            "fault": self.fault or None,
            "advance": self.advance,
            # The limits this validation was held to and the rule that set
            # the worst one; threshold_deg is the mean limit, kept under its
            # old name beside mean_threshold_deg.
            "threshold_deg": self.threshold_deg,
            "mean_threshold_deg": self.threshold_deg,
            "worst_threshold_deg": self.worst_limit_deg,
            "limit_rule": self.limit_rule or None,
            "mean_error_deg": self.mean_error_deg,
            "max_error_deg": self.max_error_deg,
            # The same errors as angles at the eye; the limits are held to
            # the nominal ones above.
            "mean_physical_error_deg": self.mean_physical_error_deg,
            "max_physical_error_deg": self.max_physical_error_deg,
            "t": self.t,
            "target_set": self.target_set or None,
            "quality_note": self.quality_note or None,
            "n_targets": len(self.targets),
            "n_missed": self.n_missed,
            "targets": [
                {
                    "target_px": list(target.target_px),
                    "gaze_px": list(target.gaze_px) if target.gaze_px is not None else None,
                    "error_deg": target.error_deg,
                    "physical_error_deg": target.physical_error_deg,
                    "source": target.source or None,
                    "in_calibration": target.in_calibration,
                    "quality": target.quality,
                    "n_samples": target.n_samples,
                    **target.availability(),
                    **({"skipped": True} if target.skipped else {}),
                }
                for target in self.targets
            ],
            **target_record(self.target_style, self.shown),
        }


@dataclass(frozen=True)
class DriftResult:
    """One centre target's offset, and whether it was applied."""

    target_px: tuple[float, float]
    gaze_px: tuple[float, float] | None  # None: no usable gaze while the target was up
    offset_px: tuple[float, float] | None  # target − gaze, the shift that would correct it
    offset_deg: float | None
    max_deg: float  # the rig's limit, above which an offset is not a drift
    applied: bool
    t: float
    note: str = ""
    # As ValidationResult's: the target drawn, and each one shown.
    target_style: str = ""
    shown: tuple[TargetShown, ...] = ()
    # What the fixation's window held (TargetError's): unique samples, the
    # fraction of reads holding a position, the samples' own time span.
    n_unique: int = 0
    valid_fraction: float | None = None
    sample_span: tuple[float, float] | None = None
    # What the tracker fault was, when one stopped the measurement.
    fault: str = ""
    # Where ``max_deg`` came from (EyeTrackerConfig.drift_limit_rule).
    limit_rule: str = ""
    # The whole correction in force once this result was in (centered px,
    # what is added to the tracker's position): what an offline reader
    # applies from ``t`` on (analysis/io/drift.py). None when not stated.
    correction_px: tuple[float, float] | None = None
    # The experimenter skipped the target (S): nothing measured, by choice.
    skipped: bool = False

    def summary(self) -> str:
        if self.offset_deg is None:
            return f"drift correction not applied: {self.note or 'no gaze measured'}"
        state = "applied" if self.applied else "REFUSED"
        line = f"drift correction {state}: offset {self.offset_deg:.2f}° (limit {self.max_deg:g}°)"
        return f"{line} — {self.note}" if self.note else line

    def payload(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "target_px": list(self.target_px),
            "gaze_px": list(self.gaze_px) if self.gaze_px is not None else None,
            "offset_px": list(self.offset_px) if self.offset_px is not None else None,
            "offset_deg": self.offset_deg,
            "max_deg": self.max_deg,
            **({"limit_rule": self.limit_rule} if self.limit_rule else {}),
            **(
                {"t_result": self.t, "correction_px": list(self.correction_px)}
                if self.correction_px is not None
                else {}
            ),
            "note": self.note,
            "fault": self.fault or None,
            **({"skipped": True} if self.skipped else {}),
            "n_unique_samples": self.n_unique,
            "valid_fraction": self.valid_fraction,
            "sample_t_span": list(self.sample_span) if self.sample_span is not None else None,
            **target_record(self.target_style, self.shown),
        }


def target_record(style: str, shown: Sequence[TargetShown]) -> dict[str, Any]:
    """What a procedure's event says about its target: the style and every
    target shown (where, which picture, when), in the shape the CALIBRATION
    event uses (session/eyetracker.py). Empty when no target was drawn, so a
    simulated session's events are what they always were."""
    if not style:
        return {}
    return {
        "target_style": style,
        "targets_shown": [
            {
                "ordinal": s.ordinal,
                "target_px": list(s.target_px),
                "image": s.image,
                "t": s.t,
                # Only a target the tracker sampled has it (a calibration's).
                **({"sample_scale": s.sample_scale} if s.sample_scale is not None else {}),
                # Only a target whose ring stopped (motion: ring_knock), one
                # the walk skipped, and a picture put on a target already up.
                **(
                    {
                        "motion_stopped_t": s.motion_stopped_t,
                        "motion_stopped_by": s.motion_stopped_by,
                    }
                    if s.motion_stopped_t is not None
                    else {}
                ),
                **({"skipped": True} if s.skipped else {}),
                **({"new_picture": True} if s.new_picture else {}),
            }
            for s in shown
        ],
    }


class GazeCorrection:
    """The shift a drift correction adds to every gaze position.

    Held by the session and consulted by its input provider *after* the
    screen-to-centered conversion, so the shift is in centered px like the
    positions it corrects. Corrections accumulate — each one measures the
    residual with the previous ones in force and adds to them — and a new
    calibration resets the lot, because it replaces the model they were
    correcting.
    """

    def __init__(self) -> None:
        self._dx = 0.0
        self._dy = 0.0
        # Session time of the last change; None until a correction is applied.
        self.t: float | None = None

    @property
    def offset(self) -> tuple[float, float]:
        return (self._dx, self._dy)

    @property
    def active(self) -> bool:
        return self._dx != 0.0 or self._dy != 0.0

    def apply(self, gaze: tuple[float, float]) -> tuple[float, float]:
        """A corrected position — the same position when nothing is applied."""
        return (gaze[0] + self._dx, gaze[1] + self._dy)

    def shift_by(self, dx: float, dy: float, t: float) -> None:
        self._dx += dx
        self._dy += dy
        self.t = t

    def reset(self, t: float) -> None:
        self._dx = 0.0
        self._dy = 0.0
        self.t = t


def validation_targets(cfg: EyeTrackerConfig, screen: Screen) -> list[tuple[float, float]]:
    """Where a validation's targets go: the calibration's own grid.

    The grid comes from the same layout function the viewpixx calibration
    walks, for the layouts alhazen can lay out. The EyeLink accepts layouts
    its Host PC owns and alhazen cannot enumerate (H3, HV3, ...); a rig
    configured with one of those is validated over HV5 instead, and the log
    says so — the point is a measurement over the field, and five points
    cover it.
    """
    from alhazen.devices.eyetracker.viewpixx import calibration_targets

    layout = cfg.calibration_type
    if layout not in SELF_DRIVEN_CALIBRATION_TYPES:
        log.info(
            "calibration_type %r has no target layout of alhazen's own; validating over HV5",
            layout,
        )
        layout = "HV5"
    return calibration_targets(layout, screen, cfg.calibration_area)


@dataclass(frozen=True)
class PlannedTarget:
    """One validation point: where (centered px), where it came from
    ("calibration", "held_out", a layout's name, "extra" for the rig's
    ``validation_extra_points_deg``, "task" for the task's own) and whether
    the calibration used it — None where alhazen cannot say (the EyeLink's
    Host PC lays out its own calibration grid)."""

    position: tuple[float, float]
    source: str
    in_calibration: bool | None


def _same_point(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return math.dist(a, b) < 0.5  # px: the same drawn position


def validation_plan(
    cfg: EyeTrackerConfig,
    screen: Screen,
    task_points_deg: Sequence[tuple[float, float]] = (),
) -> tuple[str, list[PlannedTarget]]:
    """(the target set's name, every point of it) for a validation.

    ``eyetracker.validation_targets`` chooses the set — the calibration's
    own grid unless the rig says otherwise — then the rig's
    ``validation_extra_points_deg`` and the task's points follow, a point
    already in the walk left out. Each point says whether the calibration
    used it, which is what tells a validation that measured the fit where
    it was fitted from one that measured it elsewhere.
    """
    from alhazen.devices.eyetracker.viewpixx import calibration_targets

    calibrated: list[tuple[float, float]] | None = None
    if cfg.backend != "eyelink" and cfg.calibration_type in SELF_DRIVEN_CALIBRATION_TYPES:
        calibrated = calibration_targets(cfg.calibration_type, screen, cfg.calibration_area)

    def used(position: tuple[float, float]) -> bool | None:
        if calibrated is None:
            return None
        return any(_same_point(position, point) for point in calibrated)

    choice = cfg.validation_targets
    if choice == "calibration":
        base = validation_targets(cfg, screen)
    elif choice == "held_out":
        base = held_out_targets(screen, cfg.calibration_area)
    else:
        base = calibration_targets(choice, screen, cfg.calibration_area)
    plan = [PlannedTarget(position, choice, used(position)) for position in base]
    name: str = choice
    for source, points in (("extra", cfg.validation_extra_points_deg), ("task", task_points_deg)):
        added = False
        for x_deg, y_deg in points:
            position = (screen.deg2px(float(x_deg)), screen.deg2px(float(y_deg)))
            if any(_same_point(position, planned.position) for planned in plan):
                continue
            plan.append(PlannedTarget(position, source, used(position)))
            added = True
        if added:
            name += f"+{source}"
    return name, plan


def _mean(points: Sequence[tuple[float, float]]) -> tuple[float, float]:
    n = float(len(points))
    return (sum(p[0] for p in points) / n, sum(p[1] for p in points) / n)


def _median(points: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """The per-axis median: where the eye rested, whatever a few samples of a
    partial blink or a lost reflection said meanwhile."""
    return (statistics.median(p[0] for p in points), statistics.median(p[1] for p in points))


def _spread_px(points: Sequence[tuple[float, float]]) -> float:
    """The farthest any point sits from the points' mean."""
    centre = _mean(points)
    return max(math.dist(centre, p) for p in points)


@dataclass(frozen=True)
class _Read:
    """One frame's read of the tracker's newest sample."""

    now: float  # session clock, when it was read
    gaze: tuple[float, float] | None  # centered px, corrected; None: no position
    sample_t: float | None  # the sample's own time (GazeSample.t)
    fresh: bool  # a sample this walk had not read before: a measurement


class _TrackerFault(Exception):
    """The tracker stopped delivering while a procedure ran."""


def _health_check(tracker: EyeTracker) -> Callable[[], str | None]:
    """What a trial's tracker health check asks every frame, for a walk
    (session/builder.py make_tracker_health_check; the same two questions,
    asked here because this layer sits below the session's)."""
    probe = getattr(tracker, "recording_fault", None)

    def check() -> str | None:
        if not tracker.is_recording():
            return "the tracker reports no recording open (is_recording() is False)"
        detail = probe() if probe is not None else None
        return None if detail is None else str(detail)

    return check


def _stall_limit_s(cfg: EyeTrackerConfig) -> float:
    """How long one sample may be handed back unchanged: the rig's dropout
    limit, or the stand-ins' own."""
    try:
        return cfg.sample_gap_limit_s
    except ValueError:
        return STAND_IN_STALL_S


class _Walk:
    """The state one procedure carries through its targets: the devices, the
    key source, and the two things a measurement needs to know about time."""

    def __init__(
        self,
        *,
        tracker: EyeTracker,
        display: DisplayBackend,
        screen: Screen,
        clock: Clock,
        poll_keys: Callable[[], list[str]],
        correction: GazeCorrection | None,
        make_target: Callable[[tuple[float, float]], Stimulus],
        advance: Advance | Callable[[], Advance],
        timing: ProcedureTiming,
        progress: ProgressHook | None,
        stage: str,
        cfg: EyeTrackerConfig,
        on_target_accepted: Callable[[int, AcceptedHow], bool | None] | None = None,
        pays: ValidationPays = "fixation",
        limit_deg: float = math.inf,
        accept_commits: bool = False,
        accept_pays: AcceptPays = PAYS_MEASURED,
    ) -> None:
        # Paying: the caller's hook, what is paid for, the error limit
        # ``within_limit`` holds a target to, the targets already paid in
        # this walk, and whether a payment said to stop the walk.
        self._on_accepted = on_target_accepted
        self._pays = pays
        self._limit_deg = limit_deg
        # What an accept takes (the module doc): the fixation already
        # measured when it is pressed (validation), or the window that
        # follows the press (drift correction).
        self._accept_commits = accept_commits
        # Where an accept is taken on the fixation before it: whether that
        # fixation is the measurement, paid at the press (``press``), or
        # only what lets the accept through, the measurement being the
        # window after the press and paid when it is made (``measured``).
        self._pays_at_press = accept_pays == PAYS_AT_PRESS
        # An accept pressed in the automated routine takes a full window of
        # gaze; where it would be paid as a fixation, a stable one only.
        self._guards_accept = accept_commits and pays == "fixation"
        self._paid: set[int] = set()
        self.refused = False
        self._tracker = tracker
        self._health = _health_check(tracker)
        self._stall_s = _stall_limit_s(cfg)
        self._min_unique = cfg.validation_min_unique_samples
        self._min_valid = cfg.validation_min_valid_fraction
        # The newest sample's identity and when this walk first read it:
        # what tells a repeat from a new sample, and a stalled stream from
        # two reads inside one sample period.
        self._identity: float | None = None
        self._identity_since = 0.0
        self._display = display
        self._screen = screen
        self._clock = clock
        self._poll_keys = poll_keys
        self._correction = correction
        self._make_target = make_target
        self._advance = advance
        self._timing = timing
        self._auto_settle_s = (
            timing.settle_s if timing.auto_settle_s is None else timing.auto_settle_s
        )
        self._auto_sample_s = (
            timing.sample_s if timing.auto_sample_s is None else timing.auto_sample_s
        )
        self._progress = progress
        self._stage = stage
        self._stable_px = screen.deg2px(timing.stable_deg)

    def read(self, now: float) -> _Read:
        """The tracker's newest position as a phase would see it: centered
        px, corrected — or None, which stays None (the blink rule) — with
        the sample's own time and whether it is a sample not read before.

        A sample handed back unchanged for longer than the dropout limit is
        a stream that stalled, and raises: the position is the last one the
        link delivered, not where the eye is.
        """
        sample = self._tracker.get_gaze()
        if sample is None:
            return _Read(now, None, None, False)
        gaze = self._screen.screen_to_centered(sample.gx, sample.gy)
        if self._correction is not None:
            gaze = self._correction.apply(gaze)
        identity = sample_identity(sample)
        if identity != self._identity:
            self._identity = identity
            self._identity_since = now
            return _Read(now, gaze, sample.t, True)
        held = now - self._identity_since
        if held > self._stall_s:
            raise _TrackerFault(
                f"the tracker returned the same gaze sample for {held * 1000:.0f} ms (limit "
                f"{self._stall_s * 1000:g} ms): its stream has stalled, and the position is "
                f"the last one delivered, not a measurement"
            )
        return _Read(now, gaze, sample.t, False)

    def _frame(self, target: Stimulus) -> list[str]:
        """Draw the target and flip; return the keys pressed meanwhile.

        The flip is what paces the loop: on a real display it blocks until
        the next vertical refresh, so gaze is sampled once per frame, which
        at any refresh rate is plenty for a mean over a third of a second.
        """
        target.draw()
        self._display.flip()
        return [key.lower() for key in self._poll_keys()]

    def _pay(self, index: int, how: AcceptedHow) -> bool:
        """Pay target ``index`` (once in a walk); False when the payment
        said to stop the walk."""
        if self._on_accepted is None or index in self._paid:
            return True
        self._paid.add(index)
        if self._on_accepted(index + 1, how) is False:
            self.refused = True
            return False
        return True

    def _measured(self, index: int, result: TargetError, how: AcceptedHow) -> TargetError:
        """``result`` on its way out of :meth:`measure`, paid if it is a
        fixation that was measured: under ``fixation`` whatever its error,
        under ``within_limit`` only within the limit. A miss is never paid."""
        if result.error_deg is None:
            return result
        if self._pays == "fixation" or result.error_deg <= self._limit_deg:
            self._pay(index, how)
        return result

    def _evidence(self, window: list[_Read], now: float) -> TargetError | str:
        """What an accept pressed now would commit: the measurement of the
        newest ``sample_s`` of gaze, or why there is none to take (no full
        window yet, a window that measures as a miss, an eye that moved)."""
        if not window or now - window[0].now < self._timing.sample_s * 0.9:
            return "no full window of gaze on the target yet"
        result = self._result((0.0, 0.0), window)
        if result.error_deg is None:
            return result.reason or "no fixation measured"
        if not self._stable(window):
            return f"the eye is not holding still (within {self._timing.stable_deg:g} deg)"
        return result

    def measure(self, index: int, total: int, position: tuple[float, float]) -> TargetError | str:
        """Show one target and measure gaze on it.

        Returns the measurement, or the key that ended it early: ``REDO_KEY``
        (step back) or ``ABORT_KEY``. Otherwise the target ends when it is
        measured — manual mode: at the accept key, from the stable window of
        gaze before it (a walk whose accept commits; an accept with no such
        window is refused and says so), or ``sample_s`` after the key (a
        walk whose accept does not); auto mode: the first stable window — on
        the skip key (a miss marked ``skipped``) or, in auto mode, on the
        timeout. Raises ``_TrackerFault`` when the tracker stops delivering.
        """
        target = self._make_target(position)
        # What a target of the calibration's can do beyond being drawn: stop
        # its ring once fixated, take another picture, be marked skipped.
        stop_motion = getattr(target, "stop_motion", None)

        def stop_ring(by: str) -> None:
            if stop_motion is not None:
                stop_motion(by)

        watch: list[_Read] = []
        how: AcceptedHow = AUTO
        shown_at = self._clock.now()
        # Gaze during the window, newest last. In auto mode, and in a manual
        # walk whose accept commits, this is a rolling window of the last
        # sample_s; otherwise it starts filling only once the experimenter
        # accepts.
        window: list[_Read] = []
        accepted_at: float | None = None
        last_report = -math.inf
        # Why the last accept was refused, shown until REFUSAL_SHOWN_S later.
        refusal, refused_at = "", -math.inf
        while True:
            keys = self._frame(target)
            now = self._clock.now()
            # Before anything is read or accepted: a recording that died
            # ends the procedure, as it ends a trial.
            fault = self._health()
            if fault is not None:
                raise _TrackerFault(fault)
            # Read on every frame: the live monitor may switch the routine
            # while this target is up.
            manual = current_advance(self._advance) == "manual"
            settled_at = shown_at + (self._timing.settle_s if manual else self._auto_settle_s)
            if ABORT_KEY in keys:
                return ABORT_KEY
            if REDO_KEY in keys:
                return REDO_KEY
            if SKIP_KEY in keys:
                log.info("target %d of %d skipped by the experimenter", index + 1, total)
                mark = getattr(target, "skipped", None)
                if mark is not None:
                    mark()
                return self._missed(position, window, SKIPPED_REASON, skipped=True)
            if NEW_PICTURE_KEY in keys:
                swap = getattr(target, "new_picture", None)
                if swap is None or not swap():
                    log.info("new picture ignored: the target is not a picture")
                else:
                    # The picture has not been drawn yet: nothing else is
                    # taken from this frame's keys, an accept least of all.
                    continue
            if any(key in ACCEPT_KEYS for key in keys):
                if manual and self._accept_commits and accepted_at is not None:
                    pass  # taken already: its window is being measured
                elif manual and self._accept_commits:
                    # The experimenter's accept is taken on the fixation
                    # already there; with none it takes and pays nothing.
                    evidence = self._evidence(window, now)
                    if isinstance(evidence, str):
                        refusal, refused_at, last_report = evidence, now, -math.inf
                        log.info(
                            "target %d of %d: accept not taken (%s)", index + 1, total, evidence
                        )
                    elif self._pays_at_press:
                        # That fixation is the measurement, and its reward
                        # belongs to this moment: paid here, with nothing
                        # left to wait for.
                        stop_ring(STOPPED_ACCEPTED)
                        return self._measured(index, self._result(position, window), MANUAL)
                    else:
                        # Paid when measured: the window that follows the
                        # press is the measurement, and is paid once made.
                        how = MANUAL
                        stop_ring(STOPPED_ACCEPTED)
                        accepted_at = now
                        window = []
                elif manual:
                    how = MANUAL
                    stop_ring(STOPPED_ACCEPTED)
                    accepted_at = now  # start (or restart) the measurement window
                    window = []
                elif self._usable(window, now) and (
                    not self._guards_accept or self._stable(window)
                ):
                    # Auto mode: the experimenter takes what the window holds
                    # rather than waiting for it to settle further.
                    stop_ring(STOPPED_ACCEPTED)
                    return self._measured(index, self._result(position, window), MANUAL)
                else:
                    refusal, refused_at, last_report = (
                        (
                            "no stable fixation on the target yet"
                            if self._guards_accept
                            else "no full window of gaze on the target yet"
                        ),
                        now,
                        -math.inf,
                    )
                    log.info("target %d of %d: accept not taken (%s)", index + 1, total, refusal)
            if now < settled_at:
                continue  # the saccade to the target: not a measurement
            if now - last_report >= 0.5 and self._progress is not None:
                # Said by the procedure, not by the backend: what is on screen
                # and what the experimenter is waiting for.
                detail = f"target {index + 1} of {total}"
                if now - refused_at < REFUSAL_SHOWN_S:
                    detail += f" · ACCEPT NOT TAKEN: {refusal}"
                self._progress(self._stage, detail)
                last_report = now
            read = self.read(now)
            if manual and self._accept_commits and accepted_at is None:
                # The newest sample_s of gaze: what an accept would take.
                window.append(read)
                window = [r for r in window if now - r.now <= self._timing.sample_s]
                if self._on_target(window, now, self._timing.sample_s, position):
                    stop_ring(STOPPED_ON_TARGET)  # the ring runs until the eye is on it
                continue
            if manual:
                if how == AUTO:
                    # Not yet accepted: the ring runs until the eye is seen
                    # on the target, by the newest window of gaze.
                    watch.append(read)
                    watch = [r for r in watch if now - r.now <= self._timing.sample_s]
                    if self._on_target(watch, now, self._timing.sample_s, position):
                        stop_ring(STOPPED_ON_TARGET)
                if accepted_at is None:
                    continue  # nothing is measured until the experimenter says so
                window.append(read)
                # An accept pressed before the settle ends starts the window
                # when the settle does, not earlier.
                if now - max(accepted_at, settled_at) >= self._timing.sample_s:
                    return self._measured(index, self._result(position, window), how)
                continue
            # auto: keep the newest sample_s of gaze and wait for it to hold still.
            window.append(read)
            # Only gaze from after this routine's settle: a window begun in
            # manual mode, whose settle is its own, is not carried over.
            window = [
                r for r in window if now - r.now <= self._auto_sample_s and r.now >= settled_at
            ]
            if self._usable(window, now) and self._stable(window):
                # Taken, wherever the eye is: on the target the ring stops
                # as fixated, elsewhere because the target is over.
                stop_ring(
                    STOPPED_ON_TARGET
                    if self._on_target(window, now, self._auto_sample_s, position)
                    else STOPPED_ACCEPTED
                )
                return self._measured(index, self._result(position, window), how)
            if now - shown_at >= self._timing.timeout_s:
                log.warning(
                    "target %d of %d: no stable fixation within %.1f s; recorded as missed",
                    index + 1,
                    total,
                    self._timing.timeout_s,
                )
                return self._missed(
                    position,
                    window,
                    f"no stable fixation within {self._timing.timeout_s:g} s",
                )

    def _usable(self, window: list[_Read], now: float, span_s: float | None = None) -> bool:
        """A full window's worth of gaze (``span_s``, the automated
        routine's by default), with the eye seen in all of it and enough of
        its reads new samples."""
        if not window:
            return False
        span = self._auto_sample_s if span_s is None else span_s
        full = now - window[0].now >= span * 0.9  # one frame's slack
        return (
            full
            and all(read.gaze is not None for read in window)
            and len(_fresh(window)) >= self._min_unique
        )

    def _stable(self, window: list[_Read]) -> bool:
        return _spread_px(_fresh(window)) <= self._stable_px

    def _on_target(
        self, window: list[_Read], now: float, span_s: float, position: tuple[float, float]
    ) -> bool:
        """Whether the eye is seen on the target at ``position``, for a ring
        that runs until then: a full, stable window of gaze whose median is
        within ``cue_on_target_deg`` of the target's centre. Read by the ring
        alone: no acceptance, payment or error depends on it."""
        if not (self._usable(window, now, span_s) and self._stable(window)):
            return False
        centre = _median(_fresh(window))
        return bool(self._screen.separation_deg(position, centre) <= self._timing.cue_on_target_deg)

    def _missed(
        self,
        position: tuple[float, float],
        window: list[_Read],
        reason: str,
        *,
        skipped: bool = False,
    ) -> TargetError:
        return TargetError(
            position,
            None,
            None,
            0,
            *_availability(window),
            reason,
            quality=_frame_quality(window, self._screen) if window else None,
            skipped=skipped,
        )

    def _result(self, position: tuple[float, float], window: list[_Read]) -> TargetError:
        """The median of the unique samples in the window, or a missed target.

        The median, not the mean (the mean until 3.17): a tracker's live gaze
        is unfiltered, and one sample thrown far off by a half-closed lid
        moves a mean of twenty by a fraction of a degree and a median not at
        all. In manual mode a blink inside the window is dropped rather than
        failing the target: the experimenter saw the fixation, the rest is
        what they accepted — as long as the rest is a fixation that was
        measured: at least ``validation_min_unique_samples`` samples that
        were new when read (a repeat of an old sample is not a measurement),
        and a position in at least ``validation_min_valid_fraction`` of the
        window's reads. Short of either is a miss, with the reason.
        """
        points = _fresh(window)
        n_unique, fraction, _ = _availability(window)
        if not points:
            return self._missed(position, window, "no new gaze sample in the window")
        if n_unique < self._min_unique:
            return self._missed(
                position,
                window,
                f"{n_unique} unique gaze sample(s) in {len(window)} reads (minimum "
                f"{self._min_unique})",
            )
        if fraction is None or fraction < self._min_valid:
            return self._missed(
                position,
                window,
                f"gaze in {(fraction or 0.0):.0%} of the window (minimum {self._min_valid:.0%})",
            )
        centre = _median(points)
        error = self._screen.separation_deg(position, centre)
        return TargetError(
            position,
            centre,
            error,
            len(points),
            *_availability(window),
            physical_error_deg=physical_angle_deg(position, centre, self._screen),
            quality=_frame_quality(window, self._screen),
        )


def _fresh(window: Sequence[_Read]) -> list[tuple[float, float]]:
    """The positions of the window's unique samples: each sample once, at
    its first read."""
    return [read.gaze for read in window if read.fresh and read.gaze is not None]


def _frame_quality(window: Sequence[_Read], screen: Screen) -> dict[str, Any]:
    """Precision and data loss from the walk's own reads: each new sample
    once, a read with no position as a lost one. One read per display frame,
    so this is the display's rate and says so (``frame_reads``); the
    tracker's own samples replace it where the backend hands them over."""
    kept = [read for read in window if read.fresh or read.gaze is None]
    nan = float("nan")
    xs = [read.gaze[0] if read.gaze is not None else nan for read in kept]
    ys = [read.gaze[1] if read.gaze is not None else nan for read in kept]
    quality = measure_quality(xs, ys, screen, source=SOURCE_FRAME_READS)
    quality["window_t"] = [window[0].now, window[-1].now]
    return quality


def _native_quality(
    tracker: EyeTracker, measured: Sequence[TargetError], screen: Screen
) -> tuple[list[TargetError], str]:
    """``measured`` with each target's precision and data loss taken from
    the tracker's own samples over its window, where the tracker has them
    (the optional ``native_samples`` capability); and why not, when it was
    asked and could not say. Never raises: this is bookkeeping after the
    measurement, and the measurement stands without it."""
    fetch = getattr(tracker, "native_samples", None)
    spans = [target.sample_span for target in measured if target.sample_span is not None]
    if fetch is None or not spans:
        return list(measured), ""
    try:
        samples = fetch(min(span[0] for span in spans), max(span[1] for span in spans))
    except Exception as error:  # a bookkeeping read must not cost the validation
        note = f"native samples not read ({type(error).__name__}: {error})"
        log.warning("validation precision is from frame reads: %s", note)
        return list(measured), note
    if samples is None:
        return list(measured), "the tracker had no native samples for the validation's windows"
    out: list[TargetError] = []
    for target in measured:
        quality = None
        if target.sample_span is not None:
            quality = native_quality(samples, *target.sample_span, screen)
        out.append(target if quality is None else replace(target, quality=quality))
    return out, ""


def _availability(
    window: Sequence[_Read],
) -> tuple[int, float | None, tuple[float, float] | None]:
    """(unique samples, fraction of reads holding a position, the unique
    samples' first and last own times) for a window."""
    times = [read.sample_t for read in window if read.fresh and read.sample_t is not None]
    valid = sum(1 for read in window if read.gaze is not None)
    return (
        len(times),
        valid / len(window) if window else None,
        (min(times), max(times)) if times else None,
    )


def _walk_targets(
    walk: _Walk,
    positions: Sequence[tuple[float, float]],
    *,
    results: list[TargetError],
) -> bool:
    """Measure every target in order into ``results``; returns whether the
    walk was aborted.

    BACKSPACE re-measures the previous target — the one the experimenter
    just watched the subject miss — not the one on screen, matching the
    calibration walk. ESC keeps what was measured and stops; so does a
    tracker fault (``_TrackerFault``, raised through here), which is why the
    measurements are the caller's list. A payment that says to stop ends the
    walk the same way: at an accept's press before the target is measured,
    after a measurement with the measurement kept.
    """
    index = 0
    while index < len(positions):
        outcome = walk.measure(index, len(positions), positions[index])
        if outcome == ABORT_KEY:
            if walk.refused:
                log.warning("procedure stopped at target %d: its reward said to", index + 1)
            else:
                log.warning("procedure aborted by the experimenter at target %d", index + 1)
            return True
        if outcome == REDO_KEY:
            index = max(0, index - 1)
            del results[index:]
            continue
        assert isinstance(outcome, TargetError)
        results.append(outcome)
        if walk.refused:
            return True
        index += 1
    return False


def _recording_segment(tracker: EyeTracker, status: str) -> Callable[[], None]:
    """Open a recording segment for a procedure if the tracker has none open,
    and return what closes it — a no-op when the tracker was already
    recording (a caller mid-trial), because that segment is not ours."""
    if tracker.is_recording():
        return lambda: None
    tracker.start_trial(PROCEDURE_TRIAL_INDEX, status)
    return tracker.stop_trial


class _ShownTarget:
    """One procedure target as the walk's Stimulus: the presenter, already
    showing it at its position, drawn at its moment's size (a pulsating one
    is redrawn every frame, because the walk draws and flips every frame)."""

    def __init__(self, presenter: TargetPresenter) -> None:
        self._presenter = presenter

    def update(self, dt: float) -> None:
        return  # the pulse reads the session clock, not a frame count

    def draw(self) -> None:
        self._presenter.draw()

    def stop_motion(self, by: str = STOPPED_ACCEPTED) -> bool:
        return self._presenter.stop_motion(by)

    def new_picture(self) -> bool:
        return self._presenter.new_picture()

    def skipped(self) -> None:
        self._presenter.skipped()


def target_maker(
    targets: CalibrationTargets, display: DisplayBackend, screen: Screen, clock: Clock
) -> Callable[[tuple[float, float]], Stimulus]:
    """The calibration's target for one procedure: ``make(pos)`` puts the
    target up at ``pos`` (centered px) and returns what the walk draws.

    One presenter per procedure, made here before the first target, as the
    calibration makes one per calibration: every picture's texture uploaded
    once, a frame only moves and resizes. The picture rules are the
    calibration's (TargetPresenter.show): a new position is a new target and
    the next picture; the same position again while it is up (a drift
    correction measured again) keeps its picture and pulse. The deck is the
    tracker's, so the pictures go on in the calibration's order.

    A simulated display draws nothing, as every stimulus there.
    """
    if display.kind == "simulated":
        return lambda pos: NullStimulus("calibration target")
    # Local, as everywhere a renderer is touched: importing the procedures
    # stays safe on a machine with no display stack.
    from psychopy import visual

    presenter = targets.presenter(visual, display.window, screen, clock.now)

    def make(pos: tuple[float, float]) -> Stimulus:
        presenter.show(pos)
        return _ShownTarget(presenter)

    return make


class _ProcedureTarget:
    """How one procedure gets its target and what it records about it: the
    caller's own ``make_target`` (a test's), recording nothing, or the
    calibration's target (``target_maker``), recording its style and every
    target shown."""

    def __init__(
        self,
        display: DisplayBackend,
        screen: Screen,
        clock: Clock,
        cfg: EyeTrackerConfig,
        make_target: Callable[[tuple[float, float]], Stimulus] | None,
        targets: CalibrationTargets | None,
    ) -> None:
        self._targets: CalibrationTargets | None = None
        if make_target is not None:
            self.make = make_target
            return
        chosen = targets if targets is not None else CalibrationTargets(cfg.calibration_target)
        if display.kind != "simulated":
            # Checked and decoded before the first target, as a calibration's
            # are at configure(); idempotent for a tracker that already did.
            # A simulated display draws nothing, so it needs no pictures.
            chosen.prepare(screen, cfg.calibration_area)
            chosen.begin_procedure()
            self._targets = chosen
        self.make = target_maker(chosen, display, screen, clock)

    def record(self) -> tuple[str, tuple[TargetShown, ...]]:
        """(style, every target shown) for the result; ("", ()) when nothing
        of the calibration's was drawn."""
        if self._targets is None:
            return "", ()
        return self._targets.style, self._targets.shown_since_begin()


def validate(
    tracker: EyeTracker,
    display: DisplayBackend,
    screen: Screen,
    clock: Clock,
    cfg: EyeTrackerConfig,
    *,
    poll_keys: Callable[[], list[str]],
    correction: GazeCorrection | None = None,
    advance: Advance | Callable[[], Advance] | None = None,
    targets: Sequence[tuple[float, float]] | None = None,
    make_target: Callable[[tuple[float, float]], Stimulus] | None = None,
    calibration_targets: CalibrationTargets | None = None,
    progress: ProgressHook | None = None,
    on_target_accepted: Callable[[int, AcceptedHow], bool | None] | None = None,
    pays: ValidationPays = "fixation",
    accept_pays: AcceptPays = PAYS_MEASURED,
    timing: ProcedureTiming = DEFAULT_TIMING,
    task_points_deg: Sequence[tuple[float, float]] = (),
) -> ValidationResult:
    """Measure gaze error on every calibration target; see the module doc.

    ``advance`` defaults to the rig's ``calibration_advance``; ``targets``
    (centered px) to the rig's validation plan — the calibration's own grid
    unless ``eyetracker.validation_targets`` says otherwise, then the rig's
    extra points and ``task_points_deg`` (:func:`validation_plan`). Each
    target also gets its physical-angle error, and precision and data loss
    over its window from the tracker's native samples where it has them
    (data_quality.py). The target drawn is the
    calibration's: ``calibration_targets`` is the tracker's own (its picture
    deck carries on), else one made from ``cfg.calibration_target``;
    ``make_target`` replaces it altogether (a test's). The result is
    returned, not acted on: the caller decides what a failed validation means.
    ``on_target_accepted(index, how)`` fires once per target that is paid
    (the module doc). An experimenter's accept (``"manual"``) is taken only
    on a stable fixation before the press; with ``accept_pays`` ``"press"``
    that fixation is the measurement and is paid at the press, with
    ``"measured"`` the window after the press is, and is paid when it has
    been measured. The automated routine's (``"auto"``) is paid when it has
    measured the target. With ``pays``
    ``"within_limit"`` it fires only for a target whose measured error meets
    the worst-target limit (``cfg.accuracy_worst_limit_deg``), once it is
    measured. Returning False aborts the walk and keeps the measurements
    taken so far.
    """
    advance = cfg.calibration_advance if advance is None else advance
    timing = rig_timing(cfg, timing)
    if targets is not None:
        target_set = ""
        plan = [PlannedTarget((float(p[0]), float(p[1])), "", None) for p in targets]
    else:
        target_set, plan = validation_plan(cfg, screen, task_points_deg)
    positions = [planned.position for planned in plan]
    target = _ProcedureTarget(display, screen, clock, cfg, make_target, calibration_targets)
    walk = _Walk(
        tracker=tracker,
        display=display,
        screen=screen,
        clock=clock,
        poll_keys=poll_keys,
        correction=correction,
        make_target=target.make,
        advance=advance,
        timing=timing,
        progress=progress,
        stage="validating",
        cfg=cfg,
        on_target_accepted=on_target_accepted,
        pays=pays,
        limit_deg=cfg.accuracy_worst_limit_deg,
        accept_commits=True,
        accept_pays=accept_pays,
    )
    close = _recording_segment(tracker, "validation")
    measured: list[TargetError] = []
    fault = ""
    try:
        aborted = _walk_targets(walk, positions, results=measured)
    except _TrackerFault as stopped:
        # Not a miss and not a verdict: the tracker stopped delivering, so
        # nothing after this point would have been a measurement.
        aborted, fault = True, str(stopped)
    finally:
        close()
        display.flip()  # the last target off the screen, whatever happened
    style, shown = target.record()
    # After the segment closed: a backend's native samples are the ones its
    # recording just took in.
    measured, quality_note = _native_quality(tracker, measured, screen)
    by_position = {planned.position: planned for planned in plan}
    measured = [
        replace(
            entry,
            source=by_position[entry.target_px].source,
            in_calibration=by_position[entry.target_px].in_calibration,
        )
        if entry.target_px in by_position
        else entry
        for entry in measured
    ]
    result = ValidationResult(
        targets=tuple(measured),
        threshold_deg=cfg.accuracy_max_deg,
        t=clock.now(),
        advance=current_advance(advance),
        aborted=aborted,
        target_style=style,
        shown=shown,
        worst_threshold_deg=cfg.accuracy_worst_limit_deg,
        limit_rule=cfg.accuracy_limit_rule,
        fault=fault,
        target_set=target_set,
        quality_note=quality_note,
    )
    if fault:
        log.error(result.summary())
    else:
        log.log(logging.INFO if result.accepted or aborted else logging.WARNING, result.summary())
    return result


def drift_correct(
    tracker: EyeTracker,
    display: DisplayBackend,
    screen: Screen,
    clock: Clock,
    cfg: EyeTrackerConfig,
    correction: GazeCorrection,
    *,
    poll_keys: Callable[[], list[str]],
    advance: Advance | Callable[[], Advance] | None = None,
    target: tuple[float, float] = (0.0, 0.0),
    make_target: Callable[[tuple[float, float]], Stimulus] | None = None,
    calibration_targets: CalibrationTargets | None = None,
    progress: ProgressHook | None = None,
    timing: ProcedureTiming = DEFAULT_TIMING,
) -> DriftResult:
    """Measure the gaze offset on one target and, if it is a drift, apply it.

    The offset is measured with the corrections already in force, so what is
    added to ``correction`` is the residual. An offset over the rig's
    drift limit (``drift_max_deg``, by default the accuracy limit) is refused
    and reported: that is a calibration to redo, not a drift to absorb. The
    target is the calibration's, as validate()'s.

    The shift is applied only from a fixation that was measured: enough
    unique samples, with a position in enough of the window (the module
    doc). A missed or skipped target, an abort or a tracker fault returns a
    result that is not applied, with the reason in its ``note``.

    Its target is not paid: a reward here is the experimenter's own (the
    live monitor's Reward button, the pause menu).
    """
    advance = cfg.calibration_advance if advance is None else advance
    timing = rig_timing(cfg, timing)
    drawn = _ProcedureTarget(display, screen, clock, cfg, make_target, calibration_targets)
    walk = _Walk(
        tracker=tracker,
        display=display,
        screen=screen,
        clock=clock,
        poll_keys=poll_keys,
        correction=correction,
        make_target=drawn.make,
        advance=advance,
        timing=timing,
        progress=progress,
        stage="drift correcting",
        cfg=cfg,
    )
    close = _recording_segment(tracker, "drift correction")
    fault = ""
    outcome: TargetError | str = ABORT_KEY
    try:
        outcome = walk.measure(0, 1, target)
        # BACKSPACE has no previous target to step back to here; it just
        # measures again, which is what pressing it means anyway.
        while outcome == REDO_KEY:
            outcome = walk.measure(0, 1, target)
    except _TrackerFault as stopped:
        fault = str(stopped)
    finally:
        close()
        display.flip()
    now = clock.now()
    style, shown = drawn.record()

    def stated(result: DriftResult) -> DriftResult:
        """``result`` with the limit's rule and the correction now in force."""
        return replace(result, limit_rule=cfg.drift_limit_rule, correction_px=correction.offset)

    if fault:
        # The tracker stopped delivering: whatever position it last gave is
        # not where the eye is, and nothing is shifted by it.
        result = DriftResult(
            target,
            None,
            None,
            None,
            cfg.drift_limit_deg,
            False,
            now,
            f"tracker fault: {fault}",
            target_style=style,
            shown=shown,
            fault=fault,
        )
        result = stated(result)
        log.error(result.summary())
        return result
    if outcome == ABORT_KEY:
        result = DriftResult(
            target,
            None,
            None,
            None,
            cfg.drift_limit_deg,
            False,
            now,
            "aborted",
            target_style=style,
            shown=shown,
        )
        result = stated(result)
        log.warning(result.summary())
        return result
    assert isinstance(outcome, TargetError)

    def measured(result: DriftResult) -> DriftResult:
        """``result`` with what the fixation's window held."""
        return replace(
            result,
            n_unique=outcome.n_unique,
            valid_fraction=outcome.valid_fraction,
            sample_span=outcome.sample_span,
        )

    if outcome.gaze_px is None:
        result = DriftResult(
            target,
            None,
            None,
            None,
            cfg.drift_limit_deg,
            False,
            now,
            f"no gaze measured: {outcome.reason}" if outcome.reason else "no gaze measured",
            target_style=style,
            shown=shown,
            skipped=outcome.skipped,
        )
        result = measured(result)
        result = stated(result)
        log.warning(result.summary())
        return result
    offset = (target[0] - outcome.gaze_px[0], target[1] - outcome.gaze_px[1])
    offset_deg = screen.separation_deg(target, outcome.gaze_px)
    if offset_deg > cfg.drift_limit_deg:
        result = DriftResult(
            target,
            outcome.gaze_px,
            offset,
            offset_deg,
            cfg.drift_limit_deg,
            False,
            now,
            f"over the {cfg.drift_limit_deg:g}° drift limit — recalibrate (C)",
            target_style=style,
            shown=shown,
        )
        result = measured(result)
        result = stated(result)
        log.warning(result.summary())
        return result
    correction.shift_by(offset[0], offset[1], now)
    result = DriftResult(
        target,
        outcome.gaze_px,
        offset,
        offset_deg,
        cfg.drift_limit_deg,
        True,
        now,
        target_style=style,
        shown=shown,
    )
    result = stated(measured(result))
    log.info("%s; total correction now (%.1f, %.1f) px", result.summary(), *correction.offset)
    return result


__all__ = [
    "ABORT_KEY",
    "ACCEPT_KEYS",
    "NEW_PICTURE_KEY",
    "PROCEDURE_KEYS",
    "PROCEDURE_TRIAL_INDEX",
    "REDO_KEY",
    "SKIP_KEY",
    "DriftResult",
    "GazeCorrection",
    "PlannedTarget",
    "ProcedureTiming",
    "TargetError",
    "ValidationResult",
    "drift_correct",
    "target_maker",
    "target_record",
    "validate",
    "validation_plan",
    "validation_targets",
]
