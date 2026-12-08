"""What the window was, for session.json's ``display`` block.

A run's stimuli are only as described as the display that showed them: the
rate it refreshed at, the ramp it drew through, whether it had the screen to
itself. The builder assembles this once, after the window is open and its
frame period measured and before the first trial (session/builder.py), from
what the display backend reports about itself (``describe()``) and what the
operating system can be asked.

Every state here is one of "on", "off" or "unknown", with ``how`` saying
where it came from. Nothing is assumed off because it could not be read.

A rig may name states it will not run in (``display.refuse``); the default
is none, and then everything here is recorded and nothing is refused.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import sys
from collections.abc import Iterable, Mapping
from typing import Any

log = logging.getLogger(__name__)

ON, OFF, UNKNOWN = "on", "off", "unknown"

# The states a rig may refuse (config.models DisplayConfig.refuse).
WINDOWED = "windowed"
COMPOSITOR = "compositor"
VARIABLE_REFRESH = "variable_refresh"
REFUSABLE = (WINDOWED, COMPOSITOR, VARIABLE_REFRESH)


def _state(state: str, how: str) -> dict[str, str]:
    return {"state": state, "how": how}


def _x11_compositor(screen_index: int) -> dict[str, str]:
    """Whether an X11 compositing manager owns ``_NET_WM_CM_Sn`` (the
    selection EWMH has one take), asked of the X server itself."""
    name = ctypes.util.find_library("X11")
    if name is None:
        return _state(UNKNOWN, "libX11 was not found")
    x11 = ctypes.CDLL(name)
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XInternAtom.restype = ctypes.c_ulong
    x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x11.XGetSelectionOwner.restype = ctypes.c_ulong
    x11.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    connection = x11.XOpenDisplay(None)
    if not connection:
        return _state(UNKNOWN, "the X display could not be opened")
    try:
        selection = f"_NET_WM_CM_S{screen_index}"
        atom = x11.XInternAtom(connection, selection.encode(), False)
        owner = x11.XGetSelectionOwner(connection, atom)
    finally:
        x11.XCloseDisplay(connection)
    return _state(
        ON if owner else OFF, f"the X selection {selection} has {'an' if owner else 'no'} owner"
    )


def _dwm_compositor() -> dict[str, str]:
    """Ask the Windows Desktop Window Manager whether it is compositing."""
    # ctypes.windll exists only on Windows. The check is on sys.platform itself
    # so the type checker reads the call on Windows and skips it elsewhere.
    if sys.platform != "win32":
        return _state(UNKNOWN, "DwmIsCompositionEnabled is only on Windows")
    enabled = ctypes.c_int(0)
    result = ctypes.windll.dwmapi.DwmIsCompositionEnabled(ctypes.byref(enabled))
    if result != 0:
        return _state(UNKNOWN, f"DwmIsCompositionEnabled failed (HRESULT {result:#x})")
    return _state(ON if enabled.value else OFF, "DwmIsCompositionEnabled")


def compositor(screen_index: int = 0, *, platform: str | None = None) -> dict[str, str]:
    """Whether a desktop compositor stands between the window and the panel.

    A compositor redraws the window's frames into its own, on its own
    schedule, so a flip can reach the screen a refresh late. Whether a
    fullscreen window bypasses one that is running is the compositor's
    decision and is not reported anywhere, so "on" means one is running.
    """
    platform = sys.platform if platform is None else platform
    try:
        if platform == "darwin":
            return _state(ON, "macOS always composites (Quartz Compositor)")
        if platform.startswith("win"):
            return _dwm_compositor()
        if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
            return _state(ON, "a Wayland session: the compositor is the display server")
        if os.environ.get("DISPLAY"):
            return _x11_compositor(screen_index)
        return _state(UNKNOWN, "no X or Wayland display in the environment")
    except Exception as e:  # a probe must never stop a session
        log.debug("the compositor could not be asked about", exc_info=True)
        return _state(UNKNOWN, f"the query failed: {type(e).__name__}: {e}")


def variable_refresh(declared: str | None) -> dict[str, str]:
    """Whether the panel's refresh follows the frames (G-Sync, FreeSync).

    No portable query says, so it is what the rig file declares
    (``display.variable_refresh``) or unknown.
    """
    if declared is None:
        return _state(UNKNOWN, "not declared in the rig (display.variable_refresh)")
    return _state(declared, "declared in the rig (display.variable_refresh)")


def refresh_record(timing: dict[str, Any] | None) -> dict[str, Any] | None:
    """The measured rate and its spread, from ``display_timing`` (which
    stays where it was for readers that know it)."""
    if not timing:
        return None
    measured = timing.get("measured") or {}
    return {
        "rate_hz": timing.get("refresh_rate_hz"),
        "source": timing.get("source"),
        "sd_s": measured.get("sd_s"),
        "min_s": measured.get("min_s"),
        "max_s": measured.get("max_s"),
        "n_intervals": measured.get("n_intervals"),
        "n_missed_refreshes": measured.get("n_missed_refreshes"),
        # Never a panel onset: the clock was read when flip() returned.
        "time_base": measured.get("time_base"),
    }


def describe_display(
    display: Any,
    *,
    screen_index: int = 0,
    timing: dict[str, Any] | None = None,
    declared_variable_refresh: str | None = None,
) -> dict[str, Any]:
    """session.json's ``display`` block, less the gamma the builder adds.

    ``display.describe()`` gives what the backend knows of its own window
    (backend, fullscreen, framebuffer, GL renderer, bits per channel).
    ``window`` is True for a real one, False only when the backend itself
    says it has none (the simulated display), and None when that is not
    known: a display with no ``describe``, or one whose ``describe`` raised.
    Not knowing is recorded under ``not_read`` and never stops a launch by
    itself; it is not read as "no window".
    """
    facts: dict[str, Any] = {
        "backend": type(display).__name__,
        "window": None,
        "fullscreen": None,
        "framebuffer": None,
        "gl": None,
        "bits_per_channel": None,
    }
    describe = getattr(display, "describe", None)
    if not callable(describe):
        facts["not_read"] = "this display backend has no describe()"
    else:
        try:
            described = describe()
            if not isinstance(described, Mapping):
                raise TypeError(f"describe() returned {type(described).__name__}, not a mapping")
            facts.update(described)
        except Exception as e:  # a probe for the record must not stop a session
            log.warning("the display could not describe itself", exc_info=True)
            facts["not_read"] = f"describe() failed: {type(e).__name__}: {e}"
    if facts.get("window") is not True and facts.get("window") is not False:
        facts["window"] = None
    record: dict[str, Any] = {**facts, "refresh": refresh_record(timing)}
    if facts["window"] is False:
        record["compositor"] = _state(OFF, "no window: nothing is drawn to a screen")
    else:
        record["compositor"] = compositor(screen_index)
    record["variable_refresh"] = variable_refresh(declared_variable_refresh)
    return record


def refusals(record: Mapping[str, Any], refuse: Iterable[str]) -> list[str]:
    """Why this display may not run a session, one sentence per state the rig
    refuses (``display.refuse``); empty when it may.

    A refused state must be known to be off: one that could not be read is
    refused too, since the rig asked not to run in it. Only a display that
    is known to have no window (``window`` is False: the simulated one) is
    exempt. One whose window is unknown is treated as a real, unverified
    display and refused on every state it cannot show to be off.
    """
    if record.get("window") is False:
        return []
    out: list[str] = []
    for name in refuse:
        if name == WINDOWED:
            fullscreen = record.get("fullscreen")
            if fullscreen is True:
                continue
            verb = "is not fullscreen" if fullscreen is False else "could not be shown fullscreen"
            why = f": {record['not_read']}" if record.get("not_read") else ""
            out.append(f"the window {verb}{why} (display.refuse names 'windowed')")
            continue
        state = record.get(name)
        if not isinstance(state, Mapping) or state.get("state") not in (ON, OFF, UNKNOWN):
            state = _state(UNKNOWN, "not recorded")
        if state["state"] == OFF:
            continue
        what = "a desktop compositor" if name == COMPOSITOR else "variable refresh"
        verb = "is on" if state["state"] == ON else "could not be shown to be off"
        out.append(f"{what} {verb}: {state.get('how')} (display.refuse names {name!r})")
    return out
