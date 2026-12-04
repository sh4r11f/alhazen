"""What a TRACKPixx3 camera set-up is told and suggested: pure functions.

The suggested expected iris size, whether a corneal reflection centre says a
reflection was found, whether search limits are set, and the notice for a rig
that names no species. Nothing here touches a device; viewpixx.py reads the
device and the session, check-rig and the dashboard say the same sentences.
"""

from __future__ import annotations

import math
from typing import Any

from alhazen.config.models import IRIS_SIZE_RANGE_PX

# TPxGetLens / TPxSetLens lens types (pypixxlib's TPxSetLens docstring).
LENS_MM = {0: 25, 1: 50, 2: 75}

NO_REFLECTION = "pupil but no corneal reflection"


def reflection_found(x: float, y: float) -> bool:
    """Does this centre say the device found a corneal reflection?

    ASSUMED, not verified on hardware: an eye with no reflection reads as an
    exact (0, 0), the value the call's buffer starts with, or as a value that
    is not finite. The same test ``raw_eye_measured`` makes of a raw vector.
    """
    return math.isfinite(x) and math.isfinite(y) and not (x == 0.0 and y == 0.0)


# The iris the suggestion assumes, and the camera image's width in px: the
# two constants of pypixxlib's formulas.
IRIS_MM = 12.0
IRIS_SUGGESTION_DISAGREEMENT = 0.10
IRIS_NOTE_BELOW = 0.70
IRIS_NOTE_ABOVE = 1.30
IRIS_GUIDANCE = "Fit the circle to the outer edge of the iris, not the pupil."
# lens type -> (slope, intercept) of the denominator, distance in mm.
_IRIS_FORMULA = {0: (0.33475, 8.6350), 1: (0.16661, -2.5458), 2: (0.11177, -4.2935)}


def suggested_iris_size(lens_type: int, distance_mm: float) -> int | None:
    """The expected iris size, in camera px, for a 12 mm iris seen through
    ``lens_type`` (0: 25 mm, 1: 50 mm, 2: 75 mm) at ``distance_mm``, the
    value ``TPxGetDistance`` returns. That value is in mm: pypixxlib's
    tracker.py takes it as "dist = TPxGetDistance() # this is in mm", and
    VPixx's TPxCalibrationTesting.py shows ``TPxGetDistance() // 10`` as cm.

    The three formulas are pypixxlib's own starting values
    (``TRACKPixx3.setIrisSize`` in pypixxlib's tracker.py, 1.9.2):
    ``12.0 * 1280.0 / (a * distance + b)`` with (a, b) per lens type. None
    for a lens type or a distance the formulas give no size in the camera
    image for (IRIS_SIZE_RANGE_PX), which is also what a distance in another
    unit comes to. For human eyes.
    """
    formula = _IRIS_FORMULA.get(lens_type)
    if formula is None or not math.isfinite(distance_mm) or distance_mm <= 0:
        return None
    slope, intercept = formula
    denominator = slope * distance_mm + intercept
    if denominator <= 0:
        return None
    size = int(IRIS_MM * 1280.0 / denominator)
    low, high = IRIS_SIZE_RANGE_PX
    return size if low <= size <= high else None


def iris_size_from_density(px_per_mm: float) -> int | None:
    """pypixxlib's other starting value (``TRACKPixx3.updateIrisSize``):
    a 12 mm iris at the pixel density the device reports."""
    if not math.isfinite(px_per_mm) or px_per_mm <= 0:
        return None
    size = int(IRIS_MM * px_per_mm)
    low, high = IRIS_SIZE_RANGE_PX
    return size if low <= size <= high else None


def iris_suggestion(
    species: str | None,
    lens_type: int | None,
    distance_mm: float | None,
    px_per_mm: float | None = None,
    held_px: int | None = None,
) -> dict[str, Any]:
    """What the camera panel and the log say about the expected iris size:
    ``px`` (the suggestion, or None), ``text``, ``note`` (the held value far
    from it, or None) and the inputs. Nothing here writes to the device."""
    record: dict[str, Any] = {
        "px": None,
        "density_px": None,
        "lens_mm": LENS_MM.get(lens_type) if lens_type is not None else None,
        "distance_mm": distance_mm,
        "text": "",
        "note": None,
        "guidance": IRIS_GUIDANCE,
    }
    if species == "nhp":
        record["text"] = (
            "No suggestion: the starting value is for a 12 mm human iris, and this rig "
            "says species: nhp."
        )
        return record
    px = (
        suggested_iris_size(lens_type, distance_mm)
        if lens_type is not None and distance_mm is not None
        else None
    )
    density_px = iris_size_from_density(px_per_mm) if px_per_mm is not None else None
    record["density_px"] = density_px
    if px is None:
        record["text"] = (
            "No suggestion: the lens type and distance the device reports "
            f"({lens_type}, {distance_mm}) give no iris size in the camera image."
        )
        return record
    record["px"] = px
    assert distance_mm is not None
    record["text"] = (
        f"Suggested: {px} px ({IRIS_MM:g} mm iris, {record['lens_mm']} mm lens at "
        f"{distance_mm / 10:g} cm, as the device reports them)"
    )
    if density_px is not None and abs(density_px - px) > IRIS_SUGGESTION_DISAGREEMENT * px:
        record["text"] += (
            f"; the device's pixel density gives {density_px} px. The two differ by more "
            f"than {IRIS_SUGGESTION_DISAGREEMENT:.0%}: check the lens and distance set on "
            "the device"
        )
    record["note"] = iris_held_note(px, held_px)
    return record


def iris_held_note(suggested_px: int | None, held_px: int | None) -> str | None:
    """The quiet note for a held iris size far from the suggestion: under
    70 percent or over 130 percent of it. None otherwise."""
    if suggested_px is None or held_px is None:
        return None
    if IRIS_NOTE_BELOW * suggested_px <= held_px <= IRIS_NOTE_ABOVE * suggested_px:
        return None
    return (
        f"The device holds {held_px} px, "
        f"{'under 70%' if held_px < suggested_px else 'over 130%'} of the suggestion."
    )


def search_limits_set(limits: dict[str, list[int]] | None) -> bool:
    """Is any search limit set? ASSUMED: cleared limits read as all zeros
    (the buffers ``TPxGetSearchLimits`` starts from)."""
    return bool(search_limits_in_use(limits))


def search_limits_in_use(limits: dict[str, list[int]] | None) -> dict[str, list[int]]:
    """The eyes whose search limit is set, with their rectangles (the same
    assumption: a cleared rectangle is all zeros)."""
    if limits is None:
        return {}
    return {eye: rect for eye, rect in limits.items() if any(value != 0 for value in rect)}


def unset_species_notice(subject_kind: str | None = None) -> str:
    """What an operator is told on a TRACKPixx3 rig whose file names no
    species. One sentence, the same in the log, check-rig, the live monitor
    and the dashboard; with a declared ``subject_kind`` it names the value."""
    value = {"human": "human", "monkey": "nhp"}.get(subject_kind or "")
    advice = (
        f"set eyetracker.species: {value} for this {subject_kind}"
        if value is not None
        else "set eyetracker.species to human, or nhp for a monkey"
    )
    return (
        "eyetracker.species is not set: the TRACKPixx3 keeps whatever species mode it "
        f"holds, and that cannot be read back. To state it, {advice}"
    )
