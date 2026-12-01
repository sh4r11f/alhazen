"""Linear degrees to true visual angle, for runs placed with the linear model.

Every run so far placed its stimuli, and recorded its gaze positions, with
one pixels-per-degree for the whole screen (display/screen.py): a column in
"degrees" is ``px / px_per_deg``, with ``px_per_deg = px_per_cm *
distance_cm * tan(1 deg)``. Those are *linear degrees*. At the screen centre
they are degrees of visual angle; away from it they overstate the angle,
by about 1% at 10 degrees and 4% at 20.

The correction needs no geometry, because the geometry cancels: a point
``d`` linear degrees from the centre is ``d * tan(1 deg)`` viewing distances
from it, so its true angle is ``atan(d * tan(1 deg))``.

These are for columns recorded under ``monitor.visual_angle: linear`` (the
default; :func:`visual_angle_model` reads which a run used). A run recorded
under ``tangent`` already holds true angles along each axis: converting it
again would be wrong, and :func:`require_linear` says so.

What "true" means here, for a position ``(x, y)``:

- :func:`linear_to_visual_angle` converts one axis: the angle between the
  screen centre and the point's projection on that axis. Converting x and y
  separately gives the tangent model's own coordinates.
- :func:`eccentricity` is the angle between the line of sight to the screen
  centre and the one to the point.
- :func:`separation` is the angle between the lines of sight to two points
  (a gaze error, a saccade's amplitude).

All of it assumes what the linear model itself assumes: a flat screen,
viewed along its normal, from the configured distance, with the eye in line
with the screen centre.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from alhazen.errors import DataError

_TAN_ONE_DEG = math.tan(math.radians(1.0))

LINEAR = "linear"
TANGENT = "tangent"


def linear_to_visual_angle(deg: Any) -> Any:
    """Linear degrees from the screen centre, along one axis or along the
    line from the centre, as true visual angle. Arrays in, arrays out; NaN
    stays NaN."""
    return np.degrees(np.arctan(np.asarray(deg, dtype=float) * _TAN_ONE_DEG))


def visual_angle_to_linear(deg: Any) -> Any:
    """The inverse of :func:`linear_to_visual_angle`: the linear degrees a
    config needs to put something at a true angle (inside ±90)."""
    deg = np.asarray(deg, dtype=float)
    if np.any(np.abs(deg[np.isfinite(deg)]) >= 90.0):
        raise ValueError("a true visual angle of 90 degrees or more is not on a flat screen")
    return np.tan(np.radians(deg)) / _TAN_ONE_DEG


def eccentricity(x_deg: Any, y_deg: Any) -> Any:
    """The true angle from the screen centre of a point given in linear
    degrees."""
    x = np.asarray(x_deg, dtype=float)
    y = np.asarray(y_deg, dtype=float)
    return linear_to_visual_angle(np.hypot(x, y))


def separation(x1_deg: Any, y1_deg: Any, x2_deg: Any, y2_deg: Any) -> Any:
    """The true angle between two points given in linear degrees: the angle
    at the eye between the two lines of sight."""
    ax, ay, bx, by = (
        np.asarray(v, dtype=float) * _TAN_ONE_DEG for v in (x1_deg, y1_deg, x2_deg, y2_deg)
    )
    # the lines of sight are (ax, ay, 1) and (bx, by, 1)
    cross = np.sqrt((ay - by) ** 2 + (bx - ax) ** 2 + (ax * by - ay * bx) ** 2)
    dot = ax * bx + ay * by + 1.0
    return np.degrees(np.arctan2(cross, dot))


def visual_angle_model(run_dir: Path | str) -> str:
    """Which model placed and read back this run: ``"linear"`` or
    ``"tangent"``, from its own config snapshot. A snapshot from before the
    option existed is linear, which is what every such run used."""
    path = Path(run_dir) / "config_snapshot.yaml"
    try:
        snapshot = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise DataError(
            f"{path} cannot be read, so the visual-angle model this run used is unknown: {e}"
        ) from e
    try:
        monitor = snapshot["config"]["rig"]["monitor"]
        model = monitor.get("visual_angle", LINEAR)
    except (KeyError, TypeError, AttributeError) as e:
        raise DataError(f"{path} has no config.rig.monitor block: {e}") from e
    if model not in (LINEAR, TANGENT):
        raise DataError(f"{path} names a visual-angle model this alhazen does not know: {model!r}")
    return str(model)


def require_linear(run_dir: Path | str) -> None:
    """Refuse a run whose degrees are already true angles, before they are
    converted a second time."""
    if visual_angle_model(run_dir) != LINEAR:
        raise DataError(
            f"{run_dir} was recorded with monitor.visual_angle: tangent, so its positions "
            "in degrees are already true visual angles along each axis. Converting them "
            "from linear degrees would be wrong."
        )
