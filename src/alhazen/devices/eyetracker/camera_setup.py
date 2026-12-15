"""What a tracker's camera setup offers, described the same way for every tracker.

The live monitor's Camera setup panel shows one set of controls in one order
whichever tracker the rig has (docs/live_monitor.md, "Camera setup"). This
module is the vocabulary both sides share::

    tracker.camera_capabilities(context) ──▶ [Capability, ...]
            what it can do now, each with its value, where the value came
            from (``evidence``) and, when it cannot be used, why

    tracker.camera_action(CameraRequest) ──▶ CameraOutcome
            one named action, and what is known about it afterwards

Nothing here talks to a device. A backend builds capabilities from what its
SDK really offers; ``slots`` then lays them out in the panel's fixed order and
fills every place the backend left empty with a greyed entry and its reason,
so a control is in the same place on every rig.

Two distinctions the panel depends on are fields here, never inferred:

- ``effect``: a ``"tracking"`` change alters what the device measures, so the
  fit made before it is stale; a ``"display"`` change alters only the
  operator's picture and invalidates nothing.
- ``evidence``: whether a value was read back from the device, is only what
  was last requested, was measured from the image, is shown on the tracker's
  own host and nowhere else, or is unknown. A missing or contradictory reply
  is ``"unknown"``, never a default.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, get_args

from alhazen.errors import TrackerError

Kind = Literal["number", "choice", "action", "measurement", "rectangle"]
Effect = Literal["tracking", "display"]
Scope = Literal["device", "eye", "view"]
Evidence = Literal["read back", "requested", "measured", "host only", "unknown"]
# What is known about a request once it was handled. "confirmed": the device
# was read afterwards and holds it. "unverified": it was sent and nothing can
# confirm it. "rejected": nothing was sent. "timed out": it was sent and the
# reply never came, so the device's state is unknown.
Status = Literal["confirmed", "unverified", "rejected", "timed out"]
STATUSES: tuple[str, ...] = get_args(Status)

# The phases a capability can be used in. "setup" is the camera setup itself
# (paused, or a tracker's own setup screen with no target up); the other three
# are a running procedure. There is no trial phase: nothing is written to a
# tracker during a trial.
SETUP = "setup"
PHASES = ("setup", "calibration", "validation", "drift")
ALL_PHASES = frozenset(PHASES)
SETUP_ONLY = frozenset({SETUP})
# What the panel is told while trials run. Not a phase any capability allows:
# every control is then locked, and no request names it.
TRIALS = "trials"
TRIALS_REASON = "Locked while trials run"

# The short reasons the panel greys a control with.
NOT_VERIFIED = "Not verified on this rig"
LOCKED_BY_MOUNT = "Locked by this mount"
CHANGE_IN_SETUP = "Change in camera setup"
NOT_OFFERED = "Not offered by this tracker"

# The panel's places, in order. Every tracker's panel has all of them.
SLOTS: tuple[tuple[str, str], ...] = (
    ("eye", "Eye"),
    ("tracking_mode", "Tracking"),
    ("pupil_fit", "Pupil fit"),
    ("illuminator", "Illuminator"),
    ("pupil_threshold", "Pupil threshold"),
    ("cr_threshold", "CR threshold"),
    ("size", "Size"),
    ("search_limits", "Search limits"),
    ("overlay", "Overlay"),
    ("advanced", "Advanced"),
)
SLOT_NAMES = frozenset(name for name, _ in SLOTS)

# The longest action name and the most a rectangle or geometry value may hold,
# so a request is bounded before it is queued (live_monitor/runtime.py).
MAX_NAME_CHARS = 48
EYES = ("left", "right", "both")


# Every action a page may name. The server passes on a request only for one
# of these (live_monitor/runtime.py), so nothing that reaches a tracker's
# owner is a free-form command or a keystroke; the session then holds it to
# what the tracker declares right now.
NUMERIC_SETTINGS = ("iris_size_px", "led_intensity", "pupil_threshold")
TRACKPIXX_ACTIONS = (
    "search_limits_left",
    "search_limits_right",
    "search_limits_enabled",
    "tracking_mode",
)
EYELINK_ACTIONS = (
    "image_request",
    "view_next",
    "view_previous",
    "eye_select",
    "tracking_mode_toggle",
    "pupil_fit_toggle",
    "illuminator_cycle",
    "pupil_threshold_auto",
    "pupil_threshold_up",
    "pupil_threshold_down",
    "cr_threshold_up",
    "cr_threshold_down",
    "search_limits_toggle",
    "search_limits_move_left",
    "search_limits_move_right",
    "search_limits_move_up",
    "search_limits_move_down",
    "search_limits_narrower",
    "search_limits_wider",
    "search_limits_taller",
    "search_limits_shorter",
    "pointer_click",
    "overlay_crosshairs",
    "overlay_threshold_colors",
    "sample_rate_cycle",
    "eye_lock_toggle",
)
ACTION_NAMES = frozenset((*NUMERIC_SETTINGS, *TRACKPIXX_ACTIONS, *EYELINK_ACTIONS))


class CameraActionTimeout(TrackerError):
    """A camera action was sent and its reply never came."""


@dataclass(frozen=True)
class Choice:
    """One value of a choice capability; ``disabled_reason`` greys just it."""

    value: str
    label: str
    disabled_reason: str | None = None

    def as_state(self) -> dict[str, Any]:
        state: dict[str, Any] = {"value": self.value, "label": self.label}
        if self.disabled_reason is not None:
            state["disabled_reason"] = self.disabled_reason
        return state


@dataclass(frozen=True)
class Capability:
    """One thing the camera setup can show or do.

    ``name`` is what a request names; ``slot`` is its place on the panel.
    ``value`` is a number, a choice's value, a readout's text, or a rectangle
    as ``{"left", "top", "right", "bottom"}`` in camera px with ``"enabled"``
    True, False or None (not known) — a box is drawn as in use only when
    ``enabled`` is True.
    """

    name: str
    slot: str
    label: str
    kind: Kind
    effect: Effect = "tracking"
    scope: Scope = "device"
    unit: str = ""
    # The eye a per-eye capability belongs to; None for a device-wide one.
    eye: str | None = None
    choices: tuple[Choice, ...] = ()
    bounds: tuple[int, int] | None = None
    step: int = 1
    phases: frozenset[str] = SETUP_ONLY
    value: Any = None
    evidence: Evidence = "unknown"
    disabled_reason: str | None = None
    # Legacy numeric settings keep their own request shape (``setting``).
    setting: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.slot not in SLOT_NAMES:
            raise ValueError(f"capability {self.name!r} names no panel place: {self.slot!r}")
        if not self.phases <= ALL_PHASES:
            raise ValueError(f"capability {self.name!r} names unknown phases: {set(self.phases)}")
        if self.kind == "measurement" and self.disabled_reason is not None:
            raise ValueError(f"{self.name!r}: a measurement is a readout, never a greyed control")

    @property
    def writable(self) -> bool:
        return self.kind != "measurement"

    def refusal(self, phase: str) -> str | None:
        """Why this cannot be used in ``phase`` now; None when it can."""
        if not self.writable:
            return f"{self.label} is a readout"
        if self.disabled_reason is not None:
            return self.disabled_reason
        if phase == TRIALS:
            return TRIALS_REASON
        if phase not in self.phases:
            return CHANGE_IN_SETUP
        return None

    def disabled(self, reason: str) -> Capability:
        """This capability greyed with ``reason`` (a measurement stays as it is)."""
        return self if not self.writable else replace(self, disabled_reason=reason)

    def as_state(self, phase: str) -> dict[str, Any]:
        """What the page is sent: plain JSON, with the reason it is greyed in
        ``phase`` already worked out."""
        state: dict[str, Any] = {
            "name": self.name,
            "slot": self.slot,
            "label": self.label,
            "kind": self.kind,
            "effect": self.effect,
            "scope": self.scope,
            "unit": self.unit,
            "phases": sorted(self.phases),
            "value": self.value,
            "evidence": self.evidence,
        }
        if self.eye is not None:
            state["eye"] = self.eye
        if self.choices:
            state["choices"] = [choice.as_state() for choice in self.choices]
        if self.bounds is not None:
            state["min"], state["max"] = self.bounds
            state["step"] = self.step
        if self.setting is not None:
            state["setting"] = self.setting
        if self.writable:
            reason = self.refusal(phase)
            if reason is not None:
                state["disabled_reason"] = reason
        state.update(self.extra)
        return state


@dataclass(frozen=True)
class CameraContext:
    """What a backend is told when asked for its capabilities."""

    phase: str
    # The eye the operator is inspecting; never the eye being recorded.
    inspected_eye: str | None = None
    # Whether the rig opted in to actions nobody has verified on it yet
    # (``eyetracker.camera_bench_actions``).
    bench: bool = False


@dataclass(frozen=True)
class CameraRequest:
    """One named action, as it reaches the tracker's owner.

    ``generation`` and ``phase`` are the setup generation and phase the page
    was showing when the operator clicked, so a click that arrives after
    either moved on is discarded. ``geometry`` is the frame a pointer value
    was mapped onto (``{"width", "height", "seq"}``), for the same reason.
    """

    action: str
    request_id: str
    value: Any = None
    generation: int | None = None
    phase: str | None = None
    eye: str | None = None
    geometry: Mapping[str, Any] | None = None
    source: str = "live monitor"


@dataclass(frozen=True)
class CameraOutcome:
    """What is known after a request: see ``Status``. ``observed`` is the
    device's value read afterwards, None when it cannot be read."""

    status: Status
    detail: str = ""
    observed: Any = None

    @property
    def sent(self) -> bool:
        """Whether anything reached the device (its state may have changed)."""
        return self.status != "rejected"


def rejected(detail: str) -> CameraOutcome:
    return CameraOutcome("rejected", detail)


def placeholder(slot: str, label: str, reason: str = NOT_OFFERED) -> Capability:
    """The greyed entry for a place the tracker has nothing in."""
    return Capability(
        name=slot,
        slot=slot,
        label=label,
        kind="action",
        phases=ALL_PHASES,
        disabled_reason=reason,
    )


def slots(
    capabilities: Sequence[Capability], reasons: Mapping[str, str] | None = None
) -> list[tuple[str, str, list[Capability]]]:
    """``capabilities`` laid out in the panel's order: ``(slot, label,
    entries)`` for every place, an empty one filled with a greyed entry that
    says why (``reasons[slot]``, or that the tracker does not offer it)."""
    reasons = reasons or {}
    laid_out = []
    for slot, label in SLOTS:
        entries = [capability for capability in capabilities if capability.slot == slot]
        if not entries:
            entries = [placeholder(slot, label, reasons.get(slot, NOT_OFFERED))]
        laid_out.append((slot, label, entries))
    return laid_out


def valid_rectangle(value: object, width: int | None = None, height: int | None = None) -> bool:
    """Whether ``value`` is a camera-px rectangle with a positive area, inside
    a ``width`` x ``height`` frame when those are given."""
    if not isinstance(value, Mapping):
        return False
    try:
        left, top, right, bottom = (value[key] for key in ("left", "top", "right", "bottom"))
    except KeyError:
        return False
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (left, top, right, bottom)):
        return False
    if not (0 <= left < right and 0 <= top < bottom):
        return False
    return (width is None or right <= width) and (height is None or bottom <= height)


def valid_point(value: object) -> bool:
    """Whether ``value`` is ``{"x", "y"}`` in whole camera px, not negative."""
    if not isinstance(value, Mapping) or set(value) != {"x", "y"}:
        return False
    return all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value.values())


def valid_geometry(value: object) -> bool:
    """Whether ``value`` names the frame a pointer value was mapped onto:
    ``{"width", "height", "seq"}``, whole and positive."""
    if not isinstance(value, Mapping) or set(value) != {"width", "height", "seq"}:
        return False
    return all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value.values())


def check_value(capability: Capability, value: object) -> str | None:
    """Why ``value`` is not one this capability takes; None when it is."""
    if capability.kind == "action" and capability.extra.get("pointer"):
        return None if valid_point(value) else f"{capability.label} needs a point in the image"
    if capability.kind == "action":
        return None if value is None else f"{capability.label} takes no value"
    if capability.kind == "number":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"{capability.label} must be a whole number"
        if capability.bounds is not None and not (
            capability.bounds[0] <= value <= capability.bounds[1]
        ):
            low, high = capability.bounds
            return f"{capability.label} must be from {low} to {high}"
        return None
    if capability.kind == "choice":
        for choice in capability.choices:
            if choice.value == value:
                return choice.disabled_reason
        return f"{capability.label} has no choice {value!r}"
    if capability.kind == "rectangle":
        # None clears the rectangle.
        if value is None or valid_rectangle(value):
            return None
        return f"{capability.label} must be left < right and top < bottom, in camera px"
    return f"{capability.label} is a readout"
