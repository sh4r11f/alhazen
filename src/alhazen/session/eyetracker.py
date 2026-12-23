"""The session's view of its eye tracker: run the procedures, keep their
results, show them on the live monitor.

A tracker knows how to calibrate itself; it does not know that the session
wants a validation right after, that a new calibration voids the drift
corrections measured against the old one, that the live monitor should be
told at every stage, or that the results belong in the events table. That
is what :class:`EyeTrackerMonitor` holds, in one place, between the runner
(which calls it from the pause menu and the live monitor's buttons) and the
devices layer (which does the measuring)::

    pause menu / live monitor button
              │
              ▼
    EyeTrackerMonitor ── calibrate() ──▶ tracker.calibrate()
         │   │   │      validate() ────▶ procedures.validate()
         │   │   │      drift_correct() ▶ procedures.drift_correct()
         │   │   └── correction (GazeCorrection) ──▶ the input provider
         │   └────── emit(CALIBRATION / VALIDATION / DRIFT_CORRECTION) ──▶ event bus
         ├────────── panels() ──▶ the "Eye tracker" live monitor section
         │             (camera image, calibration, validation, drift)
         └────────── procedure ──▶ state["procedure"]: the live monitor's
                       guide panel while a procedure runs, and after one
                       that failed (session/procedure_guide.py)

Every result is a plain record from the devices layer; this module never
measures anything itself. The three capabilities a tracker may have beyond
the protocol — ``set_progress_hook``, ``camera_frame``, ``eye_status`` — are
looked up with ``hasattr`` here and nowhere else, so a tracker without them
(the EyeLink has no eye line, and its camera image comes only from its setup
screen; the mouse has no eye) gets the same session with those panels saying
so.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from alhazen.config.models import (
    IRIS_SIZE_RANGE_PX,
    LED_INTENSITY_RANGE,
    PUPIL_THRESHOLD_RANGE,
    EyeTrackerConfig,
    ir_refusal,
    led_intensity_range,
)
from alhazen.core.clock import Clock
from alhazen.devices.eyetracker.calibration_targets import CalibrationTargets
from alhazen.devices.eyetracker.camera_setup import (
    ALL_PHASES,
    SETUP,
    TRIALS,
    CameraContext,
    CameraOutcome,
    CameraRequest,
    Capability,
    rejected,
)
from alhazen.devices.eyetracker.data_quality import session_summary
from alhazen.devices.eyetracker.eye_naming import CAMERA_NAMING, eye_words
from alhazen.devices.eyetracker.guide import TARGET_COUNTS
from alhazen.devices.eyetracker.procedures import (
    ABORT_KEY,
    Advance,
    DriftResult,
    GazeCorrection,
    ValidationPays,
    ValidationResult,
    drift_correct,
    target_record,
    validate,
)
from alhazen.devices.eyetracker.protocol import (
    AUTO,
    PAYS_MEASURED,
    AcceptedHow,
    AcceptPays,
    CalibrationResult,
    CameraFrame,
    EyeTracker,
)
from alhazen.devices.eyetracker.settings import configured_settings, end_record, settings_record
from alhazen.devices.eyetracker.trackpixx_setup import (
    NO_REFLECTION,
    THRESHOLD_NOTE,
    illuminator_note,
    iris_held_note,
    search_limits_in_use,
    unset_species_notice,
)
from alhazen.display.backend import DisplayBackend
from alhazen.display.screen import Screen
from alhazen.errors import NoCameraImageYet, SessionError, TrackerError
from alhazen.session.camera_setup import STALE_FIT, CameraSetup
from alhazen.session.procedure_guide import (
    Kind,
    ProcedureGuide,
    ended_calibration,
    ended_drift,
    ended_validation,
    failed_with_error,
    progressed,
    started,
)

if TYPE_CHECKING:
    from alhazen.session.procedure_control import ProcedureControl

log = logging.getLogger(__name__)

# The live monitor section every panel here files under.
SECTION = "Eye tracker"

# How often a procedure's progress reaches the live monitor. A publish rebuilds
# every panel and, on a rig with a camera, reads a frame; the viewpixx
# calibration reports every 0.1 s refresh, which is more often than a page
# needs redrawing.
PROGRESS_PUBLISH_S = 0.5
# How often a host tracker's key poll serves the live monitor (_on_idle): fast
# enough that a pressed control feels immediate, far slower than the poll.
IDLE_SERVICE_S = 0.05

# How often a camera frame is sent to the live monitor while somebody is looking
# at the image (paused, or a procedure running): about fifteen a second. A
# frame travels on the live monitor's camera channel, not in a state publish, so
# each one costs a device read and a copy of a few tens of kilobytes rather
# than a rebuild of every panel. A TRACKPixx3 calibration reports every 0.1 s,
# which caps the stream at ten a second while it runs.
CAMERA_STREAM_S = 1.0 / 15.0

# How many times one calibration is started again because a tracking setting
# changed while a target was up.
MAX_WALK_RESTARTS = 20
# The camera-setup phase each procedure is (devices/eyetracker/camera_setup.py).
PHASE_OF_PROCEDURE = {
    "calibration": "calibration",
    "validation": "validation",
    "drift_correction": "drift",
}

# The live monitor status while any procedure runs. One word for all three: the
# server refuses commands unless the status is "paused", so this is also what
# keeps a second button press from landing mid-procedure.
PROCEDURE_STATUS = "calibrating"

# Where the panel's key hints send the experimenter. The pause menu lists the
# same keys (session/pause.py) and the live monitor has buttons for them.
CALIBRATE_HINT = "press C while paused, or the live monitor's Calibrate button"
VALIDATE_HINT = "press V while paused, or the live monitor's Validate button"
DRIFT_HINT = "press D while paused, or the live monitor's Drift-correct button"

# What a publish carries about a procedure: (status, message). Whatever the
# callable returns is ignored, so the runner's own publish method fits as is.
Publisher = Callable[[str, str], object]
# What a finished procedure emits: (event name, payload).
Emitter = Callable[[str, dict[str, Any]], object]
# Where streamed camera frames go: the live monitor's camera channel.
CameraSink = Callable[[CameraFrame], object]
# Where the live monitor's tracker settings come from: (setting, value) pairs.
SettingsSource = Callable[[], list[tuple[str, object]]]
# Where the live monitor's camera-setup requests come from, oldest first.
RequestsSource = Callable[[], list[CameraRequest]]
# Whether the operator has the eye camera on (the live monitor's camera_on).
CameraSwitch = Callable[[], bool]

# What the Camera panel and the Trial view say while the eye camera is off.
# Under the Camera panel's legend on a TRACKPixx3 whose rig file does not say
# which eye is which (eyetracker.camera_left_is).
CAMERA_NAMES_NOTE = (
    "L and R are the sides of the camera image. Which is the subject's left eye is not "
    "known on this rig: run the cover test and set eyetracker.camera_left_is."
)
CAMERA_OFF = "Eye camera is off. Turn it on with Eye camera in the live monitor's View controls."

# The tracker settings the live monitor can change, by the name the page sends
# (all TRACKPixx3 settings, devices/eyetracker/viewpixx.py).
IRIS_SIZE_SETTING = "iris_size_px"
# How far the camera panel's − and + move it, in camera px.
IRIS_SIZE_STEP_PX = 2
IRIS_SIZE_COARSE_STEP_PX = 10
LED_INTENSITY_SETTING = "led_intensity"
PUPIL_THRESHOLD_SETTING = "pupil_threshold"
# The calibration routine the operator chooses on the live monitor: 0 is the
# manual walk, 1 the automated one. Not a device setting, so not in
# TRACKER_SETTINGS; the monitor keeps it (``set_calibration_routine``).
CALIBRATION_ROUTINE_SETTING = "calibration_routine"
ROUTINE_LABELS = {"manual": "Manual", "auto": "Automated"}


@dataclass(frozen=True)
class TrackerSetting:
    """One setting the camera panel offers: what the page sends and shows,
    the tracker methods behind it (``getter``/``setter``, protocol.py), and how
    the log and the page word a change."""

    name: str
    label: str
    unit: str
    bounds: tuple[int, int]
    step: int
    getter: str
    setter: str
    noun: str  # in the log: "eye tracker's <noun> changed from ..."
    log_unit: str = ""
    zero_means: str | None = None  # what a value of 0 is called, if not a number
    slot: str = "advanced"  # its place on the Camera setup panel (camera_setup.SLOTS)

    @property
    def lower(self) -> str:
        """The label inside a sentence: lowercase, but an acronym stays as it is."""
        first = self.label.split()[0]
        return self.label if first.isupper() else self.label.lower()

    def show(self, value: int | None) -> str:
        """A value as the page and the messages write it."""
        if value is None:
            return "unknown"
        if value == 0 and self.zero_means is not None:
            return self.zero_means
        return f"{value} {self.unit}".strip()


TRACKER_SETTINGS = (
    TrackerSetting(
        IRIS_SIZE_SETTING,
        "Iris size",
        "px",
        IRIS_SIZE_RANGE_PX,
        IRIS_SIZE_STEP_PX,
        "iris_size",
        "set_iris_size",
        "expected iris size",
        " camera px",
        slot="size",
    ),
    TrackerSetting(
        LED_INTENSITY_SETTING,
        "IR intensity",
        "",
        LED_INTENSITY_RANGE,
        1,
        "led_intensity",
        "set_led_intensity",
        "IR intensity",
        slot="illuminator",
    ),
    TrackerSetting(
        PUPIL_THRESHOLD_SETTING,
        "Black threshold",
        "",
        PUPIL_THRESHOLD_RANGE,
        1,
        "pupil_threshold",
        "set_pupil_threshold",
        "black threshold",
        zero_means="auto",
        slot="pupil_threshold",
    ),
)
SETTINGS_BY_NAME = {setting.name: setting for setting in TRACKER_SETTINGS}


def validation_unresolved(validation: ValidationResult | None) -> bool:
    """Whether going on under this validation is an override to record: it
    did not pass, or a tracker fault stopped it. One the experimenter
    stopped (ESC) has no verdict and is not one — except where a validation
    is required before trials (the request before trial 1 says so itself)."""
    if validation is None:
        return False
    return bool(validation.fault) or not (validation.accepted or validation.aborted)


def failed_validation_record(validation: ValidationResult) -> dict[str, Any]:
    """What an event carries when the session goes on under a validation
    that did not pass: the numbers the decision was made on. Written by the
    pause menu's resume (RESUMED) and by the request before trial 1
    (CALIBRATION_CHOICE), under ``on_failed_validation`` in both."""
    return {
        "t": validation.t,
        "mean_error_deg": validation.mean_error_deg,
        "max_error_deg": validation.max_error_deg,
        "threshold_deg": validation.threshold_deg,
        "mean_threshold_deg": validation.threshold_deg,
        "worst_threshold_deg": validation.worst_limit_deg,
        "limit_rule": validation.limit_rule or None,
        "n_missed": validation.n_missed,
        "n_targets": len(validation.targets),
        "aborted": validation.aborted,
        "fault": validation.fault or None,
        "summary": validation.summary(),
    }


def eye_stat(status: str) -> dict[str, Any]:
    """The camera panel's eye line, as a stat strip entry.

    The viewpixx status text is either ``eyes: <which>`` or a loud sentence
    saying no eye is in the image; the first becomes a plain value, the
    second the one word ``none`` in the critical colour, so the strip is red
    exactly when the camera sees nothing to track.

    One word, not the sentence. The strip sits above the image, and a
    sentence wrapped it onto more lines, which pushed the image and the iris
    size control under it down the page each time the eye was lost and back
    up each time it was found: the control moved from under the pointer of
    whoever was stepping it. The sentence is the panel's alert instead
    (``eye_alert``), which the page shows under the image and the control,
    where it moves neither.
    """
    if NO_REFLECTION in status:
        # A pupil the tracker has no corneal reflection for is not a tracked
        # eye: two words in the strip, the line itself as the alert.
        return {"label": "eyes", "value": "no reflection", "status": "critical"}
    if status.startswith("eyes: "):
        return {"label": "eyes", "value": status[len("eyes: ") :]}
    return {"label": "eyes", "value": "none", "status": "critical"}


def eye_alert(status: str) -> str | None:
    """The camera panel's alert for an eye line: the tracker's own sentence
    when it is not ``eyes: <which>`` (no eye in the image), otherwise None."""
    if NO_REFLECTION in status:
        return status
    return None if status.startswith("eyes: ") else status


def better_eye_line(result: CalibrationResult) -> str | None:
    """The one line a Calibration panel says when the eye the session does
    not read fitted better by a clear margin (``CalibrationResult.
    better_other_eye``), naming the rig fields that would read it; None
    otherwise. Informational: nothing follows it."""
    better = result.better_other_eye()
    if better is None:
        return None
    (read,) = result.required_eyes
    whose = "camera's " if result.eye_naming == CAMERA_NAMING else ""
    return (
        f"The {whose}{better.eye} eye, which this session does not read, fitted better: mean "
        f"fitted error {better.mean_error_deg:.2f}° against {read.mean_error_deg:.2f}° for the "
        f"{whose}{read.eye} eye, with {better.n_measured} of {result.n_targets} targets measured. "
        f"To read it, set eyetracker.eye: {better.eye} in the rig file (and monocular: true to "
        "calibrate that eye alone)."
    )


def calibration_eyes(result: CalibrationResult) -> dict[str, Any]:
    """What a Calibration panel shows of each calibrated eye, side by side:
    ``eye_results``, one column per eye (left before right) with its targets
    measured, mean and worst fitted error and the share of the walk's eye
    looks that had a pupil, and a pupil with a reflection; and ``eye_note``,
    the better-eye line, when there is one. Empty for a result that carries
    no eye records."""
    eyes = result.calibrated_eyes
    if not eyes:
        return {}
    whose = "camera's " if result.eye_naming == CAMERA_NAMING else ""

    def degrees(value: float | None) -> str:
        return "—" if value is None else f"{value:.2f}°"

    def share(value: float | None) -> str:
        return "—" if value is None else f"{round(100 * value)}%"

    columns = []
    for eye in eyes:
        worst = degrees(eye.worst_error_deg)
        if eye.worst_error_deg is not None and eye.worst_target is not None:
            worst += f" at target {eye.worst_target}"
        columns.append(
            {
                "eye": f"{whose}{eye.eye} eye",
                "role": "read by the session" if eye.required else "not read",
                "measured": f"{eye.n_measured} of {result.n_targets}",
                "mean": degrees(eye.mean_error_deg),
                "worst": worst,
                "pupil": share(eye.pupil_fraction),
                "reflection": share(eye.reflection_fraction),
                **({"status": "critical"} if eye.required and eye.unmeasured_targets else {}),
            }
        )
    data: dict[str, Any] = {"eye_results": columns}
    line = better_eye_line(result)
    if line is not None:
        data["eye_note"] = line
    return data


def _map_eye(label: str, key: str, targets: list[dict[str, Any]]) -> dict[str, Any]:
    """One eye of a target map: its targets, and the mean and worst of the
    errors that were measured (none of either when nothing was)."""
    errors = [(t["error_deg"], t["n"]) for t in targets if t["error_deg"] is not None]
    worst = max(errors) if errors else None
    return {
        "eye": key,
        "label": label,
        "targets": targets,
        "mean_deg": sum(e for e, _ in errors) / len(errors) if errors else None,
        "worst_deg": worst[0] if worst else None,
        "worst_target": worst[1] if worst else None,
    }


def _map_target(
    n: int,
    target_px: tuple[float, float],
    gaze_px: tuple[float, float] | None,
    error_deg: float | None,
    deg: Callable[[float], float],
    *,
    reason: str = "",
) -> dict[str, Any]:
    """One target of a target map, in degrees with y up: where it was, the
    gaze measured on it and that gaze's offset from it (right and up are
    positive), or "missing" with nothing invented in their place."""
    at = [deg(target_px[0]), deg(target_px[1])]
    entry: dict[str, Any] = {
        "n": n,
        "at": at,
        "state": "missing",
        "gaze": None,
        "offset": None,
        "error_deg": None,
    }
    if gaze_px is not None and error_deg is not None:
        gaze = [deg(gaze_px[0]), deg(gaze_px[1])]
        entry.update(
            state="collected",
            gaze=gaze,
            offset=[gaze[0] - at[0], gaze[1] - at[1]],
            error_deg=float(error_deg),
        )
    if reason:
        entry["reason"] = reason
    return entry


def validation_target_map(
    result: ValidationResult, deg: Callable[[float], float], *, eye: str = ""
) -> dict[str, Any] | None:
    """A validation as the operator's target map: every target where it was
    shown, with the gaze measured on it, or said to be missing. A measured
    target over the worst-target limit is "rejected". None for a result
    with no targets. ``eye`` is the eye the session reads, in the rig's
    words; the validation measures that one gaze."""
    if not result.targets:
        return None
    targets = []
    for n, target in enumerate(result.targets, start=1):
        entry = _map_target(
            n, target.target_px, target.gaze_px, target.error_deg, deg, reason=target.reason
        )
        if entry["error_deg"] is not None and entry["error_deg"] > result.worst_limit_deg:
            entry["state"] = "rejected"
        targets.append(entry)
    label = {"average": "Both eyes, averaged"}.get(
        eye, f"{eye.capitalize()} eye" if eye else "Gaze"
    )
    return {
        "kind": "validation",
        "layout": result.target_set,
        "unit": "deg",
        "limits": {"mean_deg": result.threshold_deg, "worst_deg": result.worst_limit_deg},
        "eyes": [_map_eye(label, eye or "gaze", targets)],
    }


def calibration_target_map(
    result: CalibrationResult, deg: Callable[[float], float]
) -> dict[str, Any] | None:
    """A calibration as the operator's target map, one map per eye the
    device fitted (left before right): each target, and where the fitted
    model puts that eye's fixation on it. None for a result that carries no
    targets (a tracker that lays out and fits its own, the EyeLink): no
    positions are assumed for it."""
    if not result.targets:
        return None
    whose = "Camera's " if result.eye_naming == CAMERA_NAMING else ""
    eyes = []
    for side in ("left", "right"):
        targets = [
            _map_target(
                n,
                target.target_px,
                getattr(target, f"{side}_px"),
                getattr(target, f"{side}_error_deg"),
                deg,
            )
            for n, target in enumerate(result.targets, start=1)
        ]
        if any(t["state"] != "missing" for t in targets):
            label = f"{whose}{side} eye"
            eyes.append(_map_eye(label[0].upper() + label[1:], side, targets))
    if not eyes:
        return None
    return {
        "kind": "calibration",
        "layout": result.layout,
        "unit": "deg",
        "limits": None,
        "fitted": True,
        "eyes": eyes,
    }


def grey_record(frame: CameraFrame) -> dict[str, Any] | None:
    """A frame's grey levels as the page shows them beside the pupil
    threshold: ``{mean, eyes: [{eye, pupil, iris}]}`` on the camera's 0 to
    255 scale, each eye under the name its marker has, or None from a tracker
    that measures none (``CameraFrame.grey``). They travel with the frame,
    as ``eye_markers`` do. A level is null where the region had no pixel."""
    grey = frame.grey
    if grey is None:
        return None
    return {
        "mean": round(float(grey.mean), 1),
        "eyes": [
            {
                "eye": eye.eye,
                "pupil": None if eye.pupil is None else round(float(eye.pupil), 1),
                "iris": None if eye.iris is None else round(float(eye.iris), 1),
            }
            for eye in grey.eyes
        ],
    }


def eye_markers(frame: CameraFrame) -> list[dict[str, Any]] | None:
    """A frame's eyes as the page draws them: one ``{eye, x, y, iris_px}`` per
    eye the tracker found, in the frame's own px, or None when the tracker
    cannot say where the eyes are (``CameraFrame.eyes``). From a tracker
    that reads the corneal reflections, each eye also carries ``reflection``:
    ``[x, y]`` in the same px, or null for a pupil with none.

    Rounded to a hundredth of a px: these travel with every streamed frame,
    and nothing on the page is drawn finer than that.
    """
    if frame.eyes is None:
        return None
    return [
        {
            "eye": eye.eye,
            "x": round(float(eye.x), 2),
            "y": round(float(eye.y), 2),
            "iris_px": round(float(eye.iris_px), 2),
            **(
                {
                    "reflection": (
                        [round(float(eye.reflection_x), 2), round(float(eye.reflection_y), 2)]
                        if eye.reflection_x is not None and eye.reflection_y is not None
                        else None
                    )
                }
                if frame.reflections_read
                else {}
            ),
        }
        for eye in frame.eyes
    ]


def encode_image(pixels: Any) -> str:
    """A grayscale frame as base64 of its row-major bytes — what the page's
    ``image`` form decodes straight into a canvas."""
    return base64.b64encode(pixels.tobytes()).decode("ascii")


PaidProcedure = Literal["calibration", "validation"]


class _TargetPayer:
    """A shared walk's ``on_target_accepted``: pays through the monitor's
    hook, and when the payment fails stops the walk (returns False) and
    keeps the error, which the monitor raises once the walk's result is on
    the record."""

    def __init__(
        self,
        on_target: Callable[[PaidProcedure, int, AcceptedHow], None] | None,
        procedure: PaidProcedure,
    ) -> None:
        self._on_target = on_target
        self._procedure = procedure
        self.failure: SessionError | None = None
        self.hook: Callable[[int, AcceptedHow], bool] | None = (
            self._pay if on_target is not None else None
        )

    def _pay(self, index: int, how: AcceptedHow) -> bool:
        assert self._on_target is not None
        try:
            self._on_target(self._procedure, index, how)
        except SessionError as error:
            self.failure = error
            return False
        return True


class EyeTrackerMonitor:
    """One session's eye-tracker procedures and what they found.

    ``poll_keys`` is where the procedures read the experimenter's keys from;
    ``publisher`` and ``emit`` are set by the runner once it exists, because
    the live monitor publish and the event bus are its.
    """

    def __init__(
        self,
        tracker: EyeTracker,
        display: DisplayBackend,
        screen: Screen,
        clock: Clock,
        cfg: EyeTrackerConfig,
        *,
        poll_keys: Callable[[], list[str]],
        subject_kind: str | None = None,
        calibrate_key_label: str | None = "C",
    ) -> None:
        self._tracker = tracker
        # The session's subject as its task declares, None when undeclared:
        # what the IR control's range is cut to (setting_bounds).
        self._subject_kind = subject_kind
        self._display = display
        self._screen = screen
        self._clock = clock
        self._cfg = cfg
        self._poll_keys = poll_keys
        self._calibrate_hint = (
            CALIBRATE_HINT.replace("press C", f"press {calibrate_key_label}")
            if calibrate_key_label is not None
            else "use the live monitor's Calibrate button while paused"
        )
        # The calibration's target, which validation and drift correction
        # draw too (procedures.py): the tracker's own when it draws one (the
        # EyeLink, the TRACKPixx3), so the picture deck carries on from the
        # calibration; else one of this monitor's, kept for the session, from
        # the rig's choice — the standard target, still, on a stand-in.
        self.calibration_targets: CalibrationTargets = getattr(
            tracker, "calibration_targets", None
        ) or CalibrationTargets(cfg.calibration_target)
        # The drift corrections in force, consulted by the input provider on
        # every gaze position (session/builder.py make_input_provider).
        self.correction = GazeCorrection()
        self.calibration: CalibrationResult | None = None
        self.validation: ValidationResult | None = None
        self.awaiting_validation = False
        # Every validation this session ran, as its event payload, in order:
        # what the per-session data-quality summary is written from.
        self.validations: list[dict[str, Any]] = []
        # The task's own validation points, degrees from the screen centre
        # (Task.validation_points_deg), set by the builder; measured after
        # the rig's on every validation.
        self.task_validation_points_deg: tuple[tuple[float, float], ...] = ()
        self.drift: DriftResult | None = None
        self.publisher: Publisher | None = None
        self.emit: Emitter | None = None
        self._last_publish = float("-inf")
        # The stage of the last publish: the first report of a new stage (the
        # calibration guide's wait, the first target) is published at once,
        # whatever the throttle says, because it is the experimenter's only
        # word on what the subject's screen — which shows nothing but
        # targets — is waiting for.
        self._published_stage: str | None = None
        # The newest camera frame, and why the last read failed (warned once
        # per distinct reason, not once per publish).
        self._frame: CameraFrame | None = None
        self._camera_fault: str | None = None
        # Set by the runner when a live monitor is open: frames then stream to it
        # (stream_camera), and state publishes stop carrying the pixels.
        self.camera_sink: CameraSink | None = None
        # Set by the runner with the camera sink: the operator's switch. While
        # it is off no frame is read for the live monitor at all.
        self.camera_enabled: CameraSwitch | None = None
        self._last_stream = float("-inf")
        # The frame last sent to the sink (stream_camera sends each one once).
        self._sent_frame: CameraFrame | None = None
        # Set by the runner with the camera sink: the settings the page sent.
        self.settings_source: SettingsSource | None = None
        # Each tracker setting's value as last read or set, by setting name;
        # absent until read (the device is only asked between trials). The
        # pupil threshold reads as None until a value is set: the device
        # cannot say whether it is automatic.
        self.setting_values: dict[str, int | None] = {}
        # Set by the runner with the camera sink: the page's named camera
        # requests (session/camera_setup.py).
        self.requests_source: RequestsSource | None = None
        # The Camera setup's bookkeeping: generations, outcomes, the record.
        self.setup = CameraSetup(
            clock,
            capabilities=self.camera_capabilities,
            execute=self._execute_camera_request,
            on_tracking_change=self._tracking_changed,
            emit=self._emit,
        )
        # What the tracker last declared for the camera setup, and whether
        # it may be asked again now (never while trials run: _camera).
        self._declared: list[Capability] = []
        self._read_device_now = True
        # Why the fit the tracker holds may not be used, or None: set by a
        # tracking change, cleared by a calibration made after it.
        self.fit_stale: str | None = None
        self._last_idle = float("-inf")
        self._idle_phase: str | None = None
        # A tracking change arrived while a target was being measured: the
        # walk is stopped at its next read (_walk_commands, _walk_keys).
        self._stop_walk = False
        # The stop was taken by a calibration walk, which then starts again.
        self._restart_walk = False
        # A tracking change arrived during a calibration whose walk the
        # tracker's own host runs: only the tracker can say whether the fit
        # came after it (``camera_fit_is_fresh``).
        self._ask_fit_fresh = False
        # A TRACKPixx3's camera set-up as last read (the suggested iris size,
        # the search limits), for the Camera panel; None until read.
        self._iris_suggestion: dict[str, Any] | None = None
        self._search_limits: dict[str, list[int]] | None = None
        # Called with every calibration the tracker reports as taken, from
        # whichever procedure ran it (the request before trial 1, the pause
        # menu, the live monitor): the builder records it in the rig's
        # calibration ledger (session/startup_calibration.py).
        self.on_calibrated: Callable[[CalibrationResult], None] | None = None
        # Called for each target of a walk that is paid, with the procedure,
        # the target's one-based number and how it was accepted ("manual" at
        # the experimenter's press, "auto" when the routine took it). The
        # runner pays from it; what it raises ends the walk.
        self.on_target_accepted: Callable[[PaidProcedure, int, AcceptedHow], None] | None = None
        # What a validation target is paid for (the
        # task's ``reward.validation_pays``, set with the hook above).
        self.validation_pays: ValidationPays = "fixation"
        # When an experimenter's accept is paid (the task's
        # ``reward.accept_pays``): when the target is measured, or at the
        # press.
        self.accept_pays: AcceptPays = PAYS_MEASURED
        # The live monitor's guide to the procedure running now, or to the
        # last one if it failed or was stopped and nobody has resumed since
        # (``procedure``, ``dismiss_procedure``); None otherwise.
        self._guide: ProcedureGuide | None = None
        # How the running walk advances ("manual"/"auto"), for the guide's
        # instruction while a target is up.
        self._guide_advance: str = cfg.calibration_advance
        # The calibration routine in force: the rig's until the operator picks
        # the other one on the live monitor (set_calibration_routine).
        self._routine: Advance = cfg.calibration_advance
        # How many procedures are running: a calibration runs its validation
        # inside itself, and only the outermost one's end is published.
        self._depth = 0
        # The one-line verdicts of the procedures the outermost one ran, for
        # the publish at its end.
        self._verdicts: list[str] = []
        # Set by the runner when a live monitor is open: the page's hold on a
        # running procedure — its Resume/Back/Pause read by the walk, the
        # Trial view's picture of the targets, the gaze while one is measured
        # (session/procedure_control.py).
        self.control: ProcedureControl | None = None

    # ------------------------------------------------------------------
    # Procedures
    # ------------------------------------------------------------------

    def calibrate(self) -> CalibrationResult:
        """Calibrate, then validate if the rig asks for it.

        A calibration the tracker reports as good replaces the gaze model, so
        the corrections and the validation measured against the old one are
        cleared here — a "passed" from an hour ago must not sit on the
        live monitor next to a model it never measured.
        """
        with self._procedure("calibration", "calibrating", self._routine):
            return self._calibrate()

    def _calibrate(self) -> CalibrationResult:
        # The viewpixx and EyeLink backends report their stages; a tracker
        # without the hook simply reports nothing between start and result.
        set_hook = getattr(self._tracker, "set_progress_hook", None)
        if set_hook is not None:
            set_hook(self._on_progress)
        # A tracker whose host runs the walk gives the session its key poll,
        # so the camera setup's requests are taken while nothing reports.
        set_idle = getattr(self._tracker, "set_idle_hook", None)
        if set_idle is not None:
            set_idle(self._on_idle)
        # A walk alhazen draws reads the live monitor's Resume/Back/Pause too
        # (protocol.py set_command_source); one that runs elsewhere does not.
        set_source = getattr(self._tracker, "set_command_source", None)
        if set_source is not None:
            set_source(self._walk_commands)
        set_accept_pays = getattr(self._tracker, "set_calibration_accept_pays", None)
        if set_accept_pays is not None:
            set_accept_pays(self.accept_pays)
        set_target_hook = getattr(self._tracker, "set_calibration_target_hook", None)
        on_target = self.on_target_accepted
        if set_target_hook is not None and on_target is not None:
            # A tracker that says only which target (a backend written before
            # the hook carried how) is taken as the routine's.
            set_target_hook(lambda index, how=AUTO: on_target("calibration", index, how))
        self._stop_walk = False
        self._ask_fit_fresh = False
        self._restart_walk = False
        try:
            reported = self._tracker.calibrate()
            restarts = 0
            # A tracking change stopped the walk: the targets measured before
            # it belong to other settings, so the calibration starts again
            # from its first target. Bounded, so a stuck page cannot loop it.
            while self._restart_walk and restarts < MAX_WALK_RESTARTS:
                self._restart_walk = False
                restarts += 1
                log.info("calibration restarted after a tracking change (%d)", restarts)
                self._stage("calibrating", "started again after a tracking change")
                reported = self._tracker.calibrate()
        finally:
            if set_target_hook is not None and on_target is not None:
                set_target_hook(None)
            if set_hook is not None:
                set_hook(None)
            if set_source is not None:
                set_source(None)
        result = reported if reported is not None else self._no_result()
        self.calibration = result
        if result.ok is True and not result.aborted:
            self.awaiting_validation = (
                self._cfg.validate_after_calibration and self._cfg.validation_on_command
            )
        self._fit_made(result)
        self._end_guide(ended_calibration, result, result.summary())
        log.log(logging.INFO if result.ok else logging.WARNING, result.summary())
        correction_reset = bool(
            result.ok or self._calibration_was_cleared(result) or self._failed_walk(result)
        )
        if correction_reset:
            # The gaze model changed — a new fit, or none at all: a TRACKPixx3
            # walk stopped after it began has cleared the device. What was
            # measured against the old model says nothing about this one.
            self.correction.reset(result.t)
            self.validation = None
            self.drift = None
        ledger: str | None = None
        # A failed walk is recorded too: the device may hold its fit, and the
        # ledger's newest record must then be this one, which is never
        # offered for reuse, and not the good calibration before it.
        if (result.ok is True or self._failed_walk(result)) and self.on_calibrated is not None:
            try:
                self.on_calibrated(result)
                ledger = "recorded"
            except OSError as error:
                # The ledger is what lets a LATER session offer this
                # calibration for reuse; failing to write it changes nothing
                # about this one, which is calibrated. It goes on the
                # CALIBRATION event below, so the run's own record says so,
                # and the next session will not offer this one for reuse.
                ledger = f"not recorded in the rig's calibration ledger: {error}"
                log.error("calibration %s", ledger)
        # What the target looked like, and each one shown, in order: where,
        # which picture, when — with the session seed, enough to recover a
        # random picture order. Only from a tracker that draws a target; a
        # stand-in's event is what it always was. Validation and drift
        # correction record theirs in the same shape (procedures.py).
        self._emit(
            "CALIBRATION",
            {
                "ok": result.ok,
                "aborted": result.aborted,
                "layout": result.layout,
                "n_targets": result.n_targets,
                "eye": result.eye,
                # A TRACKPixx3's: whose left and right ``eye`` and the
                # targets' fields name ("subject", or "camera" when the rig
                # file does not say which eye is which), and the camera eye
                # read. Absent for a tracker with no such distinction.
                **(
                    {"eye_naming": result.eye_naming, "camera_eye": result.camera_eye}
                    if result.eye_naming is not None
                    else {}
                ),
                "advance": result.advance,
                "note": result.note,
                # A TRACKPixx3's: what the walk measured for each eye it
                # required, whether the targets could be checked, the fit
                # error limit in force and the device state the walk started
                # from. Absent for a tracker that has none of these.
                **result.measurement_record(),
                # The drift corrections were dropped with the old gaze model,
                # at ``t_result``: what an offline reader resets on
                # (analysis/io/drift.py). Absent when they were kept.
                **({"correction_reset": True, "t_result": result.t} if correction_reset else {}),
                # Whether the rig's calibration ledger holds it; absent for a
                # session that keeps no ledger or a calibration that did not
                # take, so those events are what they always were.
                **({"ledger": ledger} if ledger is not None else {}),
                # What the tracker's own host said of its calibration and of
                # its validation, apart (EyeLink); absent for a tracker with
                # no such host, so those events are what they always were.
                **{
                    name: said.as_dict()
                    for name, said in (
                        ("host_calibration", result.host_calibration),
                        ("host_validation", result.host_validation),
                    )
                    if said is not None
                },
                # Each target's fitted gaze and error per eye, when the tracker
                # can compute them (the TRACKPixx3); empty otherwise.
                "targets": [
                    {
                        "target_px": list(target.target_px),
                        "left_px": list(target.left_px) if target.left_px else None,
                        "right_px": list(target.right_px) if target.right_px else None,
                        "left_error_deg": target.left_error_deg,
                        "right_error_deg": target.right_error_deg,
                    }
                    for target in result.targets
                ],
                **target_record(result.target_style, result.shown),
            },
        )
        # No validation of a calibration that did not happen (aborted) or
        # that the tracker itself already calls bad — the experimenter's next
        # move is to calibrate again, not to measure how bad.
        if (
            self._cfg.validate_after_calibration
            and not self._cfg.validation_on_command
            and not result.aborted
            and result.ok is not False
        ):
            self.validate()
        return result

    def _fit_made(self, result: CalibrationResult) -> None:
        """Whether a calibration that just ended is a fit made under the
        tracking settings in force now: if so the stale mark comes down."""
        if result.aborted or result.ok is False:
            return
        self.setup.advance()
        if self.fit_stale is None:
            return
        fresh = not self._stop_walk and not self._restart_walk
        if fresh and self._ask_fit_fresh:
            # Only a tracker whose host runs the walk is asked; anything but
            # a plain yes leaves the fit stale.
            says = getattr(self._tracker, "camera_fit_is_fresh", None)
            fresh = says is not None and says() is True
        if fresh:
            log.info("the calibration was made after the last tracking change: fit is current")
            self.fit_stale = None
        else:
            log.warning("calibration finished, but not after the last tracking change: stale")

    def _walk_commands(self, accepted: Any) -> list[str]:
        """What a tracker's own walk reads between keys: the stop a tracking
        change asks for, then the live monitor's Resume/Back/Pause."""
        if self._stop_walk and "pause" in accepted:
            self._stop_walk = False
            self._restart_walk = True
            return ["pause"]
        return self.control.walk_source(accepted) if self.control is not None else []

    def _tracking_changed(self, label: str) -> None:
        """A tracking change may have reached the device: what the tracker
        measures is no longer what the fit, its validation and the drift
        corrections were made on."""
        now = self._clock.now()
        self.setup.advance()
        self.fit_stale = f"{label} changed. {STALE_FIT}"
        self.correction.reset(now)
        self.validation = None
        self.drift = None
        log.warning("eye tracker: %s", self.fit_stale)
        if self._depth == 0:
            return
        if hasattr(self._tracker, "camera_fit_is_fresh"):
            self._ask_fit_fresh = True
        elif self._guide is not None and self._guide.step is not None:
            # A target is up: its samples and the ones before it were taken
            # under other settings.
            self._stop_walk = True

    def _calibration_was_cleared(self, result: CalibrationResult) -> bool:
        """Did a calibration that was not completed leave the tracker with no
        calibration? Only a tracker that can say (``calibration_state``) is
        asked, and only after an abort."""
        if not result.aborted:
            return False
        state = getattr(self._tracker, "calibration_state", None)
        return state is not None and state() is False

    @staticmethod
    def _failed_walk(result: CalibrationResult) -> bool:
        """Did a walk that began end as failed? The device then holds a new
        fit (one with an unmeasured target) or none: either way not the model
        the drift corrections were measured against."""
        return result.ok is False and result.device_state is not None

    def _no_result(self) -> CalibrationResult:
        """The record for a tracker whose calibrate() reports nothing (the
        mouse, a scripted replay): a calibration of unknown outcome, said so."""
        return CalibrationResult(
            ok=None,
            layout=self._cfg.calibration_type,
            n_targets=TARGET_COUNTS.get(self._cfg.calibration_type, 0),
            eye="none (this tracker has no eye to calibrate)",
            advance=self._routine,
            t=self._clock.now(),
            note="this tracker reports no calibration result",
        )

    def validate(self, advance: Advance | None = None) -> ValidationResult:
        """Measure the calibration's error on its own targets; see procedures.py.

        ``advance`` sets how this one walk moves from target to target. None,
        the default and what the pause menu's V passes, keeps the usual rule
        (``_advance``: the rig's setting, or "auto" on a simulated display).
        The validation a block break runs by itself passes "auto" when nobody
        may be at the keyboard to accept a target (session/pause_control.py).
        """
        walk = advance if advance is not None else self._advance()
        with self._procedure("validation", "validating", walk or self._routine):
            return self._validate(walk)

    def _validate(self, advance: Advance | None) -> ValidationResult:
        pay = _TargetPayer(self.on_target_accepted, "validation")
        result = validate(
            self._walk_tracker(),
            self._display,
            self._screen,
            self._clock,
            self._cfg,
            poll_keys=self._walk_keys,
            correction=self.correction,
            advance=advance if advance is not None else self._current_routine,
            calibration_targets=self.calibration_targets,
            progress=self._on_progress,
            on_target_accepted=pay.hook,
            pays=self.validation_pays,
            accept_pays=self.accept_pays,
            task_points_deg=self.task_validation_points_deg,
        )
        self.validation = result
        self.awaiting_validation = False
        payload = result.payload()
        self.validations.append(payload)
        self._end_guide(ended_validation, result, result.summary())
        # The procedure logged its verdict; the per-target errors follow it
        # here, in the log as well as the event payload. For an experiment
        # whose design names a validation limit, the log is where "which
        # validation was accepted, and how good was it" has to be answerable
        # without parsing JSON.
        per_target = ", ".join(
            f"{i + 1}: {t.error_deg:.2f}°" if t.error_deg is not None else f"{i + 1}: missed"
            for i, t in enumerate(result.targets)
        )
        log.log(
            logging.INFO if result.accepted or result.aborted else logging.WARNING,
            "validation per target: %s",
            per_target or "none measured",
        )
        self._emit("VALIDATION", payload)
        if pay.failure is not None:
            raise pay.failure
        return result

    def data_quality_summary(self) -> dict[str, Any]:
        """The session's eye-tracking data quality (data_quality.py): every
        validation's accuracy in nominal and physical degrees, precision and
        data loss per target, and what the tracker was set to."""
        # The rig's settings as session.json records them (settings_record):
        # one record, written in both files, not two lists kept in step.
        return session_summary(
            self.validations,
            tracker=configured_settings(self._cfg, self._screen.px_per_deg),
        )

    def settings_record(self, subject_kind: str | None, utc: str) -> dict[str, Any]:
        """session.json's ``eyetracker`` before trial 1: what the rig asked
        of the tracker, what the device reports, and whether its species
        mode suits the subject (devices/eyetracker/settings.py). Reads the
        device; never raises for one that will not answer."""
        return settings_record(
            self._cfg,
            self._tracker,
            subject_kind=subject_kind,
            px_per_deg=self._screen.px_per_deg,
            utc=utc,
        )

    def settings_end_record(self, start: dict[str, Any], utc: str) -> dict[str, Any]:
        """The device read again at teardown, and what changed since
        ``start`` (``settings_record``'s return)."""
        record = end_record(start, self._tracker, utc)
        if self.setup.changes or self.fit_stale is not None:
            # Every camera-setup request that may have reached the device.
            record["camera_setup"] = self.setup.record(self.fit_stale)
        return record

    def setting_bounds(self, setting: TrackerSetting) -> tuple[int, int]:
        """The range the page may ask for: the setting's own, or for the IR
        intensity what this session's subject may be given (1-15 only for a
        declared monkey on a rig that says ``species: nhp``)."""
        if setting.name == LED_INTENSITY_SETTING:
            return led_intensity_range(self._cfg.species, self._subject_kind)
        return setting.bounds

    def drift_correct(self) -> DriftResult:
        """Measure the offset on a centre target and apply it if it is a drift."""
        walk = self._advance()
        with self._procedure("drift_correction", "drift correcting", walk or self._routine):
            return self._drift_correct(walk)

    def _drift_correct(self, advance: Advance | None) -> DriftResult:
        result = drift_correct(
            self._walk_tracker(),
            self._display,
            self._screen,
            self._clock,
            self._cfg,
            self.correction,
            poll_keys=self._walk_keys,
            advance=advance if advance is not None else self._current_routine,
            calibration_targets=self.calibration_targets,
            progress=self._on_progress,
        )
        self.drift = result
        self._end_guide(ended_drift, result, result.summary())
        self._emit("DRIFT_CORRECTION", result.payload())
        return result

    def _walk_keys(self) -> list[str]:
        """The keys a validation or drift-correction walk reads: the rig's,
        then the live monitor's Resume/Back/Pause as the keys they stand for."""
        keys = list(self._poll_keys())
        if self.control is not None:
            keys += self.control.walk_keys()
        if self._stop_walk:
            # A tracking change during this walk: stop it, never finish it on
            # targets measured under two settings.
            self._stop_walk = False
            keys.append(ABORT_KEY)
        return keys

    def _walk_tracker(self) -> EyeTracker:
        """The tracker a validation or drift correction reads gaze from: with
        a live monitor open, one that also shows that gaze on the Trial view."""
        if self.control is None:
            return self._tracker
        tracker: EyeTracker = self.control.gaze_tracker(self._tracker, self.correction)
        return tracker

    def _advance(self) -> Advance | None:
        """The routine in force — except on a simulated display, where
        nobody is at the keyboard to accept a target, so only ``auto`` can
        ever finish. None means "the routine in force"."""
        return "auto" if self._display.kind == "simulated" else None

    def _current_routine(self) -> Advance:
        return self._routine

    @property
    def calibration_routine(self) -> dict[str, Any]:
        """The live monitor's ``state["calibration_routine"]``: which routine
        is in force, and the automated one's parameters as the rig config set
        them (shown, not editable, on the page)."""
        return {
            "setting": CALIBRATION_ROUTINE_SETTING,
            "advance": self._routine,
            "rig_default": self._cfg.calibration_advance,
            "fixation_ms": self._cfg.calibration_auto_fixation_ms,
            "settle_ms": self._cfg.calibration_auto_settle_ms,
            # The EyeLink's Host PC paces its own automatic calibration.
            "tracker_paced": self._cfg.backend == "eyelink",
        }

    def set_calibration_routine(self, advance: Advance) -> str:
        """Choose the manual or the automated calibration routine for the
        rest of the session; returns the line to show. A walk that is running
        follows the choice from its next frame, with every key working as
        before. The automated routine's parameters stay the rig config's."""
        previous = self._routine
        if advance == previous:
            return f"Calibration routine is already {ROUTINE_LABELS[advance].lower()}."
        setter = getattr(self._tracker, "set_calibration_advance", None)
        if setter is not None:
            try:
                setter(advance)
            except (RuntimeError, TrackerError) as e:
                log.error("calibration routine not changed: %s", e)
                return f"Calibration routine not changed: {e}"
        self._routine = advance
        if self._depth > 0 and self._display.kind != "simulated":
            self._guide_advance = advance
        log.info("calibration routine changed from %s to %s", previous, advance)
        self._emit("CALIBRATION_ROUTINE", {"advance": advance, "previous": previous})
        return (
            f"Calibration routine set to {ROUTINE_LABELS[advance].lower()} "
            f"(was {ROUTINE_LABELS[previous].lower()})."
        )

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    @contextmanager
    def _procedure(self, kind: Kind, stage: str, advance: str) -> Iterator[None]:
        """One procedure, from its first publish to its last.

        It opens the live monitor's guide (``procedure``) before the stage's
        first publish, so that publish already carries it. A procedure that
        raises leaves its guide failed with the error, never "running". The
        end of the outermost one (a calibration runs its validation inside
        itself) is published with the guide as it ended — gone after a
        success, kept after a failure — because not every caller publishes
        after a procedure: the calibration request before trial 1 does not,
        and without this its panel would still be asking for SPACE.
        """
        if self._depth == 0:
            self._verdicts = []
        self._depth += 1
        self._guide = started(kind, self._clock.now())
        self._guide_advance = advance
        if self.control is not None:
            self.control.begin(kind, self._tracker, self._cfg)
        try:
            self._stage(stage, "starting")
            yield
        except BaseException as error:
            if self._guide is not None and self._guide.outcome == "running":
                self._guide = failed_with_error(self._guide, error, self._clock.now())
            raise
        finally:
            self._depth -= 1
            if self._depth == 0:
                line = " · ".join(self._verdicts) or f"{stage}: stopped"
                if self.control is not None:
                    self.control.end(line)
                if self.publisher is not None:
                    self.publisher(PROCEDURE_STATUS, line)

    def _end_guide(
        self,
        ended: Callable[[ProcedureGuide, Any], ProcedureGuide | None],
        result: CalibrationResult | ValidationResult | DriftResult,
        verdict: str,
    ) -> None:
        """The guide once ``result`` is in: None after a success, the failure
        kept otherwise (procedure_guide.ended_*)."""
        self._verdicts.append(verdict)
        if self._guide is not None:
            self._guide = ended(self._guide, result)

    @property
    def procedure(self) -> dict[str, Any] | None:
        """The live monitor's ``state["procedure"]``: the running procedure's
        guide, or the last one's failure until ``dismiss_procedure``; None
        when there is nothing to show (procedure_guide.ProcedureGuide)."""
        return self._guide.as_state() if self._guide is not None else None

    def dismiss_procedure(self) -> bool:
        """Take down a failed or stopped procedure's guide, kept so the
        operator has seen it: the session has resumed. A running procedure's
        guide stays. True when there was one to take down, so the caller
        knows to publish."""
        if self._guide is None or self._guide.outcome == "running":
            return False
        self._guide = None
        return True

    def _stage(self, stage: str, detail: str) -> None:
        """A stage boundary: always published, and it restarts the throttle."""
        log.info("eye tracker: %s — %s", stage, detail)
        self._last_publish = self._clock.now()
        self._published_stage = stage
        if self.publisher is not None:
            self.publisher(PROCEDURE_STATUS, f"{stage}: {detail}")
        self._show_progress(f"{stage}: {detail}")

    def _on_idle(self) -> None:
        """A host tracker's key poll (``set_idle_hook``): the page's requests
        are taken and a frame streamed although no progress report came. At
        most every IDLE_SERVICE_S, since the poll runs far more often; a
        state is published only when a request was answered or the host
        moved to another phase, which is when the panel changes."""
        now = self._clock.now()
        if self._depth == 0 or now - self._last_idle < IDLE_SERVICE_S:
            return
        self._last_idle = now
        messages = self.service_live_monitor()
        phase = self.camera_phase
        if not messages and phase == self._idle_phase:
            return
        self._idle_phase = phase
        self._last_publish = now
        if self.publisher is not None:
            line = " · ".join(messages) if messages else f"camera setup: tracker in {phase}"
            self.publisher(PROCEDURE_STATUS, line)

    def _on_progress(self, stage: str, detail: str) -> None:
        """A procedure's progress line, published at most every PROGRESS_PUBLISH_S.

        The camera streams on every report, not only on the published ones: a
        calibration is exactly when the experimenter is watching the eye, and
        a report is the one moment the procedure hands control back.
        """
        messages = self.service_live_monitor()
        if self.control is not None:
            # The page's Reward button, pressed during the walk: delivered
            # here, between reports, and said at once like a setting.
            self.control.deliver_rewards()
            messages += self.control.reward_lines
            self.control.reward_lines.clear()
        now = self._clock.now()
        # The guide follows every report, published or not, so the publish
        # that does go out carries the newest step and eye line.
        before = self._guide
        if before is not None:
            self._guide = progressed(before, stage, detail, advance=self._guide_advance, t=now)
        # A setting the page sent is published at once, whatever the throttle
        # says: the experimenter who pressed + is waiting to see it land. So
        # is a new stage's first report (_published_stage), and a new target:
        # the guide's "target 3 of 5" is what the operator watches.
        new_stage = stage != self._published_stage
        new_step = (
            before is not None
            and self._guide is not None
            and self._guide.step is not None
            and self._guide.step != before.step
        )
        if (
            not messages
            and not new_stage
            and not new_step
            and now - self._last_publish < PROGRESS_PUBLISH_S
        ):
            return
        self._last_publish = now
        self._published_stage = stage
        if self.publisher is not None:
            self.publisher(PROCEDURE_STATUS, " · ".join([f"{stage}: {detail}", *messages]))
        self._show_progress(f"{stage}: {detail}")

    def _show_progress(self, line: str) -> None:
        """The Trial view's picture of the running procedure, at the target
        the guide is on (session/procedure_control.py)."""
        if self.control is not None:
            guide = self._guide
            step = guide.step if guide is not None else None
            n = guide.n if guide is not None else None
            self.control.progress(step, n, line)

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        if self.emit is not None:
            self.emit(name, payload)

    # ------------------------------------------------------------------
    # LiveMonitor panels
    # ------------------------------------------------------------------

    @property
    def has_camera(self) -> bool:
        """Whether this tracker can hand the session a camera image at all."""
        return hasattr(self._tracker, "camera_frame")

    def trial_camera(self) -> dict[str, Any]:
        """What the live monitor's Trial view may show of the camera during a
        trial: never a live image, and the tracker's own reason why.

        ``has_frames`` says whether a real frame from the last pause or
        calibration exists to show instead (the camera channel keeps the
        newest one). The reason is the tracker's ``camera_while_recording``,
        another optional capability looked up here; a tracker that does not
        say gets a sentence that is true of every tracker.
        """
        if self.camera_switched_off:
            return {"live": False, "has_frames": False, "off": True, "reason": CAMERA_OFF}
        reason = getattr(self._tracker, "camera_while_recording", None)
        if not isinstance(reason, str) or not reason:
            reason = (
                "This tracker's camera image is read only while paused or calibrating."
                if self.has_camera
                else "This eye tracker gives the session no camera image."
            )
        return {"live": False, "has_frames": self.has_camera, "reason": reason}

    def panels(self, *, camera: bool, image: bool = True) -> list[dict[str, Any]]:
        """The "Eye tracker" section: camera, calibration, validation, drift.

        ``camera`` says whether the image is live now — true while the session
        is paused or a procedure is running, when the device is not busy with
        a trial and the image is what the experimenter is looking for. Live,
        the eye line is read, and so is a frame unless frames stream to an
        open live monitor (stream_camera). ``image=False`` leaves the pixels out
        (the copy saved to disk at teardown keeps the numbers, not a
        photograph of the subject).
        """
        panels: list[dict[str, Any]] = []
        if self.has_camera:
            camera_data = self._camera(camera, image)
            panels.append({"title": "Camera", "section": SECTION, "data": camera_data})
        panels.append({"title": "Calibration", "section": SECTION, "data": self._calibration()})
        panels.append({"title": "Validation", "section": SECTION, "data": self._validation()})
        panels.append({"title": "Drift correction", "section": SECTION, "data": self._drift()})
        return panels

    @property
    def camera_switched_off(self) -> bool:
        """Whether the operator switched the live monitor's eye camera off.
        Only a live monitor has the switch: with none, nothing streams and
        nothing is switched."""
        return (
            self.camera_sink is not None
            and self.camera_enabled is not None
            and not self.camera_enabled()
        )

    def _camera(self, live: bool, image: bool) -> dict[str, Any]:
        data = self._camera_image(live, image)
        if image:
            # The camera setup stands beside the image whether or not there
            # is one yet: asking for the image is one of its actions. The
            # device is read only while paused or in a procedure (``live``);
            # during trials the page keeps what was read last, locked.
            self._read_device_now = live
            try:
                data["setup"] = self.setup.state(
                    self.camera_phase if live else TRIALS,
                    stale_fit=self.fit_stale,
                    reasons=self._slot_reasons(),
                )
            finally:
                self._read_device_now = True
            data["setup"]["results"] = self._last_results()
            if self._cfg.backend == "eyelink":
                data["setup"]["device"] = "eyelink"
        return data

    def _last_results(self) -> list[dict[str, Any]]:
        """The last result of each procedure, for the lines under the camera
        setup: what it said, and each eye where the result names them. A fit
        made before a tracking change is said to be out of date."""
        results: list[dict[str, Any]] = []
        for procedure, label, result in (
            ("calibration", "Calibrate", self.calibration),
            ("validation", "Validate", self.validation),
            ("drift", "Drift check", self.drift),
        ):
            entry: dict[str, Any] = {
                "procedure": procedure,
                "label": label,
                "line": result.summary() if result is not None else "not run",
            }
            if isinstance(result, CalibrationResult):
                entry["eyes"] = [
                    {
                        "eye": column["eye"],
                        "role": column["role"],
                        "line": f"mean {column['mean']}, worst {column['worst']}",
                    }
                    for column in calibration_eyes(result).get("eye_results", [])
                ]
                if self.fit_stale is not None:
                    entry["stale"] = True
            results.append(entry)
        return results

    def _camera_image(self, live: bool, image: bool) -> dict[str, Any]:
        if image and self.camera_switched_off:
            # Off at the source: no frame read, no eye line read, no pixels.
            # The copy saved at teardown (image=False) is unchanged.
            return {"form": "empty", "message": CAMERA_OFF}
        # With a live monitor open the frames stream on their own channel
        # (stream_camera), so a state publish neither reads one nor carries
        # its pixels: the panel says it streams, and the page draws the newest
        # frame it received. The copy saved to disk is never a stream.
        streaming = self.camera_sink is not None and image
        if live and not streaming:
            self._read_camera()
        if self._frame is None and not (streaming and live):
            message = "no camera image yet — read while paused or calibrating"
            if self._camera_fault is not None:
                message = f"camera image unavailable: {self._camera_fault}"
            return {"form": "empty", "message": message}
        frame = self._frame
        data: dict[str, Any] = {
            "form": "image",
            "width": 0,
            "height": 0,
            "pixels": "",
            "stats": [],
        }
        if frame is not None:
            height, width = frame.pixels.shape[:2]
            data["width"], data["height"] = int(width), int(height)
            data["stats"].append({"label": "read at", "value": f"{frame.t:.1f} s"})
            markers = eye_markers(frame) if image else None
            if (
                markers is not None
                and self._cfg.backend == "viewpixx"
                and self._cfg.camera_left_is is None
            ):
                # The circles' L and R are the sides of the camera image.
                data["eye_names_note"] = CAMERA_NAMES_NOTE
            if markers is not None and frame.reflections_read:
                data["marks_reflections"] = True
            if markers is not None:
                # The page explains the circles only on a panel that can have
                # them. A streamed frame brings its own markers with it
                # (runner._send_camera_frame); a frame sent in the state
                # carries them here, beside its pixels.
                data["marks_eyes"] = True
                if not streaming:
                    data["eyes"] = markers
            grey = grey_record(frame) if image else None
            if grey is not None:
                # Like the markers: the page explains the numbers on a panel
                # that can have them, and a streamed frame brings its own.
                data["shows_grey"] = True
                data["threshold_note"] = THRESHOLD_NOTE
                if not streaming:
                    data["grey"] = grey
            if image and not streaming:
                data["pixels"] = encode_image(frame.pixels)
        if streaming:
            data["stream"] = True
        status = getattr(self._tracker, "eye_status", None)
        if status is not None and live:
            # A short value in the strip and the sentence as the alert, which
            # the page shows under the image and the control (see eye_stat).
            try:
                line = status()
            except TrackerError as e:
                data["stats"].append({"label": "eyes", "value": "not read", "status": "critical"})
                data["alert"] = f"The eyes could not be read: {e}"
            else:
                data["stats"].append(eye_stat(line))
                alert = eye_alert(line)
                if alert is not None:
                    data["alert"] = alert
        controls = []
        for setting in self.available_settings():
            # Read once, between trials, and kept: only this session changes it.
            if live and setting.name not in self.setting_values:
                self._read_setting(setting)
            value = self.setting_values.get(setting.name)
            if value is not None:
                data["stats"].append({"label": setting.lower, "value": setting.show(value)})
            low, high = self.setting_bounds(setting)
            control: dict[str, Any] = {
                "setting": setting.name,
                "label": setting.label,
                "unit": setting.unit,
                "value": value,
                "min": low,
                "max": high,
                "step": setting.step,
            }
            if setting.name == IRIS_SIZE_SETTING:
                control["coarse_step"] = IRIS_SIZE_COARSE_STEP_PX
            if setting.zero_means is not None:
                control["zero_label"] = setting.zero_means
            controls.append(control)
        if controls:
            data["controls"] = controls
        self._camera_setup(data, live)

        # When the image is live, in the tracker's words if it has its own
        # (the EyeLink's comes only from its camera setup screen).
        own = getattr(self._tracker, "camera_live_when", None)
        if live:
            note = f"live {own}" if own else "live while paused or calibrating"
        else:
            note = f"last frame; live again {own}" if own else "last frame; live again when paused"
        if self._camera_fault is not None:
            # "Last frame" only when there is one: a stream whose very first
            # read failed has nothing on screen to call the last.
            note = (
                f"last frame; the newest read failed: {self._camera_fault}"
                if frame is not None
                else f"camera image unavailable: {self._camera_fault}"
            )
        if not image:
            note = "image left out of the saved copy"
        data["note"] = note
        return data

    def _camera_setup(self, data: dict[str, Any], live: bool) -> None:
        """What a TRACKPixx3's panel says about the camera set-up beside its
        controls: the suggested iris size, the search limits and an unstated
        species. Read between trials and kept, like the settings."""
        if self._cfg.backend != "viewpixx":
            return
        if self._cfg.species is None:
            data["species_note"] = unset_species_notice(self._subject_kind)
        # Advice only: the illuminator stays where the operator put it.
        advice = illuminator_note(self.setting_values.get(LED_INTENSITY_SETTING), self._cfg.species)
        if advice is not None:
            data["illuminator_note"] = advice
        suggest = getattr(self._tracker, "iris_suggestion", None)
        limits = getattr(self._tracker, "search_limits", None)
        if live:
            try:
                if suggest is not None:
                    self._iris_suggestion = suggest()
                if limits is not None:
                    self._search_limits = limits()
            except TrackerError as e:
                log.warning("the camera set-up could not be read: %s", e)
        if self._iris_suggestion is not None:
            suggestion = self._iris_suggestion
            # The note is about the value held now, which this page may have
            # changed since the read.
            held = self.setting_values.get(IRIS_SIZE_SETTING, suggestion.get("held_px"))
            data["iris_suggestion"] = {
                "px": suggestion["px"],
                "text": suggestion["text"],
                "guidance": suggestion["guidance"],
                "note": iris_held_note(suggestion["px"], held),
            }
        in_use = search_limits_in_use(self._search_limits)
        if in_use:
            words = ", ".join(
                f"{eye_words(eye, self._cfg.camera_left_is)} eye {rect}"
                for eye, rect in sorted(in_use.items())
            )
            data["search_limits_note"] = f"search limits set: {words}"

    def available_settings(self) -> list[TrackerSetting]:
        """The settings this tracker can both read and set, in panel order."""
        return [
            setting
            for setting in TRACKER_SETTINGS
            if hasattr(self._tracker, setting.getter) and hasattr(self._tracker, setting.setter)
        ]

    @property
    def has_iris_size(self) -> bool:
        """Whether the tracker lets the session read and set its expected iris size."""
        return SETTINGS_BY_NAME[IRIS_SIZE_SETTING] in self.available_settings()

    @property
    def iris_size_px(self) -> int | None:
        """The expected iris size as last read or set; None until read."""
        return self.setting_values.get(IRIS_SIZE_SETTING)

    def service_live_monitor(self) -> list[str]:
        """What the live monitor needs from the tracker between its other work:
        the settings the page sent, applied in order, and a camera frame when
        one is due. Returns one line per setting, for the caller to publish."""
        requests = self.settings_source() if self.settings_source is not None else []
        messages = [self._apply_setting(name, value) for name, value in requests]
        named: list[CameraRequest] = []
        if self.requests_source is not None:
            try:
                named = list(self.requests_source())
            except Exception:  # noqa: BLE001 - this can run inside a tracker's own loop
                # A calibration is not ended by the page's queue: nothing is
                # taken at this read, and the next one asks again.
                log.exception("the camera setup's requests could not be read")
        for request in named:
            line = self.setup.handle(request, self.camera_phase)
            if line is not None:
                messages.append(line)
        self.stream_camera()
        return messages

    # ------------------------------------------------------------------
    # Camera setup (session/camera_setup.py)
    # ------------------------------------------------------------------

    @property
    def camera_phase(self) -> str:
        """Where the camera setup stands: "setup" between procedures, else
        the running procedure — or what the tracker says its own host is
        doing (``camera_phase``), which is narrower than "a procedure runs"."""
        if self._depth == 0 or self._guide is None:
            return SETUP
        own = getattr(self._tracker, "camera_phase", None)
        if own is not None:
            return str(own())
        return PHASE_OF_PROCEDURE.get(self._guide.kind, SETUP)

    def camera_capabilities(self, phase: str) -> list[Capability]:
        """Everything the Camera setup panel shows for this tracker now: the
        numeric settings it always had, then what the tracker declares."""
        capabilities = [self._setting_capability(setting) for setting in self.available_settings()]
        declare = getattr(self._tracker, "camera_capabilities", None)
        if declare is not None and self._read_device_now:
            context = CameraContext(phase=phase, bench=self._cfg.camera_bench_actions)
            try:
                self._declared = list(declare(context))
            except TrackerError as e:
                # Not read is not offered: every place then says so itself.
                log.warning("the tracker's camera capabilities could not be read: %s", e)
                self._declared = []
        return capabilities + self._declared

    def _setting_capability(self, setting: TrackerSetting) -> Capability:
        if setting.name not in self.setting_values and self._read_device_now:
            self._read_setting(setting)
        value = self.setting_values.get(setting.name)
        extra: dict[str, Any] = {}
        if setting.zero_means is not None:
            extra["zero_label"] = setting.zero_means
        if setting.name == IRIS_SIZE_SETTING:
            extra["coarse_step"] = IRIS_SIZE_COARSE_STEP_PX
        return Capability(
            name=setting.name,
            slot=setting.slot,
            label=setting.label,
            kind="number",
            unit=setting.unit,
            bounds=self.setting_bounds(setting),
            step=setting.step,
            phases=ALL_PHASES,
            value=value,
            evidence="read back" if value is not None else "unknown",
            setting=setting.name,
            extra=extra,
        )

    def _slot_reasons(self) -> dict[str, str]:
        """Why a place this tracker leaves empty is empty, in its own words
        (``camera_unavailable``), for the panel's greyed entries."""
        own = getattr(self._tracker, "camera_unavailable", None)
        return dict(own) if own is not None else {}

    def _execute_camera_request(
        self, capability: Capability, request: CameraRequest
    ) -> CameraOutcome:
        if capability.setting is not None:
            outcome, _previous = self._write_setting(
                SETTINGS_BY_NAME[capability.setting], request.value
            )
            return outcome
        geometry, frame = request.geometry, self._frame
        if geometry is not None and frame is not None:
            height, width = frame.pixels.shape[:2]
            if (geometry["width"], geometry["height"]) != (int(width), int(height)):
                # Mapped onto a frame of another size: it would land elsewhere.
                return rejected("late: the camera image changed size after this was clicked")
        act = getattr(self._tracker, "camera_action", None)
        if act is None:
            return rejected("this tracker takes no camera actions")
        outcome = act(request)
        if not isinstance(outcome, CameraOutcome):
            raise TrackerError(f"camera action {request.action!r} reported no outcome")
        return outcome

    def _apply_setting(self, name: str, value: object) -> str:
        if name == CALIBRATION_ROUTINE_SETTING:
            return self.set_calibration_routine("auto" if value else "manual")
        setting = SETTINGS_BY_NAME.get(name)
        if setting is not None:
            return self.change_setting(setting, value)
        log.error(
            "the live monitor sent tracker setting %r, which this session does not have", name
        )
        return f"No tracker setting called {name!r}; nothing changed."

    def set_iris_size(self, px: object) -> str:
        """Change the tracker's expected iris size; returns the line to show."""
        return self.change_setting(SETTINGS_BY_NAME[IRIS_SIZE_SETTING], px)

    def change_setting(self, setting: TrackerSetting, value: object) -> str:
        """Change one tracker setting; returns the line to show.

        Every change is logged and recorded as a TRACKER_SETTING event with
        the value before it, because from this moment on the device measures
        differently — and for the same reason the fit made before it is
        stale (``_tracking_changed``). A change the tracker refuses is logged
        as an error and said on the page, and nothing is recorded, since
        nothing changed.
        """
        if setting not in self.available_settings():
            noun = setting.lower
            log.error("a %s change was asked for, but this eye tracker has no such setting", noun)
            return f"This eye tracker has no {noun} setting; nothing changed."
        phase = self.camera_phase
        outcome, previous = self._write_setting(setting, value)
        if outcome.status == "rejected":
            return f"{setting.label} not changed: {outcome.detail}"
        held = outcome.observed
        generation = self.setup.generation
        changed = held != previous
        if changed:
            self._tracking_changed(setting.label)
        record = {
            "setting": setting.name,
            "value": held,
            "previous": previous,
            "requested": value,
            "observed": held,
            "status": outcome.status,
            "source": "live monitor",
            "t": self._clock.now(),
            "generation": generation,
            "phase": phase,
            "fit_invalidated": changed,
        }
        self.setup.changes.append(record)
        self._emit("TRACKER_SETTING", record)
        return f"{setting.label} set to {setting.show(held)} (was {setting.show(previous)})."

    def _write_setting(
        self, setting: TrackerSetting, value: object
    ) -> tuple[CameraOutcome, int | None]:
        """Send one numeric setting to the tracker: what became of it, and
        the value held before. Records nothing."""
        noun = setting.lower
        if setting.name == LED_INTENSITY_SETTING and isinstance(value, int):
            # Held here too, before the tracker is asked: a backend that
            # does not know the subject must not be the only gate.
            refusal = ir_refusal(self._cfg.species, self._subject_kind, value)
            if refusal is not None:
                log.error("%s not changed: %s", noun, refusal)
                return rejected(refusal), None
        if setting.name in self.setting_values:
            previous = self.setting_values[setting.name]
        else:
            previous = self._read_setting(setting)
        try:
            held = int(getattr(self._tracker, setting.setter)(value))
        except (ValueError, TrackerError) as e:
            log.error("%s not changed: %s", noun, e)
            return rejected(str(e)), previous
        self.setting_values[setting.name] = held
        log.info(
            "eye tracker's %s changed from %s to %s%s",
            setting.noun,
            previous if previous is not None else "an unread value",
            setting.show(held) if setting.zero_means and held == 0 else held,
            setting.log_unit,
        )
        # The setter read the device back, except for "automatic": the device
        # takes the request and cannot say which mode it is in.
        automatic = setting.zero_means is not None and held == 0
        status: Any = "unverified" if automatic else "confirmed"
        detail = "automatic was requested; the device cannot confirm it" if automatic else ""
        return CameraOutcome(status, detail, held), previous

    def _read_setting(self, setting: TrackerSetting) -> int | None:
        """Ask the tracker for a setting and keep it; None, with a warning,
        when it cannot say (or, for the pupil threshold, has set none)."""
        try:
            raw = getattr(self._tracker, setting.getter)()
        except TrackerError as e:
            log.warning("%s not read: %s", setting.lower, e)
            return self.setting_values.get(setting.name)
        value = None if raw is None else int(raw)
        if value is not None or setting.name == PUPIL_THRESHOLD_SETTING:
            self.setting_values[setting.name] = value
        return value

    def stream_camera(self) -> None:
        """Send the live monitor a fresh camera frame, if one is due.

        Called on every pass of the pause loop and every progress report of a
        procedure, and a no-op between frames (CAMERA_STREAM_S), so its
        callers need not keep time. Nothing is read without a sink: a session
        with no live monitor open reads no frames. A read that fails sends
        nothing. Its reason goes to the log once and onto the panel at the
        next state publish (_read_camera), and the page keeps its last frame
        with the reason under it.
        """
        if self.camera_sink is None or not self.has_camera or self.camera_switched_off:
            return
        now = self._clock.now()
        # EyeLink already delivered this frame. Do not spend the next frame's
        # budget polling the same image, or skip every second 15 Hz frame.
        pushed = self._cfg.backend == "eyelink"
        if not pushed and now - self._last_stream < CAMERA_STREAM_S:
            return
        if not pushed:
            self._last_stream = now
        self._read_camera()
        # Only a frame not sent before. A tracker that reads its device on
        # every call (the TRACKPixx3) hands back a new frame each time; one
        # that keeps the newest image it was sent (the EyeLink, whose image
        # arrives only on its setup screen) hands back the same one until a
        # newer arrives, and resending it would make the page count a still
        # picture as a live stream.
        frame = self._frame
        if self._camera_fault is None and frame is not None and frame is not self._sent_frame:
            if pushed and now - self._last_stream < 1.0 / 60.0:
                return
            self._last_stream = now
            self._sent_frame = frame
            self.camera_sink(frame)

    def _read_camera(self) -> None:
        """One frame from the tracker, or the reason there is none.

        A failure is reported on the panel and warned about once per reason:
        the same fault on every publish of a long pause is noise, a new fault
        is news. A tracker with no image *yet* (NoCameraImageYet: the
        EyeLink, before its setup screen has shown one) is not a fault: the
        panel says why, and the log notes it once at info.
        """
        try:
            self._frame = self._tracker.camera_frame()  # type: ignore[attr-defined]
        except TrackerError as e:
            reason = str(e)
            if reason != self._camera_fault:
                level = logging.INFO if isinstance(e, NoCameraImageYet) else logging.WARNING
                log.log(level, "camera image not read: %s", reason)
            self._camera_fault = reason
            return
        self._camera_fault = None

    def _calibration(self) -> dict[str, Any]:
        result = self.calibration
        if result is None:
            return {
                "form": "empty",
                "message": f"no calibration this session — {self._calibrate_hint}",
            }
        if result.targets:
            return self._calibration_plot(result)
        data: dict[str, Any] = {
            "form": "stat",
            "value": result.verdict,
            "unit": "",
            "label": f"{result.layout} · {result.n_targets} targets · {result.advance}",
            # ``result.eye`` ends with what was calibrated ("(both eyes
            # calibrated)"); a failed one shows the eye alone.
            "secondary": (
                f"eye: {result.eye if result.ok else result.eye.split(' (', 1)[0]}"
                f" · at {result.t:.0f} s"
            ),
            "note": result.note,
        }
        if result.ok is False:
            data["status"] = "critical"
        data.update(calibration_eyes(result))
        return data

    def _calibration_plot(self, result: CalibrationResult) -> dict[str, Any]:
        """The calibration as a plot, like the validation's: each target, and
        where the fitted model puts each eye's fixation on it, with each eye's
        mean and worst error. A calibration is a fit to these fixations, so
        its errors flatter it; the note says so, and the validation is the
        measure on fresh ones."""
        deg = self._screen.px2deg
        series = []
        stats: list[dict[str, Any]] = [
            {
                "label": "verdict",
                "value": result.verdict,
                **({"status": "critical"} if result.ok is False else {}),
            }
        ]
        # Camera naming: the sides of the camera image, said in every label.
        whose = "camera's " if result.eye_naming == CAMERA_NAMING else ""
        for slot, side in ((1, "left"), (2, "right")):
            eye = f"{whose}{side}"
            positions = [getattr(target, f"{side}_px") for target in result.targets]
            points = [[deg(p[0]), deg(p[1])] for p in positions if p is not None]
            if points:
                series.append({"name": f"{eye} eye", "slot": slot, "points": points})
            errors = [
                error
                for target in result.targets
                if (error := getattr(target, f"{side}_error_deg")) is not None
            ]
            if errors:
                stats.append({"label": f"{eye} mean", "value": f"{sum(errors) / len(errors):.2f}°"})
                stats.append({"label": f"{eye} worst", "value": f"{max(errors):.2f}°"})
        for record in result.required_eyes:
            stats.append(
                {
                    "label": f"{whose}{record.eye} measured",
                    "value": f"{record.n_measured} of {result.n_targets}",
                    **({"status": "critical"} if record.unmeasured_targets else {}),
                }
            )
        note = (
            f"{result.layout} · {result.advance} · at {result.t:.0f} s · fitted gaze at each "
            "target, which flatters the fit; the validation measures it on fresh fixations"
        )
        if result.note:
            note += f" · {result.note}"
        target_map = calibration_target_map(result, deg)
        return {
            **calibration_eyes(result),
            **({"target_map": target_map} if target_map is not None else {}),
            "form": "scatter",
            "series": series,
            "targets": [[deg(t.target_px[0]), deg(t.target_px[1])] for t in result.targets],
            "x_label": "Horizontal gaze position (°)",
            "y_label": "Vertical gaze position (°)",
            "equal_aspect": True,
            "stats": stats,
            "color_label": "",
            "note": note,
        }

    def _validation(self) -> dict[str, Any]:
        result = self.validation
        if result is None:
            return {"form": "empty", "message": f"no validation yet — {VALIDATE_HINT}"}
        deg = self._screen.px2deg
        targets = [[deg(t.target_px[0]), deg(t.target_px[1])] for t in result.targets]
        points = [
            [deg(t.gaze_px[0]), deg(t.gaze_px[1])] for t in result.targets if t.gaze_px is not None
        ]
        mean, worst = result.mean_error_deg, result.max_error_deg
        stats: list[dict[str, Any]] = [
            {
                "label": "mean error",
                "value": f"{mean:.2f}°" if mean is not None else "—",
                **(
                    {"status": "critical"}
                    if mean is not None and mean > result.threshold_deg
                    else {}
                ),
            },
            {
                "label": "worst",
                "value": f"{worst:.2f}°" if worst is not None else "—",
                **(
                    {"status": "critical"}
                    if worst is not None and worst > result.worst_limit_deg
                    else {}
                ),
            },
            {"label": "missed", "value": str(result.n_missed)},
        ]
        if result.aborted:
            stats.append({"label": "verdict", "value": "aborted"})
        elif result.accepted:
            stats.append({"label": "verdict", "value": "passed"})
        else:
            stats.append({"label": "verdict", "value": "FAILED", "status": "critical"})
        # Per-target errors in reading order, so a bad corner can be named.
        per_target = ", ".join(
            f"{i + 1}: {t.error_deg:.2f}°" if t.error_deg is not None else f"{i + 1}: missed"
            for i, t in enumerate(result.targets)
        )
        limit = (
            f"limit {result.threshold_deg:g}°"
            if result.worst_limit_deg == result.threshold_deg
            else f"limit: mean {result.threshold_deg:g}°, worst {result.worst_limit_deg:g}°"
        )
        target_map = validation_target_map(result, deg, eye=self._cfg.eye)
        return {
            **({"target_map": target_map} if target_map is not None else {}),
            "form": "scatter",
            "series": [{"name": "gaze", "slot": 1, "points": points}],
            "targets": targets,
            "x_label": "Horizontal gaze position (°)",
            "y_label": "Vertical gaze position (°)",
            "equal_aspect": True,
            "stats": stats,
            "color_label": "",
            "note": f"{limit} · {result.advance} · {per_target}",
        }

    def _drift(self) -> dict[str, Any]:
        result = self.drift
        dx, dy = self.correction.offset
        total = f"total correction {dx:+.0f}, {dy:+.0f} px"
        if result is None:
            return {"form": "empty", "message": f"no drift correction yet — {DRIFT_HINT}"}
        if result.offset_deg is None:
            data: dict[str, Any] = {
                "form": "stat",
                "value": "—",
                "unit": "",
                "label": "not applied",
                "secondary": total,
                "note": result.note or "no gaze measured",
                "status": "critical",
            }
            return data
        data = {
            "form": "stat",
            "value": f"{result.offset_deg:.2f}",
            "unit": "°",
            "label": "applied" if result.applied else "REFUSED",
            "secondary": f"{total} · limit {result.max_deg:g}° · at {result.t:.0f} s",
            "note": result.note,
        }
        if not result.applied:
            data["status"] = "critical"
        return data
