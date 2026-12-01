"""Screen geometry: the one place pixels and degrees convert.

Two coordinate frames, named explicitly everywhere:

- **screen px**: origin top-left, y grows down — what trackers and window
  systems natively speak.
- **centered px**: origin at screen center, y grows up — what stimulus
  placement and phase logic use.

Degree conversion uses, by default, the *linear* small-angle model in both
directions (``px_per_deg = px_per_cm * distance_cm * tan(1°)``). The
invariant that matters is that ``px2deg`` is the *exact inverse* of the
``deg2px`` that placed the stimulus. Pairing it with an arctangent "more
physical" inverse instead silently mis-measures every eccentric position, by
up to a third of the effect size at the eccentricities a saccade task
actually uses. Whatever model places stimuli must be the model that reads
positions back.

A rig may ask for the exact flat-screen model instead
(``monitor.visual_angle: tangent``). Then both directions change together:
a coordinate ``deg`` along an axis is the angle at the eye between the
screen centre and that point, ``px = distance_px * tan(deg)``, and
``px2deg`` is its arctangent. What that does and does not make exact:

- a position's x and y, each measured from the screen centre along its own
  axis, are true angles, and they read back exactly;
- the angle between two points (a gaze error) is the true angle between
  the two lines of sight (:meth:`Screen.separation_deg`);
- a full width or diameter is :meth:`Screen.size2px`, not ``deg2px``.

Which API is which, under either model:

==========================  ==================================================
``deg2px`` / ``px2deg``     one *coordinate*: a point's distance from the
                            screen centre along an axis. Tangent:
                            ``d * tan(deg)``.
``size2px`` / ``px2size``   a *full* width or diameter, centred on the screen
                            centre, endpoint to endpoint. Tangent:
                            ``2 * d * tan(deg / 2)``.
``separation_deg``          the angle between two points (a gaze error).
==========================  ==================================================

Under ``linear`` ``size2px`` is ``deg2px`` (``deg * px_per_deg``), so
nothing a linear rig draws has moved. Under ``tangent`` they differ, and it
matters which is used: ``deg2px(20)`` as a width spans endpoints at
``±d*tan(20°)/2``, which subtend 20.63°, not 20°; ``size2px(20)`` puts them
at ``±d*tan(10°)``, exactly 20° apart.

What is *not* rescaled under either model: a size is one number of pixels,
the one it has centred on the screen centre. A shape drawn away from the
centre keeps those pixels and subtends less. Radius-like fields (a fixation
window's radius, a stability limit) go through ``deg2px`` and keep their
own meaning: the distance from the centre of a point that many degrees out.

``px_per_deg`` is the same number under both models (the scale at the
centre), so code that only wants the geometry can still recover it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from alhazen.config.models import MonitorConfig

_TAN_ONE_DEG = math.tan(math.radians(1.0))

LINEAR = "linear"
TANGENT = "tangent"


@dataclass(frozen=True)
class Screen:
    width_px: int
    height_px: int
    px_per_deg: float
    # "linear" (today's model, the default) or "tangent" (the module says).
    model: Literal["linear", "tangent"] = "linear"

    def __post_init__(self) -> None:
        if self.model not in (LINEAR, TANGENT):
            raise ValueError(
                f"visual-angle model must be 'linear' or 'tangent', got {self.model!r}"
            )

    @classmethod
    def from_monitor(cls, monitor: MonitorConfig) -> Screen:
        px_per_cm = monitor.width_px / monitor.width_cm
        return cls(
            width_px=monitor.width_px,
            height_px=monitor.height_px,
            px_per_deg=px_per_cm * monitor.distance_cm * _TAN_ONE_DEG,
            # a monitor-shaped object from before the option is linear
            model=getattr(monitor, "visual_angle", "linear"),
        )

    @property
    def distance_px(self) -> float:
        """The viewing distance in pixels: what ``px_per_deg`` was made from."""
        return self.px_per_deg / _TAN_ONE_DEG

    def deg2px(self, deg: float) -> float:
        if self.model == LINEAR:
            return deg * self.px_per_deg
        if not -90.0 < deg < 90.0:
            raise ValueError(
                f"{deg!r} degrees from the screen centre is not on a flat screen "
                "(monitor.visual_angle: tangent needs an angle inside ±90)"
            )
        return self.distance_px * math.tan(math.radians(deg))

    def px2deg(self, px: float) -> float:
        if self.model == LINEAR:
            return px / self.px_per_deg
        return math.degrees(math.atan(px / self.distance_px))

    def size2px(self, deg: float) -> float:
        """A full width or diameter of ``deg``, centred on the screen
        centre, in px (the module says how it differs from ``deg2px``)."""
        if self.model == LINEAR:
            return deg * self.px_per_deg
        if not -180.0 < deg < 180.0:
            raise ValueError(
                f"a width of {deg!r} degrees does not fit on a flat screen "
                "(monitor.visual_angle: tangent needs a width inside ±180)"
            )
        return 2.0 * self.distance_px * math.tan(math.radians(deg) / 2.0)

    def px2size(self, px: float) -> float:
        """The inverse of :meth:`size2px`: the angle a centred full width of
        ``px`` subtends."""
        if self.model == LINEAR:
            return px / self.px_per_deg
        return 2.0 * math.degrees(math.atan(px / (2.0 * self.distance_px)))

    def px2deg_array(self, px: Any) -> Any:
        """``px2deg`` over an array (NaN stays NaN)."""
        px = np.asarray(px, dtype=float)
        if self.model == LINEAR:
            return px / self.px_per_deg
        return np.degrees(np.arctan(px / self.distance_px))

    def separation_deg(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        """The angle between two points given in px from the screen centre.

        Linear: their distance in px over ``px_per_deg``, as it always was.
        Tangent: the angle at the eye between the two lines of sight.
        """
        if self.model == LINEAR:
            return math.hypot(a[0] - b[0], a[1] - b[1]) / self.px_per_deg
        d = self.distance_px
        cross = math.hypot((a[1] - b[1]) * d, (b[0] - a[0]) * d, a[0] * b[1] - a[1] * b[0])
        dot = a[0] * b[0] + a[1] * b[1] + d * d
        return math.degrees(math.atan2(cross, dot))

    def screen_to_centered(self, sx: float, sy: float) -> tuple[float, float]:
        return (sx - self.width_px / 2.0, self.height_px / 2.0 - sy)

    def centered_to_screen(self, cx: float, cy: float) -> tuple[float, float]:
        return (cx + self.width_px / 2.0, self.height_px / 2.0 - cy)


def within_radius(point: tuple[float, float], center: tuple[float, float], radius: float) -> bool:
    dx, dy = point[0] - center[0], point[1] - center[1]
    return dx * dx + dy * dy <= radius * radius
