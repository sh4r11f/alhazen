"""What the eye tracker was set to, and what it says it is set to.

A run's record of its tracker, in session.json under ``eyetracker``
(scientific review 2.4). Two things, kept apart:

- **configured**: what the rig file asked for (:func:`configured_settings`).
  The one place these are written: the accuracy limits, the drift limit and
  where it came from, which points a validation walks, the sample-time and
  recording-path choices and the message tags sit here beside the species
  and the camera settings, and the data-quality summary's ``tracker`` block
  is cut from the same record.
- **reported**: what the device, or its vendor library, answered when asked
  (``reported_settings()``, an optional capability, protocol.py): the
  sampling rate, the filters, the pupil and corneal-reflection modes, the
  parser settings, the illuminator level, the firmware and library versions.
  ``values`` holds answers and nothing else. A setting the device cannot
  report is not left out: it is listed under ``not_reported`` with the
  reason, so a reader can tell "not asked" from "cannot be known". What the
  session wrote to the device without being able to read it back is under
  ``applied``, and what a backend estimated from its own data under
  ``measured``, with the method: neither is ever in ``values``.

The device is read before trial 1 and again at teardown; a value that
differs between the two is listed (``changed``). Each read carries the UTC
moment it was made, which is when the question was asked and nothing else.

A read that fails is a line in the record and a warning in the log, never an
error: no session is refused, paused or ended because a tracker would not
say what it is set to.

Pure functions and plain data; the device calls are the backends'.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from alhazen.config.models import EyeTrackerConfig, led_intensity_range
from alhazen.devices.eyetracker.eye_naming import camera_eye_of, eye_naming, subject_eye_of

log = logging.getLogger(__name__)

SETTINGS_SCHEMA_VERSION = 1

# Which subject kind (task/subject_kind.py) each TRACKPixx3 species
# optimization is for.
SPECIES_SUBJECT_KIND = {"human": "human", "nhp": "monkey"}

# Why a tracker with no ``reported_settings()`` has nothing under "reported".
NO_READBACK = "this eye tracker backend reports no settings"


@dataclass(frozen=True)
class ReportedSettings:
    """What a device answered about itself.

    ``values``: setting name -> what the device or its library returned,
    plain data. ``not_reported``: setting name -> why there is no value (the
    library has no call that reads it, the call failed, the device did not
    answer). ``read_by``: setting name -> the vendor call or variable the
    value came from, for the settings whose name does not say.
    """

    values: dict[str, Any] = field(default_factory=dict)
    not_reported: dict[str, str] = field(default_factory=dict)
    read_by: dict[str, str] = field(default_factory=dict)
    # Not readbacks, and kept out of ``values``. ``applied``: what the
    # session wrote to the device and the device cannot say back (a setting
    # here is also in ``not_reported``). ``measured``: what the backend
    # estimated from its data, each with how.
    applied: dict[str, Any] = field(default_factory=dict)
    measured: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "values": dict(self.values),
            "not_reported": dict(self.not_reported),
            "read_by": dict(self.read_by),
            "applied": dict(self.applied),
            "measured": dict(self.measured),
        }


def configured_settings(cfg: EyeTrackerConfig, px_per_deg: float | None = None) -> dict[str, Any]:
    """What the rig asked of the tracker, as recorded: every setting that
    decides how the eye was measured or how a measurement was judged.

    A superset of the data-quality summary's ``tracker`` block, which is
    this record (session/eyetracker.py data_quality_summary). None is a
    setting the rig left to the device or to the default named beside it.
    """
    record: dict[str, Any] = {
        "backend": cfg.backend,
        "calibration_type": cfg.calibration_type,
        "calibration_area": cfg.calibration_area,
        "validation_targets": cfg.validation_targets,
        "eye": cfg.eye,
        "px_per_deg": px_per_deg,
        # mean_threshold_deg, worst_threshold_deg, limit_rule (review 2.1).
        **cfg.accuracy_limits(),
        # Review 2.3: the largest offset a drift correction applies, and
        # whether the rig wrote it or it is the accuracy limit.
        "drift_limit_deg": cfg.drift_limit_deg,
        "drift_limit_rule": cfg.drift_limit_rule,
        "validation_extra_points_deg": [list(point) for point in cfg.validation_extra_points_deg],
        "validation_min_unique_samples": cfg.validation_min_unique_samples,
        "validation_min_valid_fraction": cfg.validation_min_valid_fraction,
        "validate_after_calibration": cfg.validate_after_calibration,
        "validation_on_command": cfg.validation_on_command,
        "calibration_opens_camera": cfg.calibration_opens_camera,
        "validate_reused_calibration": cfg.validate_reused_calibration,
        "calibration_reuse_max_age_h": cfg.calibration_reuse_max_age_h,
        "calibration_advance": cfg.calibration_advance,
        "monocular": cfg.monocular,
        "device_id": cfg.device_id,
        "tracking_mode": cfg.tracking_mode,
        "message_tags": cfg.message_tags,
        "max_sample_gap_ms": cfg.max_sample_gap_ms,
        "max_consecutive_dropouts": cfg.max_consecutive_dropouts,
    }
    if cfg.backend == "viewpixx":
        record.update(
            {
                "species": cfg.species,
                "species_mismatch": cfg.species_mismatch,
                "led_intensity": cfg.led_intensity,
                "iris_size_px": cfg.iris_size_px,
                "pupil_threshold": cfg.pupil_threshold,
                "sample_time": cfg.sample_time,
                "max_sample_age_ms": cfg.max_sample_age_ms,
                "recording_path": cfg.recording_path,
                "calibration_fixation_check": cfg.calibration_fixation_check,
                "calibration_fixation_tolerance_deg": cfg.calibration_fixation_tolerance_deg,
                # Whose left and right (eye_naming.py): what the rig file
                # says of the camera image's left side, the camera eye the
                # session reads (the device's and the file's name for it),
                # the subject's eye that is (null when the rig does not
                # say), and which naming this run's left and right use.
                "camera_left_is": cfg.camera_left_is,
                "camera_eye": camera_eye_of(cfg.eye, cfg.camera_left_is),
                "subject_eye": subject_eye_of(
                    camera_eye_of(cfg.eye, cfg.camera_left_is), cfg.camera_left_is
                ),
                "eye_naming": eye_naming(cfg.camera_left_is),
            }
        )
    return record


def species_disagreement(cfg: EyeTrackerConfig, subject_kind: str | None) -> str | None:
    """Why the rig's ``species`` does not suit this session's subject, in
    words, or None when it does, or when either is not stated.

    ``species: nhp`` with a human is the one that matters most: that mode
    lets the illuminator go to levels VPixx allows for non-human primates
    only, and VPixx says it should not be used with human participants.
    """
    species = cfg.species
    if species is None or subject_kind is None:
        return None
    expected = SPECIES_SUBJECT_KIND[species]
    if expected == subject_kind:
        return None
    if species == "nhp":
        return (
            f"the rig sets the TRACKPixx3 to species: nhp (non-human primate), but the "
            f"task's subject_kind is {subject_kind}. VPixx says that mode should not be "
            f"used with human participants: it tracks with a relaxed pupil-size limit, "
            f"and the device then accepts infrared levels above the human range (alhazen "
            f"sends none above 8 in this session). Set eyetracker.species: human for this "
            f"subject."
        )
    return (
        f"the rig sets the TRACKPixx3 to species: {species}, but the task's subject_kind "
        f"is {subject_kind}. The human mode keeps the device's limit on pupil size "
        f"relative to iris width and the 0-8 illuminator range; VPixx's non-human-primate "
        f"mode (eyetracker.species: nhp) is the one meant for this subject."
    )


def read_reported(tracker: Any) -> ReportedSettings | None:
    """Ask the tracker what it is set to. None: the backend has no such
    call. A call that raises is an answer of its own — nothing reported,
    and why — and never an error."""
    ask = getattr(tracker, "reported_settings", None)
    if ask is None:
        return None
    try:
        reported = ask()
    except Exception as e:  # noqa: BLE001 - a record, never a failure
        log.warning("the eye tracker did not report its settings: %s", e)
        return ReportedSettings(not_reported={"all": f"the read failed: {e}"})
    if not isinstance(reported, ReportedSettings):
        log.warning(
            "the eye tracker's reported_settings() returned %s, not ReportedSettings; "
            "nothing is recorded from it",
            type(reported).__name__,
        )
        return ReportedSettings(
            not_reported={"all": f"reported_settings() returned {type(reported).__name__}"}
        )
    return reported


def disagreements(configured: Mapping[str, Any], reported: ReportedSettings | None) -> list[str]:
    """One line per setting the rig asked for and the device reports
    another value of. Only ``values``, the device's own answers, are
    compared: what the session applied or measured is not a readback."""
    if reported is None:
        return []
    lines = []
    for name, held in reported.values.items():
        asked = configured.get(name)
        if asked is None or isinstance(asked, bool) or name not in configured:
            continue
        if str(held).strip().upper() != str(asked).strip().upper():
            lines.append(
                f"the rig asks for {name} = {asked!r}; the tracker reports {held!r} "
                f"({reported.read_by.get(name, name)})"
            )
    return lines


def read_record(reported: ReportedSettings | None, when: str, utc: str) -> dict[str, Any]:
    """One read of the device, as session.json holds it."""
    if reported is None:
        nothing = ReportedSettings(not_reported={"all": NO_READBACK})
        return {"when": when, "read_utc": utc, **nothing.as_json()}
    return {"when": when, "read_utc": utc, **reported.as_json()}


def settings_record(
    cfg: EyeTrackerConfig,
    tracker: Any,
    *,
    subject_kind: str | None,
    px_per_deg: float | None,
    utc: str,
) -> dict[str, Any]:
    """session.json's ``eyetracker``, as it stands before trial 1."""
    configured = configured_settings(cfg, px_per_deg)
    reported = read_reported(tracker)
    warnings = disagreements(configured, reported)
    mismatch = species_disagreement(cfg, subject_kind)
    if mismatch is not None:
        warnings.insert(0, mismatch)
    return {
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "backend": cfg.backend,
        "configured": configured,
        "reported": read_record(reported, "before trial 1", utc),
        # Filled in at teardown (end_record): the same read again, and what
        # differs from the first.
        "reported_at_end": None,
        "species": {
            "configured": cfg.species,
            # No tracker alhazen drives reports its species mode.
            "reported": None,
            "subject_kind": subject_kind,
            "agrees": None
            if cfg.species is None or subject_kind is None
            else SPECIES_SUBJECT_KIND[cfg.species] == subject_kind,
        },
        # The IR illuminator levels this session could put on a TRACKPixx3:
        # above the human range only for a declared monkey on a rig that
        # says species: nhp. Null on any other tracker.
        "led_intensity_range": list(led_intensity_range(cfg.species, subject_kind))
        if cfg.backend == "viewpixx"
        else None,
        "warnings": warnings,
    }


def end_record(start: Mapping[str, Any], tracker: Any, utc: str) -> dict[str, Any]:
    """``reported_at_end``: the device read again at teardown, and every
    setting whose value is not the one read before trial 1."""
    reported = read_reported(tracker)
    record = read_record(reported, "teardown", utc)
    before = (start.get("reported") or {}).get("values") or {}
    record["changed"] = {
        name: {"before_trial_1": before[name], "teardown": value}
        for name, value in record["values"].items()
        if name in before and before[name] != value
    }
    return record


__all__ = [
    "NO_READBACK",
    "SETTINGS_SCHEMA_VERSION",
    "SPECIES_SUBJECT_KIND",
    "ReportedSettings",
    "configured_settings",
    "disagreements",
    "end_record",
    "read_record",
    "read_reported",
    "settings_record",
    "species_disagreement",
]
