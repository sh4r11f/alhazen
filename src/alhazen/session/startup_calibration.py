"""The calibration request before trial 1, and the record of past calibrations.

Why this exists: a session on a real eye tracker used to start its trials on
whatever calibration the device already held. The runner only stopped when a
tracker could say it held *none* (``calibration_state``), and

- the EyeLink cannot say — its Host PC owns the calibration — so it was never
  asked about at all;
- the TRACKPixx3 keeps its calibration across runs in the device, so a model
  fitted yesterday, for another subject, read as "calibrated".

So by default a real tracker now gets a request before trial 1: **Calibrate
now** is the default (ENTER or C); reusing the previous calibration is a
second, explicit key (R), offered only when this rig's own record says the
previous calibration fits (same tracker, layout, area and screen geometry, the
same subject, the most recent one recorded, and — where the device can say —
still held); ESC cancels the session, once a second ESC confirms it. Whatever
is chosen goes on the record as a ``CALIBRATION_CHOICE`` event.

The live monitor answers it too: while the request is up the session
publishes ``waiting``, and the page's Calibrate, Reuse calibration (offered
when R is), Accept calibration (when A is) and Quit do what those keys do
(session/operator_commands.py ``offer``). The page's Quit was confirmed on the
page, so it cancels without the second ESC. An aborted or failed calibration brings the
request back; trials never start on the old model behind the operator's back.

A calibration the tracker reports as good is not yet a calibration that
measures well: the validation that follows it (``validate_after_calibration``)
is checked here before trials start. One that failed, was aborted, was
stopped by a tracker fault or did not run brings the request back too, with
what it measured, and offers two ways on: calibrate again, or A, which
accepts the calibration as it is. That acceptance is the operator's explicit
choice and is recorded as one: the ``CALIBRATION_CHOICE`` event carries the
reason (the validation's own verdict) and the failed numbers under
``on_failed_validation``, the record the pause menu writes when a session
resumes on a failed validation (session/pause_control.py).

What alhazen knows about a previous calibration is only what it recorded
itself: every calibration a session runs that the tracker reports as taken is
appended to ``<data_root>/calibrations/<rig>.jsonl`` (:class:`CalibrationLedger`)
— when, which tracker and layout, the screen geometry, the subject, and the
per-target errors where the tracker computes them. A device holding a model
alhazen did not record (another program's) is said to be of unknown origin,
never dressed up with a quality it does not have.

Stand-ins (the mouse, a scripted replay, simulate mode's autopilot) are never
asked: there is nothing real to calibrate.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alhazen.config.models import EyeTrackerConfig, MonitorConfig
from alhazen.devices.eyetracker.eye_naming import camera_eye_of
from alhazen.devices.eyetracker.protocol import CalibrationResult
from alhazen.session.eyetracker import failed_validation_record
from alhazen.session.operator_commands import Offer, OperatorCommands
from alhazen.session.pause import key_label

log = logging.getLogger(__name__)

# The backends that have a real eye to calibrate.
REAL_TRACKERS = frozenset({"eyelink", "viewpixx"})
# Keys, as PsychoPy names them.
CALIBRATE_KEYS = frozenset({"return", "enter", "num_enter", "c"})
REUSE_KEY = "r"
ACCEPT_UNKNOWN_KEY = "a"
VALIDATE_KEY = "v"
CANCEL_KEYS = frozenset({"escape", "q"})
# Keys arriving this soon after the request appears are dropped: the key that
# launched the session, or a held one, must never answer it.
ARMING_S = 0.3
TITLE = "CALIBRATE BEFORE TRIALS"
# CALIBRATION_CHOICE's ``choice`` for the two calibrations A accepts.
ACCEPTED_UNKNOWN = "accepted with unknown outcome"
ACCEPTED_UNVALIDATED = "accepted without a passed validation"
# ... and for a reuse whose fresh validation did not pass, accepted with A.
REUSED = "reused previous"
REUSED_UNVALIDATED = "reused previous without a passed validation"
# The live monitor's commands at the request, as the keys that mean the same.
# Quit is its own: confirmed on the page, it cancels without the second ESC.
PAGE_CANCEL = "live-monitor:quit"
PAGE_KEYS = {
    "calibrate": "c",
    "reuse_calibration": REUSE_KEY,
    "accept_calibration": ACCEPT_UNKNOWN_KEY,
    "validate": VALIDATE_KEY,
    "quit": PAGE_CANCEL,
}
TITLE_COLOR = (1.0, 0.81, 0.2)

# What a calibration must match to be offered for reuse.
COMPATIBILITY_FIELDS = (
    "backend",
    "host_ip",
    "layout",
    "area",
    "width_px",
    "height_px",
    "width_cm",
    "distance_cm",
)
# What was measured, and with what: a calibration of another eye, eye mode,
# species, tracking mode or tracker is not this session's. ``eye_setting``
# and ``monocular`` are in every record since they were kept (3.19); a record
# without them is from before, and is not offered. The others may be None on
# both sides (the rig does not state it, the tracker does not report it):
# that is said beside the request, not passed off as a match.
# ``camera_eye`` is the camera channel read, the device's own name for it
# (devices/eyetracker/eye_naming.py): on a TRACKPixx3 the same ``eye`` names
# the other channel once the rig file says ``camera_left_is: subject_right``,
# and a calibration kept before that is of the other channel. A record
# without it was written when ``eye_setting`` was the camera eye, and is
# compared as such.
STATED_FIELDS = ("eye_setting", "monocular")
CAMERA_EYE_FIELD = "camera_eye"
MEASUREMENT_FIELDS = (
    *STATED_FIELDS,
    CAMERA_EYE_FIELD,
    "species",
    "tracking_mode",
    "device_id",
    "device",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def asks_for_calibration(
    *, tracker_from_rig: bool, cfg: EyeTrackerConfig | None, attended: bool
) -> bool:
    """Whether a session gets the calibration request before trial 1: only
    the rig's own real tracker (an EyeLink or a TRACKPixx3, built from the
    rig file, not one handed in), and only with somebody at the keyboard to
    answer. A stand-in, simulate's autopilot or an unattended run keeps the
    older check (the runner's ``_require_tracker_calibration``)."""
    return tracker_from_rig and cfg is not None and cfg.backend in REAL_TRACKERS and attended


class CalibrationLedger:
    """An append-only JSON-lines file of the calibrations this rig took.

    One line per calibration the tracker reported as taken; an unreadable
    line (a write cut off by a power cut) is skipped with a warning, never a
    reason to refuse a session.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def append(self, entry: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True, default=str) + "\n")

    def last(self) -> dict[str, Any] | None:
        """The most recent record, or None when there is none — or when the
        newest line cannot be read: the record before it is then not the
        latest calibration, and must not be offered as if it were."""
        if not self.path.is_file():
            return None
        lines = [
            line for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        if not lines:
            return None
        try:
            value = json.loads(lines[-1])
        except ValueError as error:
            raise LedgerUnreadable(
                f"the newest line of {self.path} cannot be read ({error})"
            ) from error
        if not isinstance(value, dict):
            raise LedgerUnreadable(f"the newest line of {self.path} is not a record")
        return value


class LedgerUnreadable(ValueError):
    """The calibration ledger's newest line is not a record."""


def measurement_of(cfg: EyeTrackerConfig, tracker: Any = None) -> dict[str, Any]:
    """Which eye, eye mode, species, tracking mode and tracker a calibration
    is of: the rig file's own statements, and what the tracker reports of
    itself where it can (``calibration_context()``, an optional capability),
    which wins over the rig file's word for the same thing."""
    out: dict[str, Any] = {
        "eye_setting": cfg.eye,
        "monocular": cfg.monocular,
        CAMERA_EYE_FIELD: camera_eye_of(cfg.eye, getattr(cfg, "camera_left_is", None)),
        "species": cfg.species,
        "tracking_mode": cfg.tracking_mode,
        "device_id": cfg.device_id,
        "device": None,
    }
    context = getattr(tracker, "calibration_context", None)
    if context is not None:
        try:
            reported = context()
        except Exception:  # noqa: BLE001 - not known is an answer; the request still shows
            log.exception("the tracker could not describe itself")
            reported = {}
        out.update({k: v for k, v in reported.items() if k in out and v is not None})
    return out


def age_h(record: dict[str, Any]) -> float | None:
    """Hours since a ledger record was written, or None when its time
    cannot be read."""
    try:
        then = datetime.fromisoformat(str(record.get("time")))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600.0


def setup_of(cfg: EyeTrackerConfig, monitor: MonitorConfig) -> dict[str, Any]:
    """The facts a calibration is only valid for."""
    return {
        "backend": cfg.backend,
        "host_ip": cfg.host_ip if cfg.backend == "eyelink" else None,
        "layout": cfg.calibration_type,
        "area": cfg.calibration_area,
        "width_px": monitor.width_px,
        "height_px": monitor.height_px,
        "width_cm": monitor.width_cm,
        "distance_cm": monitor.distance_cm,
    }


def ledger_entry(
    result: CalibrationResult,
    cfg: EyeTrackerConfig,
    monitor: MonitorConfig,
    *,
    subject: str | None,
    session: int | None,
    run_dir: str | None,
    tracker: Any = None,
) -> dict[str, Any]:
    """One calibration, as the ledger keeps it: setup, outcome, who, when."""
    errors = [
        e for t in result.targets for e in (t.left_error_deg, t.right_error_deg) if e is not None
    ]
    return {
        "time": _now(),
        **setup_of(cfg, monitor),
        **measurement_of(cfg, tracker),
        "subject": subject,
        "session": session,
        "run_dir": run_dir,
        "ok": result.ok,
        "eye": result.eye,
        # Whose left and right ``eye`` names, "subject" or "camera"; null
        # for a tracker with no such distinction.
        "eye_naming": result.eye_naming,
        "advance": result.advance,
        "note": result.note,
        "n_targets": result.n_targets,
        "target_style": result.target_style,
        "mean_error_deg": sum(errors) / len(errors) if errors else None,
        "max_error_deg": max(errors) if errors else None,
        # The limits a validation of this calibration is held to, and the
        # rule that set the worst-target one.
        "accuracy_limits": cfg.accuracy_limits(),
        # A tracker whose host runs the procedures (EyeLink): what it said
        # of its calibration and of its validation, apart.
        "host_calibration": (
            result.host_calibration.as_dict() if result.host_calibration is not None else None
        ),
        "host_validation": (
            result.host_validation.as_dict() if result.host_validation is not None else None
        ),
        # A TRACKPixx3's: what the walk measured for each eye it required
        # and the device state it started from (absent for other trackers).
        **result.measurement_record(),
    }


@dataclass(frozen=True)
class PreviousCalibration:
    """What is known about the calibration a session would start on, and
    whether it may be offered for reuse."""

    held: bool | None  # the device says it holds one; None: it cannot say
    record: dict[str, Any] | None  # alhazen's latest record for this rig
    reusable: bool
    reason: str  # why reuse is (not) offered, in the operator's words
    # What could not be compared between the record and this session,
    # because neither states it (MEASUREMENT_FIELDS).
    unverified: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        held = {
            True: "the tracker reports it holds a calibration",
            False: "the tracker reports it holds NO calibration",
            None: (
                "the tracker cannot say whether it holds a calibration "
                "(an EyeLink does not report it)"
            ),
        }[self.held]
        out = [f"Device: {held}."]
        if self.record is None:
            out.append("Last calibration recorded on this rig: none.")
        else:
            r = self.record
            quality = (
                f"mean error {r['mean_error_deg']:.2f}°, worst {r['max_error_deg']:.2f}°"
                if r.get("mean_error_deg") is not None
                else "quality: not reported by this tracker"
            )
            hours = age_h(r)
            age = f" ({hours:.0f} h ago)" if hours is not None else ""
            out.append(
                f"Last calibration recorded on this rig: {r.get('time', 'time unknown')}{age}, "
                f"subject {r.get('subject') or 'unknown'}, {r.get('layout')} "
                f"{r.get('eye') or ''}, {quality}."
            )
            if r.get("run_dir"):
                out.append(f"Recorded in run: {r['run_dir']}.")
            for label, key in (
                ("The tracker's own result", "host_calibration"),
                ("The tracker's own validation", "host_validation"),
            ):
                said = r.get(key)
                if isinstance(said, dict):
                    out.append(f"{label} then: {said.get('message') or said.get('code')}.")
        out.append(self.reason)
        if self.reusable and self.unverified:
            out.append(
                f"Neither the record nor this session states {', '.join(self.unverified)}: "
                "these cannot be compared."
            )
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "held": self.held,
            "record": self.record,
            "reusable": self.reusable,
            "reason": self.reason,
            "unverified": list(self.unverified),
        }


def previous_calibration(
    tracker: Any,
    cfg: EyeTrackerConfig,
    monitor: MonitorConfig,
    ledger: CalibrationLedger,
    subject: str | None,
) -> PreviousCalibration:
    """Read what the device says and what the ledger recorded, and decide
    whether reuse may be offered. Reuse needs every one of: a recorded
    calibration that took, for this subject, on this exact setup, of the
    same eye, eye mode, species, tracking mode and tracker, no older than
    the rig allows, as the most recent one recorded on this rig; and, for a
    device that can say, that it still holds one."""
    state = getattr(tracker, "calibration_state", None)
    held = bool(state()) if state is not None else None
    try:
        record = ledger.last()
    except LedgerUnreadable as error:
        return PreviousCalibration(
            held,
            None,
            False,
            f"Reuse is not offered: {error}, so the latest calibration is unknown.",
        )
    if held is False:
        return PreviousCalibration(
            held, record, False, "Reuse is not offered: the device holds none."
        )
    if record is None:
        return PreviousCalibration(
            held,
            None,
            False,
            "Reuse is not offered: alhazen has no record of the calibration the device holds, "
            "so neither whose it is nor how good it was is known.",
        )
    setup = setup_of(cfg, monitor)
    different = [k for k in COMPATIBILITY_FIELDS if record.get(k) != setup[k]]
    if different:
        return PreviousCalibration(
            held,
            record,
            False,
            f"Reuse is not offered: the last recorded calibration was for another setup "
            f"({', '.join(different)} differ).",
        )
    unstated = [k for k in STATED_FIELDS if k not in record]
    if unstated:
        return PreviousCalibration(
            held,
            record,
            False,
            f"Reuse is not offered: the last recorded calibration does not say which eye "
            f"and eye mode it was of ({', '.join(unstated)}; recorded before these were kept).",
        )
    measurement = measurement_of(cfg, tracker)
    # A record from before the camera eye was kept: its eye_setting was it.
    record = {CAMERA_EYE_FIELD: record.get("eye_setting"), **record}
    different = [k for k in MEASUREMENT_FIELDS if record.get(k) != measurement[k]]
    if different:
        return PreviousCalibration(
            held,
            record,
            False,
            f"Reuse is not offered: the last recorded calibration was of another eye, "
            f"species, tracking mode or tracker ({', '.join(different)} differ).",
        )
    if record.get("ok") is not True:
        return PreviousCalibration(
            held,
            record,
            False,
            "Reuse is not offered: the last recorded calibration did not report success.",
        )
    limit_h = cfg.calibration_reuse_max_age_h
    if limit_h is not None:
        hours = age_h(record)
        if hours is None:
            return PreviousCalibration(
                held,
                record,
                False,
                f"Reuse is not offered: this rig reuses nothing older than {limit_h:g} h, "
                "and the last recorded calibration's age is unknown.",
            )
        if hours > limit_h:
            return PreviousCalibration(
                held,
                record,
                False,
                f"Reuse is not offered: the last recorded calibration is {hours:.0f} h old, "
                f"older than the {limit_h:g} h this rig reuses.",
            )
    if not subject or record.get("subject") != subject:
        return PreviousCalibration(
            held,
            record,
            False,
            "Reuse is not offered: the last recorded calibration was for another subject.",
        )
    caveat = "" if held else " The tracker is assumed to still hold it; alhazen cannot check."
    then = (
        " A validation runs first."
        if cfg.validate_reused_calibration
        else " No validation runs (validate_reused_calibration is off)."
    )
    return PreviousCalibration(
        held,
        record,
        True,
        f"R reuses it, recorded as a reuse (not a new calibration).{then}{caveat}",
        tuple(k for k in MEASUREMENT_FIELDS if measurement[k] is None),
    )


@dataclass
class StartupCalibration:
    """The request before trial 1. :meth:`request` returns True to start
    the trials, False when the operator cancelled the session."""

    monitor: Any  # EyeTrackerMonitor
    tracker: Any
    cfg: EyeTrackerConfig
    screen_monitor: MonitorConfig
    ledger: CalibrationLedger
    subject: str | None
    session: int | None
    show: Callable[[str, str], None]
    poll_keys: Callable[[], list[str]]
    # The runner's session-event emitter, set by the runner (as it sets the
    # eye-tracker monitor's) before the request can be made.
    emit: Callable[[str, dict[str, Any]], None] | None = None
    wait: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.monotonic
    choices: list[str] = field(default_factory=list)
    # Asked before ESC or Q cancels the session (session/pause.py
    # QuitConfirmation.ask); None cancels at once.
    confirm_quit: Callable[[], bool] | None = None
    quit_keys: tuple[str, ...] = ("escape", "q")
    # The live monitor's commands and the runner's publisher, wired by the
    # runner when a live monitor is open; None without one.
    operator: OperatorCommands | None = None
    publish: Callable[[str, str | None], object] | None = None

    def _key(self) -> str:
        """The next key pressed after the request is armed — or the live
        monitor's command, as the key it stands for (``PAGE_KEYS``)."""
        armed_at = self.now() + ARMING_S
        while True:
            if self.operator is not None:
                answers = self.operator.take_offered()
                if answers:
                    return PAGE_KEYS[answers[0]]
            keys = self.poll_keys()
            if keys and self.now() >= armed_at:
                return keys[0]
            self.wait(0.01)

    def _offer(
        self,
        previous: PreviousCalibration,
        accept: str | None,
        message: str,
        validate: str | None = None,
        *,
        quit_label: str,
    ) -> None:
        """Tell the live monitor what the request answers to now, and publish
        it under ``waiting``. Re-offered every time the request is drawn:
        reuse and accept come and go with what the last calibration did."""
        if self.operator is None:
            return
        commands = {"calibrate": "calibrating now"}
        keys = {"calibrate": "return", "quit": quit_label}
        if previous.reusable:
            commands["reuse_calibration"] = "the previous calibration is reused; trials start"
            keys["reuse_calibration"] = REUSE_KEY
        if accept is not None:
            commands["accept_calibration"] = {
                ACCEPTED_UNKNOWN: (
                    "the calibration just run is accepted with an unknown outcome; trials start"
                ),
                "calibrated": "the calibration just run, whose validation passed; trials start",
                REUSED: "the reused calibration, whose validation passed; trials start",
                REUSED_UNVALIDATED: (
                    "the reused calibration is accepted without a passed validation, "
                    "which is recorded; trials start"
                ),
            }.get(
                accept,
                "the calibration just run is accepted without a passed validation, "
                "which is recorded; trials start",
            )
            keys["accept_calibration"] = ACCEPT_UNKNOWN_KEY
        if validate is not None:
            commands["validate"] = validate
            keys["validate"] = VALIDATE_KEY
        commands["quit"] = "the session is cancelled; nothing more is recorded"
        self.operator.offer(Offer("waiting", commands, keys, "the calibration request"))
        if self.publish is not None:
            line = "Calibration request on the subject's screen: Calibrate"
            if previous.reusable:
                line += ", Reuse calibration"
            if accept is not None:
                line += ", Accept calibration"
            if validate is not None:
                line += ", Validate"
            line += " or Quit."
            self.publish("waiting", f"{message} {line}".strip() if message else line)

    def _body(
        self,
        previous: PreviousCalibration,
        message: str,
        accept: str | None,
        validate: str | None = None,
        *,
        quit_label: str,
    ) -> str:
        lines = ["Calibrate the eye tracker before the trials start.", ""]
        if message:
            lines += [message, ""]
        lines += previous.lines()
        lines += ["", "ENTER / C   calibrate now"]
        if accept == ACCEPTED_UNKNOWN:
            lines.append("A           accept the calibration just run (outcome unknown)")
        elif accept == "calibrated":
            lines.append("A           start the trials on the calibration just run")
        elif accept == REUSED:
            lines.append("A           start the trials on the reused calibration")
        elif accept == REUSED_UNVALIDATED:
            lines.append(
                "A           accept the reused calibration without a passed validation (recorded)"
            )
        elif accept is not None:
            lines.append(
                "A           accept the calibration without a passed validation (recorded)"
            )
        if validate is not None:
            lines.append(f"V           {validate}")
        if previous.reusable:
            lines.append("R           reuse the previous calibration")
        lines.append(f"{quit_label:<11} cancel the session (nothing more is recorded)")
        return "\n".join(lines)

    def request(self) -> bool:
        self.poll_keys()  # drop whatever is buffered before the request shows
        previous = previous_calibration(
            self.tracker, self.cfg, self.screen_monitor, self.ledger, self.subject
        )
        try:
            return self._ask(previous)
        finally:
            if self.operator is not None:
                self.operator.withdraw("the calibration request had been answered; not acted on")

    def _waits_for_validate(self) -> bool:
        """Whether the calibration just run waits for the operator's V before
        it is validated (validation_on_command), with none run since."""
        return (
            self.cfg.validate_after_calibration
            and getattr(self.cfg, "validation_on_command", False)
            and getattr(self.monitor, "validation", None) is None
        )

    def _unvalidated(self) -> str | None:
        """Why the calibration just run may not start trials by itself, or
        None when its validation passed (or the rig asks for none).

        The eye-tracker monitor validates after a calibration that took
        (``validate_after_calibration``) and keeps the result; a new
        calibration clears the one before it, so what is read here is this
        calibration's own.
        """
        if not self.cfg.validate_after_calibration:
            return None
        validation = getattr(self.monitor, "validation", None)
        if validation is None:
            return "The calibration took, but no validation of it ran, so its accuracy is unknown."
        if validation.fault or validation.aborted or not validation.accepted:
            return f"The calibration took, but its validation did not pass: {validation.summary()}."
        return None

    def _validate_reuse(self) -> str | None:
        """Validate the calibration the tracker holds, about to be reused.
        None when it passed; else why it may not start trials by itself."""
        try:
            validation = self.monitor.validate()
        except Exception as error:  # noqa: BLE001 - before trial 1: said, and the request stays up
            log.exception("the validation of the reused calibration did not run")
            return f"The validation of the reused calibration did not run ({error})."
        if validation is None:
            return "No validation of the reused calibration ran, so its accuracy now is unknown."
        if validation.fault or validation.aborted or not validation.accepted:
            return f"The validation of the reused calibration did not pass: {validation.summary()}."
        return None

    def _ask(self, previous: PreviousCalibration) -> bool:
        message = ""
        # The calibration A would accept, and as what (ACCEPTED_*, or
        # REUSED_UNVALIDATED with no result: the previous one; "calibrated"
        # or REUSED once a validation asked for with V has passed); None
        # when there is nothing to accept.
        pending: tuple[str, CalibrationResult | None] | None = None
        # What V does here, in words, or None when V does nothing: only
        # after a calibration or a reuse was tried at this request, so the
        # key is never named where it is not taken.
        validate: str | None = None
        # A calibration that took and waits for the operator's V
        # (validation_on_command): a validation that then passes starts the
        # trials, as the automatic one did.
        start_on_pass = False
        validation_attempted = False
        while True:
            waiting = start_on_pass and not validation_attempted
            accept = pending[0] if pending is not None and not waiting else None
            action_keys = set(CALIBRATE_KEYS)
            if validate is not None:
                action_keys.add(VALIDATE_KEY)
            if accept is not None:
                action_keys.add(ACCEPT_UNKNOWN_KEY)
            if previous.reusable and not waiting:
                action_keys.add(REUSE_KEY)
            quit_keys = tuple(key for key in self.quit_keys if key not in action_keys) or (
                "escape",
            )
            quit_label = (
                "ESC" if set(quit_keys) == CANCEL_KEYS else " or ".join(map(key_label, quit_keys))
            )
            if waiting:
                self.show(
                    TITLE,
                    message + f"\n\nV   Validate\nC   Recalibrate\n{quit_label}   Cancel",
                )
                if self.operator is not None:
                    self.operator.offer(
                        Offer(
                            "waiting",
                            {
                                "validate": "validate the calibration",
                                "calibrate": "recalibrate",
                                "quit": "cancel",
                            },
                            {"validate": "v", "calibrate": "return", "quit": quit_label},
                            "the calibration request",
                        )
                    )
                    if self.publish is not None:
                        self.publish("waiting", message)
            else:
                self.show(
                    TITLE, self._body(previous, message, accept, validate, quit_label=quit_label)
                )
                self._offer(previous, accept, message, validate, quit_label=quit_label)
            key = self._key()
            if key in quit_keys or key == PAGE_CANCEL:
                if key != PAGE_CANCEL and self.confirm_quit is not None and not self.confirm_quit():
                    continue
                self._chosen("cancelled", previous, None)
                return False
            if key in CALIBRATE_KEYS:
                result = self.monitor.calibrate()
                self.poll_keys()
                pending = None
                validate = None
                start_on_pass = False
                if result.aborted:
                    message = (
                        f"The calibration was aborted ({result.note}). Trials do not start "
                        "on the previous model: calibrate again, reuse it explicitly, or cancel."
                    )
                elif result.ok is False:
                    message = f"NOT calibrated: {result.note}. Calibrate again, or cancel."
                elif isinstance(stale := getattr(self.monitor, "fit_stale", None), str):
                    # A camera tracking change the fit was not made after:
                    # nothing to accept, only to calibrate again.
                    message = f"{stale} Calibrate again, or cancel."
                elif result.ok is None:
                    message = (
                        f"The calibration finished, but the tracker did not report whether it "
                        f"took ({result.note}). Calibrate again, or A to accept it as unknown."
                    )
                    pending = (ACCEPTED_UNKNOWN, result)
                elif self._waits_for_validate():
                    message = "Calibration complete. Press V to validate. Trials start on a pass."
                    pending = (ACCEPTED_UNVALIDATED, result)
                    validate = "validate the calibration"
                    start_on_pass = True
                    validation_attempted = False
                else:
                    unvalidated = self._unvalidated()
                    if unvalidated is None:
                        return self._chosen("calibrated", previous, result)
                    # The tracker took the fit; what it measures is another
                    # question, and the answer was not "good". Trials wait
                    # for a decision, as they do after a failed calibration.
                    message = (
                        f"{unvalidated} Calibrate again, V to validate it again, or A to "
                        "accept it as it is (recorded with the validation's numbers)."
                    )
                    pending = (ACCEPTED_UNVALIDATED, result)
                    validate = "validate the calibration again (trials wait for A)"
                previous = previous_calibration(
                    self.tracker, self.cfg, self.screen_monitor, self.ledger, self.subject
                )
            elif key == VALIDATE_KEY and validate is not None:
                validation_attempted = True
                message, pending = self._validate_again(pending)
                self.poll_keys()
                if start_on_pass and pending is not None and pending[0] == "calibrated":
                    return self._chosen("calibrated", previous, pending[1])
                if start_on_pass:
                    validate = "validate the calibration again (the trials start when it passes)"
            elif key == ACCEPT_UNKNOWN_KEY and pending is not None and not waiting:
                return self._chosen(pending[0], previous, pending[1])
            elif key == REUSE_KEY and previous.reusable and not waiting:
                start_on_pass = False
                if not self.cfg.validate_reused_calibration:
                    return self._chosen(REUSED, previous, None)
                # A model fitted in another run: measured on this subject,
                # now, before a trial is run on it.
                failed = self._validate_reuse()
                self.poll_keys()
                if failed is None:
                    return self._chosen(REUSED, previous, None)
                message = (
                    f"{failed} Calibrate now, V to validate it again, or A to go on with "
                    "the reused calibration as it is (recorded with the validation's numbers)."
                )
                pending = (REUSED_UNVALIDATED, None)
                validate = "validate the reused calibration again (trials wait for A)"

    def _validate_again(
        self, pending: tuple[str, CalibrationResult | None] | None
    ) -> tuple[str, tuple[str, CalibrationResult | None] | None]:
        """V at the request: one more validation, asked for, of the model
        the tracker holds. Returns the request's message and what A accepts
        afterwards. It never starts the trials: a validation that now passes
        makes A a plain start."""
        failed = self._validate_reuse()
        if pending is None:
            return ("", None)
        kind, result = pending
        reused = kind in (REUSED, REUSED_UNVALIDATED)
        if failed is None:
            what = "reused calibration" if reused else "calibration"
            return (
                f"The validation of the {what} now passes. A starts the trials on it; "
                "or calibrate again.",
                (REUSED if reused else "calibrated", result),
            )
        failed = (
            failed.replace("the reused calibration", "the calibration") if not reused else failed
        )
        return (
            f"{failed} Calibrate again, V to validate again, or A to accept it as it is "
            "(recorded with the validation's numbers).",
            (REUSED_UNVALIDATED if reused else ACCEPTED_UNVALIDATED, result),
        )

    def _chosen(
        self, choice: str, previous: PreviousCalibration, result: CalibrationResult | None
    ) -> bool:
        self.choices.append(choice)
        log.info("calibration before trial 1: %s", choice)
        if self.emit is None:
            raise RuntimeError("StartupCalibration.emit is wired by the session runner")
        payload: dict[str, Any] = {
            "choice": choice,
            "previous": previous.as_dict(),
            "result": result.summary() if result is not None else None,
        }
        if result is not None and choice != "calibrated":
            # Accepted by the operator, not by a validation. What the
            # validation of this calibration said goes on the record with
            # the choice: the reason in words, and the numbers.
            reason = self._unvalidated()
            validation = getattr(self.monitor, "validation", None)
            if reason is not None:
                payload["reason"] = reason
                log.warning("calibration before trial 1 accepted by the operator: %s", reason)
            if reason is not None and validation is not None:
                payload["on_failed_validation"] = failed_validation_record(validation)
        elif choice in (REUSED, REUSED_UNVALIDATED):
            # The validation the reuse goes on under: the fresh one just run
            # (validate_reused_calibration), or None where the rig runs
            # none. The monitor keeps a validation only for the model the
            # tracker holds now (a new fit clears it), so whatever it holds
            # is about the very calibration being reused. One that did not
            # pass makes the reuse an override, recorded as one.
            validation = getattr(self.monitor, "validation", None)
            payload["validation"] = (
                failed_validation_record(validation) | {"accepted": validation.accepted}
                if validation is not None
                else None
            )
            if choice == REUSED_UNVALIDATED and validation is None:
                payload["reason"] = "No validation of the reused calibration ran."
            if validation is not None and (
                validation.fault or validation.aborted or not validation.accepted
            ):
                reason = (
                    "The calibration reused is the one whose validation did not pass: "
                    f"{validation.summary()}."
                )
                payload["reason"] = reason
                payload["on_failed_validation"] = failed_validation_record(validation)
                log.warning("calibration before trial 1 reused by the operator: %s", reason)
        self.emit("CALIBRATION_CHOICE", payload)
        return True
