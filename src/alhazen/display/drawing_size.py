"""The screen's drawing size, known before a window opens.

A fullscreen run refuses when its drawing surface is not the size the rig
config says the monitor is (PsychoPyBackend._check_pixels_are_what_the_config_says):
on a Retina Mac the surface is the panel's native pixels, twice the logical
resolution the system settings show, and a config carrying the logical one
would halve every stimulus. That refusal comes after the launch. This module
asks the operating system the same question before it, without PsychoPy and
without opening a window, so the dashboard can say the sentence the run would
and offer the right numbers.

Asked only where the answer is the surface a fullscreen window gets:

- macOS: the display mode's pixel size (CoreGraphics), which is the backing
  store a fullscreen window draws into on Retina and non-Retina screens alike.
- Linux under X11: the monitor's size (XRandR); X draws in device pixels.
- Windows with one monitor at 100% scale: the display mode's size
  (EnumDisplaySettings). With several monitors nothing is said, because the
  order the window toolkit numbers them in is not the system's, so which one
  a screen_index names is not known here. At another scale nothing is said
  either: whether a window then gets the panel's pixels or the scaled size
  depends on the DPI awareness of the process that opens it.

Elsewhere (Wayland, no display) it answers None and nothing is claimed: a
wrong warning here would hold a launch that would have run.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import sys
from typing import Any

log = logging.getLogger(__name__)

MAX_DISPLAYS = 16


def mismatch_sentence(surface: tuple[int, int], configured: tuple[int, int]) -> str:
    """What a fullscreen run says when the surface is not the configured size.

    One sentence pair, shared by the run's refusal and the dashboard's
    warning before the launch, so the two cannot drift apart.
    """
    return (
        f"the fullscreen drawing surface is {surface[0]}x{surface[1]} pixels "
        f"but the rig config says the monitor is {configured[0]}x{configured[1]}. "
        f"Every stimulus size is computed from that number, so running would make "
        f"each one wrong by {surface[0] / configured[0]:.3g}x."
    )


def _macos_sizes(core_graphics: Any = None) -> list[tuple[int, int]]:
    """Each active display's mode in pixels, in CoreGraphics' order (pyglet's too)."""
    cg = core_graphics
    if cg is None:
        path = ctypes.util.find_library("CoreGraphics")
        if not path:
            return []
        cg = ctypes.CDLL(path)
        cg.CGGetActiveDisplayList.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        cg.CGGetActiveDisplayList.restype = ctypes.c_int32
        cg.CGDisplayCopyDisplayMode.argtypes = [ctypes.c_uint32]
        cg.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
        for name in ("CGDisplayModeGetPixelWidth", "CGDisplayModeGetPixelHeight"):
            getattr(cg, name).argtypes = [ctypes.c_void_p]
            getattr(cg, name).restype = ctypes.c_size_t
        cg.CGDisplayModeRelease.argtypes = [ctypes.c_void_p]
        cg.CGDisplayModeRelease.restype = None
    ids = (ctypes.c_uint32 * MAX_DISPLAYS)()
    count = ctypes.c_uint32(0)
    if cg.CGGetActiveDisplayList(MAX_DISPLAYS, ids, ctypes.byref(count)) != 0:
        return []
    sizes = []
    for display in ids[: count.value]:
        mode = cg.CGDisplayCopyDisplayMode(display)
        if not mode:
            return []
        try:
            sizes.append(
                (
                    int(cg.CGDisplayModeGetPixelWidth(mode)),
                    int(cg.CGDisplayModeGetPixelHeight(mode)),
                )
            )
        finally:
            cg.CGDisplayModeRelease(mode)
    return sizes


class _XRRMonitorInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_ulong),
        ("primary", ctypes.c_int),
        ("automatic", ctypes.c_int),
        ("noutput", ctypes.c_int),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("mwidth", ctypes.c_int),
        ("mheight", ctypes.c_int),
        ("outputs", ctypes.c_void_p),
    ]


def _x11_sizes() -> list[tuple[int, int]]:
    """The monitors of the X display in DISPLAY, left to right as X lists them.

    More than one monitor answers nothing: which of them a screen_index
    names is the window toolkit's order, and guessing it would be a claim.
    """
    if not os.environ.get("DISPLAY"):
        return []
    x11_path, xrandr_path = ctypes.util.find_library("X11"), ctypes.util.find_library("Xrandr")
    if not x11_path or not xrandr_path:
        return []
    x11, xrandr = ctypes.CDLL(x11_path), ctypes.CDLL(xrandr_path)
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xrandr.XRRGetMonitors.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
    ]
    xrandr.XRRGetMonitors.restype = ctypes.POINTER(_XRRMonitorInfo)
    for query in (xrandr.XRRQueryExtension, xrandr.XRRQueryVersion):
        query.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
        ]
        query.restype = ctypes.c_int
    xrandr.XRRFreeMonitors.argtypes = [ctypes.POINTER(_XRRMonitorInfo)]
    display = x11.XOpenDisplay(None)
    if not display:
        return []
    try:
        # XRRGetMonitors is RandR 1.5. Asked of an older server it is a
        # protocol error, and Xlib's answer to one is to exit the process.
        base, error, major, minor = (ctypes.c_int(0) for _ in range(4))
        if not xrandr.XRRQueryExtension(display, ctypes.byref(base), ctypes.byref(error)):
            return []
        if not xrandr.XRRQueryVersion(display, ctypes.byref(major), ctypes.byref(minor)):
            return []
        if (major.value, minor.value) < (1, 5):
            return []
        count = ctypes.c_int(0)
        monitors = xrandr.XRRGetMonitors(
            display, x11.XDefaultRootWindow(display), 1, ctypes.byref(count)
        )
        if not monitors:
            return []
        try:
            sizes = [(monitors[i].width, monitors[i].height) for i in range(count.value)]
        finally:
            xrandr.XRRFreeMonitors(monitors)
        return sizes if len(sizes) == 1 else []
    finally:
        x11.XCloseDisplay(display)


class _DevMode(ctypes.Structure):
    """DEVMODEW, as far as the fields read here; the rest is padding."""

    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", ctypes.c_ushort),
        ("dmDriverVersion", ctypes.c_ushort),
        ("dmSize", ctypes.c_ushort),
        ("dmDriverExtra", ctypes.c_ushort),
        ("dmFields", ctypes.c_ulong),
        ("dmPosition", ctypes.c_long * 2),
        ("dmDisplayOrientation", ctypes.c_ulong),
        ("dmDisplayFixedOutput", ctypes.c_ulong),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", ctypes.c_ushort),
        ("dmBitsPerPel", ctypes.c_ulong),
        ("dmPelsWidth", ctypes.c_ulong),
        ("dmPelsHeight", ctypes.c_ulong),
        ("dmDisplayFlags", ctypes.c_ulong),
        ("dmDisplayFrequency", ctypes.c_ulong),
        ("_rest", ctypes.c_ulong * 8),
    ]


SM_CXSCREEN, SM_CYSCREEN, SM_CMONITORS = 0, 1, 80
ENUM_CURRENT_SETTINGS = -1


def _windows_sizes(user32: Any = None) -> list[tuple[int, int]]:
    """The one monitor's display mode in pixels; nothing with several, or when scaled.

    Several monitors answer nothing: the window toolkit numbers them in its
    own order, so which of them a screen_index names is not known here. A
    scaled screen answers nothing either: the mode is the panel's pixels,
    but a process that is not DPI-aware draws on the scaled size, and which
    of the two the run's process is cannot be told from this one.
    """
    if user32 is None:
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined,unused-ignore]
        user32.EnumDisplaySettingsW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_ulong,
            ctypes.POINTER(_DevMode),
        ]
        user32.EnumDisplaySettingsW.restype = ctypes.c_int
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.GetDpiForSystem.restype = ctypes.c_uint
    if user32.GetSystemMetrics(SM_CMONITORS) != 1:
        return []
    mode = _DevMode()
    mode.dmSize = ctypes.sizeof(_DevMode)
    # ENUM_CURRENT_SETTINGS is a DWORD of all ones.
    if not user32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS & 0xFFFFFFFF, mode):
        return []
    size = (int(mode.dmPelsWidth), int(mode.dmPelsHeight))
    # Scaled, as a process that is not DPI-aware sees it (its screen is
    # smaller than the mode) or as an aware one does (the system's DPI).
    seen = (user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN))
    if seen != size or user32.GetDpiForSystem() != 96:
        return []
    return [size]


SEVERAL_MONITORS = (
    "This computer has several monitors, and which of them Screen index names is "
    "decided when the window opens, so Width and Height are not checked against "
    "the screen before the launch. A fullscreen run still checks them when it starts."
)


def unchecked_reason(platform: str = sys.platform, user32: Any = None) -> str | None:
    """Why no size is told where one is usually told: Windows with several monitors."""
    if platform != "win32":
        return None
    try:
        if user32 is None:
            user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined,unused-ignore]
        return SEVERAL_MONITORS if user32.GetSystemMetrics(SM_CMONITORS) > 1 else None
    except (OSError, AttributeError, ValueError):
        return None


def drawing_sizes(platform: str = sys.platform) -> list[tuple[int, int]]:
    """Each screen's drawing size in pixels, by screen index; empty when unknown."""
    try:
        if platform == "darwin":
            sizes = _macos_sizes()
        elif platform.startswith("linux"):
            sizes = _x11_sizes()
        elif platform == "win32":
            sizes = _windows_sizes()
        else:
            sizes = []
    except (OSError, AttributeError, ValueError) as e:
        # Never a reason to fail a page: the run's own check still stands.
        log.info("the screen's drawing size could not be read (%s: %s)", type(e).__name__, e)
        return []
    return [size for size in sizes if size[0] > 0 and size[1] > 0]


def display_check(
    monitor: Any, sizes: list[tuple[int, int]] | None = None
) -> dict[str, Any] | None:
    """A rig config's monitor against the screen it names, before a run.

    ``monitor`` is the config's ``monitor`` mapping as written. Returns None
    when the screen's size is not known or the config does not say enough to
    compare; else the surface, and the run's own sentence in ``problem``
    when a fullscreen run on it would be refused (None when it would not).
    """
    if not isinstance(monitor, dict):
        return None
    if sizes is None:
        sizes = drawing_sizes()
    index = monitor.get("screen_index", 0)
    width, height = monitor.get("width_px"), monitor.get("height_px")
    if (
        not isinstance(index, int)
        or isinstance(index, bool)
        or not 0 <= index < len(sizes)
        or not isinstance(width, int)
        or not isinstance(height, int)
        or isinstance(width, bool)
        or isinstance(height, bool)
        or width <= 0
        or height <= 0
    ):
        return None
    surface = sizes[index]
    wrong = monitor.get("fullscreen", True) is not False and surface != (width, height)
    return {
        "surface": list(surface),
        "configured": [width, height],
        "problem": ("The" + mismatch_sentence(surface, (width, height))[3:] if wrong else None),
    }
