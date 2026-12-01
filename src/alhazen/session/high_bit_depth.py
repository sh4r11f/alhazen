"""Setting up, and undoing, a rig's high-bit-depth video mode for a session.

Only a rig that names ``display.high_bit_depth`` reaches this module. The
steps, in the order they have to happen on an open window:

1. The gamma file. A correction applied through the graphics card's ramp
   bends the bytes that spell the 16-bit value, so it cannot be applied. A
   rig with a gamma file is refused unless it says ``gamma: identity``, and
   then the file is recorded as found and not applied.
2. The window. It was opened as VPixx's examples open theirs (useFBO=True,
   depthBits=16) and PsychoPy must report that the framebuffer object
   exists (display/psychopy_backend.py).
3. The identity ramp, set whatever the window opened with.
4. The device's video mode: the mode found is read, the rollback armed, the
   new mode written and read back (devices/vpixx.py).
5. The shader. By default ``pypixxlib.shaders.setUpShaderAndWindow(device,
   window)`` with pypixxlib's own device object, as VPixx's M16 and C48
   examples call it; or the adapter the rig names.

Steps 4 and 5 run on the session's one VPixx link, under its lock, and the
DATAPixx3 is selected again after each. Any step that fails stops the launch
with what failed. There is no fallback to the ordinary window: a session
that asked for 16 bits and silently got 8 would be recorded with contrasts
it did not show.

Each step registers its own undoing with the display before it changes
anything, so the window's close writes the device's mode back, on a clean
end and on a failed build alike.

What this cannot establish is listed in the record (``shader.not_established``)
rather than assumed: pypixxlib's shaders.py is not published with VPixx's
documentation, so what the set-up call does to the window and the device,
and how it would be undone, are not known here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alhazen.config.gamma import _as_list, find_gamma
from alhazen.config.models import HighBitDepthConfig
from alhazen.devices.vpixx import PanelVideoMode, load_libdpx, pypixxlib_missing_message
from alhazen.display.bit_depth import (
    MODE_BITS,
    VENDOR_SHADER,
    OutputPrecision,
    requested_record,
    resolve_entry,
)
from alhazen.errors import ConfigError, DisplayError

log = logging.getLogger(__name__)

IDENTITY_RAMP = "identity"

# The module pypixxlib keeps its VIEWPixx device classes in; the default
# shader set-up is handed an instance of the one display.high_bit_depth.device
# names.
VENDOR_DEVICE_MODULE = "pypixxlib.viewpixx"


def _not_established(vendor: bool, entry: str) -> list[str]:
    """What the set-up could not establish, for the record."""
    call = (
        "what setUpShaderAndWindow does to the window and to the device: pypixxlib's "
        "shaders.py is not published with VPixx's documentation. It is run under the VPixx "
        "link's lock with the display selected, and the DATAPixx3 is selected again after it"
        if vendor
        else f"what the rig's adapter {entry} does to the window and to the device. It is run "
        "under the VPixx link's lock with the display selected, and the DATAPixx3 is selected "
        "again after it"
    )
    unknown = [
        call,
        "that the shader draws the mode's byte layout: nothing reads the frame back",
        "how the shader is removed: VPixx documents no teardown. The window is closed and "
        "the device's video mode is written back",
        "that a stimulus reaches the shader with more than 8 bits: the offscreen framebuffer "
        "is float, but an image or texture drawn into it has the depth it was loaded with",
    ]
    if vendor:
        unknown.append(
            "that a repeated DPxOpen is harmless: pypixxlib's device constructor calls DPxOpen. "
            "It is run only when alhazen's own DPxOpen has not already opened the device for "
            "another holder, as for the TRACKPixx3"
        )
    return unknown


def require_real_window(config: HighBitDepthConfig, backend: str) -> None:
    """Refuse a high-bit-depth mode on a display that has no panel."""
    if backend != "psychopy":
        raise ConfigError(
            f"display.high_bit_depth asks for {config.mode}, which needs a VIEWPixx behind a "
            f"PsychoPy window; this rig's display backend is {backend!r}. Remove "
            "display.high_bit_depth or run on the rig: the mode is not simulated."
        )


def _withheld_gamma(
    display: Any, config: HighBitDepthConfig, beside: tuple[Path | str | None, ...]
) -> dict[str, Any]:
    """session.json's ``display.gamma`` under a high-bit-depth mode: never
    applied, and the file named when there is one."""
    stored = find_gamma(*beside)
    record: dict[str, Any] = {
        "applied": False,
        "source": None,
        "file": None,
        "sha256": None,
        "exponent": None,
        "per_gun": False,
        "inherited": _as_list(getattr(display, "inherited_gamma", None)),
        "ramp": IDENTITY_RAMP,
    }
    if stored is None:
        return record
    if config.gamma != "identity":
        raise ConfigError(
            f"this rig has a gamma file ({stored.path.name}) and asks for the {config.mode} "
            "video mode. A gamma applied through the graphics card's ramp scrambles the bytes "
            f"that carry {config.mode}'s 16-bit value, so the two cannot both be honoured. "
            "Either remove display.high_bit_depth, or set display.high_bit_depth.gamma: "
            "identity to run on the identity ramp with the file not applied (the shader or "
            "the task must then linearise)."
        )
    values = stored.exponents
    log.warning(
        "%s is not applied: the %s video mode runs on the identity ramp "
        "(display.high_bit_depth.gamma: identity)",
        stored.path.name,
        config.mode,
    )
    record.update(
        file=stored.path.name,
        sha256=stored.sha256,
        withheld={
            "exponent": _as_list(values),
            "per_gun": not isinstance(values, float),
            "fit": dict(stored.fit),
            "why": f"the {config.mode} video mode needs the identity ramp",
        },
    )
    return record


def enter_high_bit_depth(
    display: Any,
    config: HighBitDepthConfig,
    *beside: Path | str | None,
    load_lib: Callable[[], Any] = load_libdpx,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Set the mode up on an open display. Returns session.json's
    ``display.gamma`` and ``display.bit_depth``.

    Raises ConfigError or DisplayError naming the step that failed; what was
    already done is undone when the caller closes the display.
    """
    mode = config.mode
    gamma_record = _withheld_gamma(display, config, beside)

    # Resolved before anything is changed: a mistyped entry, or a pypixxlib
    # without the shader module, is the cheapest failure to find.
    vendor = config.shader is None
    entry = config.shader or VENDOR_SHADER
    try:
        install = resolve_entry(entry, "display.high_bit_depth.shader")
        device_class = (
            resolve_entry(
                f"{VENDOR_DEVICE_MODULE}:{config.device}", "display.high_bit_depth.device"
            )
            if vendor
            else None
        )
    except DisplayError as error:
        if vendor:
            raise DisplayError(
                f"{error}. VPixx's shader set-up for {mode} needs pypixxlib's shaders module "
                f"and its {config.device} class. " + pypixxlib_missing_message()
            ) from error
        raise
    remove = (
        resolve_entry(config.shader_teardown, "display.high_bit_depth.shader_teardown")
        if config.shader_teardown is not None
        else None
    )

    window_record = getattr(display, "high_bit_depth_window", None)
    if not isinstance(window_record, dict) or window_record.get("use_fbo") is not True:
        raise DisplayError(
            f"the {mode} video mode needs a window opened with an offscreen framebuffer "
            "(useFBO=True, depthBits=16), and this display did not report one. The session "
            "does not fall back to the ordinary 8-bit window."
        )

    try:
        display.set_gamma(1.0)
    except Exception as error:
        raise DisplayError(
            f"the identity gamma ramp the {mode} video mode needs could not be set: {error}"
        ) from error

    try:
        lib = load_lib()
    except ImportError as error:
        raise DisplayError(
            f"the {mode} video mode needs pypixxlib, which did not import ({error}). "
            + pypixxlib_missing_message()
        ) from error
    panel = PanelVideoMode(lib, config.device, device_class)
    # Registered before the mode is touched: restore() does nothing to a
    # device nothing was written to, and writes the mode found back from
    # the moment the first write is attempted.
    display.add_closer(f"put the {config.device} back in its video mode", panel.restore)
    try:
        video_mode = panel.enter(mode)
    except Exception as error:
        raise DisplayError(
            f"the {mode} video mode could not be set on the {config.device}: {error}. "
            "The session does not fall back to the ordinary 8-bit window."
        ) from error

    window = display.window
    if remove is not None:
        # Before the set-up call, so a set-up that failed half-way is undone
        # too.
        display.add_closer(f"remove the {mode} shader", lambda: remove(window))

    def set_up(vendor_device: Any) -> None:
        if vendor:
            install(vendor_device, window)
        else:
            install(window, mode)

    try:
        panel.with_display_selected(f"setting up the {mode} shader ({entry})", set_up)
    except Exception as error:
        raise DisplayError(
            f"the {mode} shader ({entry}) could not be set up on the window: "
            f"{type(error).__name__}: {error}. The session does not fall back to the ordinary "
            "8-bit window."
        ) from error

    record = requested_record(
        mode,
        device=config.device,
        video_mode=video_mode,
        shader={
            "state": "called",
            "entry": entry,
            "vendor_default": vendor,
            "call": (
                f"setUpShaderAndWindow({config.device}(), window)"
                if vendor
                else "function(window, mode)"
            ),
            "how": (
                "the set-up function returned without an error and left no libdpx fault. "
                "That is all that is known: see not_established"
            ),
            "host_reselected": panel.host_reselect_error is None,
            "host_reselect_error": panel.host_reselect_error,
            "not_established": _not_established(vendor, entry),
        },
        window=window_record,
        gamma_ramp=IDENTITY_RAMP,
    )
    display.precision = OutputPrecision(
        MODE_BITS[mode], f"{mode} read back from the {config.device} (encoded bits)"
    )
    log.info(
        "high bit depth: %s on the %s, video mode %s, shader %s called, %d encoded bits; the "
        "precision of the light is not established by this (docs/rigs.md)",
        mode,
        config.device,
        video_mode["state"],
        entry,
        record["encoded_bits"],
    )
    return gamma_record, record
