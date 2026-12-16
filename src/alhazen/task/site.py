"""A task's use of the session's recording site.

``setup.site`` is the session's site (``alhazen.config.site.Site``), or None
when the session was given none. A task that cannot run without one declares
``requires_site = True`` and such a session is refused when it is built,
before anything is written. ``place_site`` turns the site into a position
and a size that fit the screen.
"""

from __future__ import annotations

from dataclasses import dataclass

from alhazen.config.site import SITE_HOW, Site
from alhazen.display.screen import Screen
from alhazen.errors import ConfigError


@dataclass(frozen=True)
class SitePlacement:
    """Where to draw at the site: ``center_dva`` (x right, y up), and
    ``size_dva``, the site's diameter or the largest one centred there that
    stays on the screen. ``clipped`` says the size was reduced."""

    center_dva: tuple[float, float]
    size_dva: float
    clipped: bool


def require_site(site: Site | None, task_name: str) -> Site:
    """``site``, or a ConfigError saying how to give one."""
    if site is None:
        raise ConfigError(
            f"task {task_name!r} needs the session's recording site (the receptive field's "
            f"centre and size) and this session has none; {SITE_HOW}"
        )
    return site


def place_site(site: Site, screen: Screen, *, min_size_dva: float = 0.0) -> SitePlacement:
    """The site's position and size, clipped against ``screen``.

    The centre is never moved: a centre off the screen is a ConfigError
    naming the site and the screen's extent. A field that reaches past an
    edge keeps its centre and gets the largest diameter that fits, and it is
    a ConfigError when that is smaller than ``min_size_dva``.
    """
    x, y = site.rf_center_dva
    half_w = abs(screen.px2deg(screen.width_px / 2.0))
    half_h = abs(screen.px2deg(screen.height_px / 2.0))
    room = min(half_w - abs(x), half_h - abs(y))
    if room <= 0:
        raise ConfigError(
            f"the site's RF centre ({x:g}, {y:g}) dva is off the screen, which reaches "
            f"±{half_w:.2f} dva horizontally and ±{half_h:.2f} dva vertically at this "
            f"viewing distance. Check the site's centre (x right, y up, from the screen "
            f"centre) and the rig's monitor geometry"
        )
    size = min(site.rf_size_dva, 2.0 * room)
    if size < min_size_dva:
        raise ConfigError(
            f"the site's RF centre ({x:g}, {y:g}) dva is {room:.2f} dva from the screen's "
            f"edge: at most {size:.2f} dva of its {site.rf_size_dva:g} dva fit, and the "
            f"task needs {min_size_dva:g} dva"
        )
    return SitePlacement((float(x), float(y)), float(size), size < site.rf_size_dva)
