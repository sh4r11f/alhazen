"""The TRACKPixx3's side of the live monitor's Camera setup.

What the Camera setup panel can show and do on a TRACKPixx3 beyond the three
numeric settings it always had (iris size, IR intensity, black threshold;
viewpixx.py), as capabilities (camera_setup.py)::

    place            what stands there
    ---------------  ---------------------------------------------------------
    Eye              the eye alhazen records and whether it is monocular: a
                     readout. The device tracks both sensor channels either
                     way; nothing here switches one off.
    Tracking         Pupil + CR, the mode alhazen runs. CR only is listed and
                     greyed: eyes_detected() and target acceptance go by the
                     pupil, so a mode switch alone would misjudge its data.
    Pupil fit        nothing: libdpx has no fit selector.
    CR threshold     nothing: libdpx has no CR threshold.
    Size             the iris size (viewpixx.py); the fitted pupil's semi-axes
                     travel with each frame's eye markers.
    Search limits    one rectangle per eye, and whether the limits are on.
    Advanced         species and calibration eyes, as readouts.

Search limits have three separate facts: each eye's rectangle
(``TPxGetSearchLimits``), whether a rectangle is set at all, and whether the
device is applying them (``TPxIsSearchLimitsEnabled``, declared in libtpx.h
and not wrapped by the pypixxlib versions examined). The third is read only
on a rig that opted in to bench verification, through the export of the
library pypixxlib loaded; anywhere else it is unknown, and an unknown box is
never shown as in use.

UNVERIFIED ON HARDWARE, and therefore offered only with
``eyetracker.camera_bench_actions: true`` and reported as "sent, not
verified" even when the device reads back what was asked:

- ``TPxSetSearchLimits(left, right)`` with each rectangle as
  ``[x1, y1, x2, y2]`` in camera px, the shape ``TPxGetSearchLimits`` returns;
- ``TPxEnableSearchLimits()`` / ``TPxDisableSearchLimits()`` /
  ``TPxIsSearchLimitsEnabled()`` taking no argument;
- ``TPxTrackingMode(0, 0)`` and ``TPxSpecies(0, 0)`` as reads returning an
  unsigned byte. An older wrapper returns None: that is "unknown", never
  mode 0.

Nothing here sets the species or the tracking mode.
"""

from __future__ import annotations

import ctypes
import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from typing import Any

from alhazen.devices.eyetracker.camera_setup import (
    ALL_PHASES,
    NOT_VERIFIED,
    SETUP_ONLY,
    CameraContext,
    CameraOutcome,
    CameraRequest,
    Capability,
    Choice,
    rejected,
)
from alhazen.devices.eyetracker.eye_naming import camera_eye_of, eye_words, shown_eye_of
from alhazen.devices.vpixx import dpx_fault
from alhazen.errors import TrackerError

log = logging.getLogger(__name__)

SIDES = ("left", "right")
NO_RECTANGLE = [0, 0, 0, 0]

# TPxTrackingMode's values. ASSUMED from the SDK's naming, read only on a
# bench rig and never written: any other reply is shown as unknown.
TRACKING_MODES = {0: "pupil_cr", 1: "cr_only"}
SPECIES_MODES = {0: "human", 1: "nhp"}

CR_ONLY_REASON = "CR only is not enabled: it needs mode-specific tests on a head-fixed NHP rig"
UNAVAILABLE = {
    "pupil_fit": "No pupil fit selector in this SDK",
    "cr_threshold": "No CR threshold in this SDK",
    "overlay": "Landmarks are drawn on this page; the device has no overlay to switch",
}
NO_SETTER = "No search-limit setter in this SDK"
NO_SWITCH = "No search-limit switch in this SDK"
BENCH_NOTE = "bench check: compare with the camera image before relying on it"


def _rectangle(values: list[int], enabled: bool | None) -> dict[str, Any]:
    left, top, right, bottom = values
    return {
        "left": left,
        "top": top,
        "right": right,
        "bottom": bottom,
        "set": any(values),
        # In use only when the device says so and the rectangle is one.
        "enabled": (enabled and any(values)) if enabled is not None else None,
    }


class TrackPixxCamera:
    """Reads and writes the camera-setup registers of one TRACKPixx3.

    ``libdpx`` is pypixxlib's ``_libdpx`` module; ``locked(doing)`` is the
    tracker's device lock (``ViewPixxTracker._locked``); ``vendor_function``
    looks a libdpx function up by name, wrapper first and DLL export second
    (``ViewPixxTracker._vendor_function``).
    """

    def __init__(
        self,
        libdpx: Any,
        *,
        locked: Callable[[str], AbstractContextManager[None]],
        vendor_function: Callable[[str, list[Any], Any], Callable[..., Any]],
        eye: str,
        monocular: bool,
        camera_left_is: str | None,
        species: str | None,
        image_step: Callable[[], int | None] = lambda: None,
    ) -> None:
        self._libdpx = libdpx
        self._locked = locked
        self._vendor_function = vendor_function
        self._eye = eye
        self._monocular = monocular
        self._camera_left_is = camera_left_is
        self._species = species
        # How many camera px one px of the streamed image is; None before a
        # frame was read, and the page then draws no box on the image.
        self._image_step = image_step
        # Reads that failed, warned about once each.
        self._warned: set[str] = set()

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def _warn_once(self, call: str, why: object) -> None:
        if call not in self._warned:
            self._warned.add(call)
            log.warning("TRACKPixx3 %s could not be read (%s): shown as unknown", call, why)

    def _limits(self) -> dict[str, list[int]] | None:
        """Each camera side's rectangle, or None when they cannot be read.
        Called with the device lock held."""
        read = getattr(self._libdpx, "TPxGetSearchLimits", None)
        if read is None:
            return None
        try:
            left, right = read()
            limits = {"left": [int(v) for v in left], "right": [int(v) for v in right]}
            fault = dpx_fault(self._libdpx)
        except Exception as e:  # noqa: BLE001 - a readout, never a failure
            self._warn_once("TPxGetSearchLimits", e)
            return None
        if fault is not None or any(len(rect) != 4 for rect in limits.values()):
            self._warn_once("TPxGetSearchLimits", fault or "not two rectangles of four")
            return None
        return limits

    def _enabled(self, bench: bool) -> bool | None:
        """Whether the device applies its search limits: True or False only
        when the library says exactly 1 or 0 on a bench rig, else None."""
        if not bench:
            return None
        reply = self._byte("TPxIsSearchLimitsEnabled", [], ctypes.c_int)
        return {0: False, 1: True}.get(reply) if reply is not None else None

    def _byte(self, name: str, args: list[int], restype: Any) -> int | None:
        """One small register read by name; None for a missing function, a
        fault, or a reply that is not a whole number (an older wrapper's
        None). Called with the device lock held."""
        try:
            function = self._vendor_function(name, [ctypes.c_ubyte] * len(args), restype)
            reply = function(*args)
            fault = dpx_fault(self._libdpx)
        except Exception as e:  # noqa: BLE001 - a readout, never a failure
            self._warn_once(name, e)
            return None
        if fault is not None:
            self._warn_once(name, fault)
            return None
        if isinstance(reply, bool) or not isinstance(reply, int):
            self._warn_once(name, f"it returned {reply!r}, not a number")
            return None
        return reply

    def _has(self, name: str, *, wrapped_only: bool = False) -> bool:
        if callable(getattr(self._libdpx, name, None)):
            return True
        if wrapped_only:
            return False
        try:
            self._vendor_function(name, [], None)
        except TrackerError:
            return False
        return True

    # ------------------------------------------------------------------
    # Capabilities
    # ------------------------------------------------------------------

    def capabilities(self, context: CameraContext) -> list[Capability]:
        """What the Camera setup shows for this device now. Reads only."""
        bench = context.bench
        with self._locked("reading the camera setup"):
            limits = self._limits()
            enabled = self._enabled(bench) if limits is not None else None
            mode = self._byte("TPxTrackingMode", [0, 0], ctypes.c_ubyte) if bench else None
            species = self._byte("TPxSpecies", [0, 0], ctypes.c_ubyte) if bench else None
        return [
            self._eye_readout(),
            self._tracking(mode),
            *self._search_limits(limits, enabled, bench),
            *self._advanced(species),
        ]

    def _eye_readout(self) -> Capability:
        words = eye_words(self._eye, self._camera_left_is)
        how = "monocular" if self._monocular else "both channels tracked"
        return Capability(
            name="recorded_eye",
            slot="eye",
            label="Recorded eye",
            kind="measurement",
            value=f"{words} ({how})",
            evidence="requested",
        )

    def _tracking(self, mode: int | None) -> Capability:
        return Capability(
            name="tracking_mode",
            slot="tracking_mode",
            label="Tracking",
            kind="choice",
            choices=(
                Choice("pupil_cr", "Pupil + CR"),
                Choice("cr_only", "CR only", CR_ONLY_REASON),
            ),
            # Not read is not known: alhazen never sets the mode, so the
            # device's default is all it could otherwise claim.
            value=TRACKING_MODES.get(mode) if mode is not None else None,
            evidence="read back" if mode in TRACKING_MODES else "unknown",
            phases=SETUP_ONLY,
            disabled_reason=CR_ONLY_REASON,
        )

    def _search_limits(
        self, limits: dict[str, list[int]] | None, enabled: bool | None, bench: bool
    ) -> Iterator[Capability]:
        can_set = self._has("TPxSetSearchLimits", wrapped_only=True)
        can_switch = self._has("TPxEnableSearchLimits") and self._has("TPxDisableSearchLimits")
        for side in SIDES:
            shown = shown_eye_of(side, self._camera_left_is)
            box = Capability(
                name=f"search_limits_{shown}",
                slot="search_limits",
                label=f"{eye_words(shown, self._camera_left_is).capitalize()} eye box",
                kind="rectangle",
                scope="eye",
                eye=shown,
                unit="camera px",
                value=_rectangle(limits[side], enabled) if limits is not None else None,
                evidence="read back" if limits is not None else "unknown",
                phases=SETUP_ONLY,
                extra={"image_step": self._image_step()},
            )
            if limits is None:
                box = box.disabled("Search limits could not be read")
            elif not can_set:
                box = box.disabled(NO_SETTER)
            elif not bench:
                box = box.disabled(NOT_VERIFIED)
            yield box
        switch = Capability(
            name="search_limits_enabled",
            slot="search_limits",
            label="Search boxes",
            kind="choice",
            choices=(Choice("on", "On"), Choice("off", "Off")),
            value=None if enabled is None else ("on" if enabled else "off"),
            evidence="read back" if enabled is not None else "unknown",
            phases=SETUP_ONLY,
        )
        if not can_switch:
            switch = switch.disabled(NO_SWITCH)
        elif not bench:
            switch = switch.disabled(NOT_VERIFIED)
        yield switch

    def _advanced(self, species: int | None) -> Iterator[Capability]:
        read = SPECIES_MODES.get(species) if species is not None else None
        asked = self._species
        if read is not None:
            value, evidence = read, "read back"
        elif asked is not None:
            value, evidence = f"{asked} (rig config)", "requested"
        else:
            value, evidence = None, "unknown"
        yield Capability(
            name="species",
            slot="advanced",
            label="Species",
            kind="measurement",
            value=value,
            evidence=evidence,  # type: ignore[arg-type]
        )
        eyes = "one eye" if self._monocular else "both eyes"
        yield Capability(
            name="calibration_eyes",
            slot="advanced",
            label="Calibration eyes",
            kind="measurement",
            value=f"{eyes} ({eye_words(self._eye, self._camera_left_is)} recorded)",
            evidence="requested",
            phases=ALL_PHASES,
        )

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def act(self, request: CameraRequest) -> CameraOutcome:
        """Perform one named action once, and read the device afterwards."""
        if request.action == "search_limits_enabled":
            return self._switch(request.value == "on")
        for side in SIDES:
            if request.action == f"search_limits_{shown_eye_of(side, self._camera_left_is)}":
                return self._set_rectangle(side, request.value)
        return rejected("the TRACKPixx3 has no such camera action")

    def _set_rectangle(self, side: str, value: Any) -> CameraOutcome:
        """Write one camera side's rectangle, the other side as the device
        holds it now; None clears this side only."""
        wanted = (
            list(NO_RECTANGLE)
            if value is None
            else [value["left"], value["top"], value["right"], value["bottom"]]
        )
        assert side == camera_eye_of(shown_eye_of(side, self._camera_left_is), self._camera_left_is)
        with self._locked("setting the search limits"):
            before = self._limits()
            if before is None:
                # Writing both sides without knowing the other would change
                # the other eye.
                return rejected("the search limits could not be read first")
            after = dict(before)
            after[side] = wanted
            self._libdpx.TPxSetSearchLimits(after["left"], after["right"])
            self._libdpx.DPxUpdateRegCache()
            fault = dpx_fault(self._libdpx)
            held = self._limits() if fault is None else None
            enabled = self._enabled(True)
        if fault is not None:
            return CameraOutcome("unverified", f"the device reported {fault}")
        if held is None:
            return CameraOutcome("unverified", "the search limits could not be read back")
        other = "right" if side == "left" else "left"
        observed = _rectangle(held[side], enabled)
        if held[other] != before[other]:
            return CameraOutcome(
                "unverified", "the other eye's box changed too: check both", observed
            )
        if held[side] != wanted:
            return CameraOutcome("unverified", f"the device holds {held[side]}", observed)
        return CameraOutcome("unverified", f"read back {held[side]}; {BENCH_NOTE}", observed)

    def _switch(self, on: bool) -> CameraOutcome:
        name = "TPxEnableSearchLimits" if on else "TPxDisableSearchLimits"
        with self._locked("switching the search limits"):
            self._vendor_function(name, [], None)()
            self._libdpx.DPxUpdateRegCache()
            fault = dpx_fault(self._libdpx)
            enabled = self._enabled(True) if fault is None else None
        if fault is not None:
            return CameraOutcome("unverified", f"the device reported {fault}")
        if enabled is None:
            return CameraOutcome("unverified", "the device does not say whether they are on")
        observed = "on" if enabled else "off"
        if enabled != on:
            return CameraOutcome("unverified", f"the device says {observed}", observed)
        return CameraOutcome("unverified", f"read back {observed}; {BENCH_NOTE}", observed)
