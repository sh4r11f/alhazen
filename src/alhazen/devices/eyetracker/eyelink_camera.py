"""EyeLink camera setup: the Host PC's documented camera-setup actions, by name.

The EyeLink's camera is set up on the Host PC's own setup screen, which
``doTrackerSetup()`` opens and which stays in charge of it. While that screen
is up, pylink polls the Display PC for keys (calibration.py
``get_input_key``); a key returned there reaches the Host PC as if typed on
it. This module turns a named camera action into the one Host key that does
it, hands those keys to that poll, and answers pylink's mouse poll with a
click the operator made on the live monitor's image.

    page ─named action─▶ session ─▶ EyeLinkCamera.act() ─▶ pending key
                                                              │
    Host PC ◀─KeyInput── pylink ◀── get_input_key() ◀─take_keys()

What is here is deliberately narrow:

- **Camera tuning only.** The procedure keys (C, V, D, the accept and cancel
  keys, ESC) are not in ``HOST_KEYS`` and no action here sends one. The
  procedures stay on the keys and buttons they already have.
- **Nothing is claimed.** The actions are the Host keys SR Research documents
  for the camera setup screen (EyeLink 1000 user manual, sections 2.3.3 and
  3.3 to 3.6). That a key is documented does not show that it travels over
  the link on a given Host version and mount, and a key press has no reply:
  every action is greyed ("Not verified on this rig") unless the rig opts in
  to bench verification (``eyetracker.camera_bench_actions``), and is then
  reported as sent, not verified. The check is the operator's, against the
  Host PC's screen (docs/camera_setup.md).
- **The Host's actual mode decides.** A key means something else during a
  calibration or a validation, so an action is taken only while the Host PC
  itself says it is on its setup menu or showing its camera image
  (``getTrackerMode()``), and keys still waiting when it leaves are dropped.
- **No blocking.** Nothing here reads a Host variable: a read waits for a
  reply, and this runs inside pylink's callbacks. What the Host PC was last
  read to hold is given to ``note_reported`` by the backend's own offline
  read (eyelink.py ``reported_settings``), and shown with that provenance.
- **The rig file is not overridden.** The recorded eye of a monocular rig
  and the sample rate are the rig file's; the actions that would change them
  on the Host PC are refused.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from alhazen.devices.eyetracker.calibration import resolve_key
from alhazen.devices.eyetracker.camera_setup import (
    NOT_VERIFIED,
    SETUP,
    SETUP_ONLY,
    CameraContext,
    CameraOutcome,
    CameraRequest,
    Capability,
    Effect,
    rejected,
    valid_point,
)

log = logging.getLogger(__name__)

# The Host PC's modes (eyelink.h), for a pylink that does not name them.
EL_IMAGE_MODE = 2
EL_SETUP_MENU_MODE = 3
EL_CALIBRATE_MODE = 11
EL_VALIDATE_MODE = 12
EL_DRIFT_CORR_MODE = 13

# The phase reported while the Host PC is somewhere no camera action belongs
# (recording, idle, a mode not read): no capability lists it, so every
# request is refused.
ELSEWHERE = "elsewhere"

NOT_ON_SETUP = "Start Calibrate, then Show camera"
WALKING = "Show camera first: the calibration is showing targets"

# Where the calibration that owns the tracker's keys stands, as the backend
# says at each key poll (eyelink.py ``_drive_keys``). Camera keys are handed
# over in OPEN alone; in REACHABLE the one thing taken is the request to open
# the camera section, which the calibration itself carries out.
CLOSED, REACHABLE, OPEN = "closed", "reachable", "open"
SET_BY_RIG = "Set in the rig file"
HOST_ONLY_RATE = "Host PC only: the session records at the rate the Host PC holds"

# How long a click stays pressed for pylink's mouse poll, and how long it is
# kept before it is too old to deliver.
CLICK_HELD_S = 0.15
CLICK_EXPIRES_S = 1.0
# Keys waiting for a poll that does not come are dropped after this long: a
# toggle delivered late would land in whatever the Host PC shows by then.
KEY_EXPIRES_S = 1.0

# The camera image can be asked for while a calibration shows its targets.
OPENS_SECTION = frozenset({SETUP, "calibration"})

# pylink polls for keys continuously while the setup screen is up; a mode
# older than this was read by a poll that is no longer running.
POLL_STALE_S = 1.0

SHIFT: dict[str, bool] = {"shift": True}
ALT: dict[str, bool] = {"alt": True}
PLAIN: dict[str, bool] = {}


@dataclass(frozen=True)
class HostKey:
    """One camera action: where it stands on the panel and the Host key that
    does it (psychopy's key name and modifiers, as calibration.py resolves
    them)."""

    action: str
    slot: str
    label: str
    key: str
    modifiers: Mapping[str, bool]
    effect: Effect = "tracking"
    # What the key is on the Host PC's keyboard, for the operator's fallback.
    host_key: str = ""


# The actions alhazen's own calibration has always sent in its camera section
# (the eye image, the next view, the thresholds): offered on every rig. The
# rest are documented Host keys nobody has yet sent from here, and wait for
# the rig's opt-in (``eyetracker.camera_bench_actions``).
ESTABLISHED = frozenset(
    {
        "image_request",
        "view_next",
        "pupil_threshold_auto",
        "pupil_threshold_up",
        "pupil_threshold_down",
        "cr_threshold_up",
        "cr_threshold_down",
    }
)

# The camera-setup keys of the Host PC. No procedure key is here.
HOST_KEYS: tuple[HostKey, ...] = (
    HostKey("image_request", "eye", "Show camera", "return", PLAIN, "display", "Enter"),
    HostKey("view_previous", "eye", "◀ View", "left", PLAIN, "display", "←"),
    HostKey("view_next", "eye", "View ▶", "right", PLAIN, "display", "→"),
    HostKey(
        "tracking_mode_toggle", "tracking_mode", "Pupil-CR / pupil only", "p", PLAIN, host_key="P"
    ),
    HostKey("pupil_fit_toggle", "pupil_fit", "Ellipse / centroid", "q", PLAIN, host_key="Q"),
    HostKey("illuminator_cycle", "illuminator", "Next level", "i", PLAIN, host_key="I"),
    HostKey("pupil_threshold_auto", "pupil_threshold", "Auto", "a", PLAIN, host_key="A"),
    HostKey("pupil_threshold_down", "pupil_threshold", "−", "down", PLAIN, host_key="↓"),
    HostKey("pupil_threshold_up", "pupil_threshold", "+", "up", PLAIN, host_key="↑"),
    HostKey("cr_threshold_down", "cr_threshold", "−", "minus", PLAIN, host_key="−"),
    HostKey("cr_threshold_up", "cr_threshold", "+", "plus", PLAIN, host_key="+"),
    HostKey("search_limits_toggle", "search_limits", "On / off", "u", PLAIN, host_key="U"),
    HostKey(
        "search_limits_move_left", "search_limits", "Move ←", "left", SHIFT, host_key="Shift ←"
    ),
    HostKey(
        "search_limits_move_right", "search_limits", "Move →", "right", SHIFT, host_key="Shift →"
    ),
    HostKey("search_limits_move_up", "search_limits", "Move ↑", "up", SHIFT, host_key="Shift ↑"),
    HostKey(
        "search_limits_move_down", "search_limits", "Move ↓", "down", SHIFT, host_key="Shift ↓"
    ),
    HostKey("search_limits_narrower", "search_limits", "Narrower", "left", ALT, host_key="Alt ←"),
    HostKey("search_limits_wider", "search_limits", "Wider", "right", ALT, host_key="Alt →"),
    HostKey("search_limits_taller", "search_limits", "Taller", "up", ALT, host_key="Alt ↑"),
    HostKey("search_limits_shorter", "search_limits", "Shorter", "down", ALT, host_key="Alt ↓"),
    HostKey("overlay_crosshairs", "overlay", "Crosshairs", "x", PLAIN, "display", "X"),
    HostKey("overlay_threshold_colors", "overlay", "Threshold colours", "t", PLAIN, "display", "T"),
    HostKey("eye_lock_toggle", "advanced", "Tracked-eye lock", "k", PLAIN, host_key="K"),
    HostKey("sample_rate_cycle", "advanced", "Sample rate", "f", PLAIN, host_key="F"),
)
KEYS_BY_ACTION = {key.action: key for key in HOST_KEYS}

# Actions that would change what the recording is made at: never sent.
RIG_OWNED = frozenset({"sample_rate_cycle"})
RIG_OWNED_WHEN_MONOCULAR = frozenset({"eye_lock_toggle"})

# The Host variables the offline read may hold, and the readout each is.
READOUTS: tuple[tuple[str, str, str], ...] = (
    ("corneal_mode", "tracking_mode", "Host: corneal_mode"),
    ("use_ellipse_fitter", "pupil_fit", "Host: use_ellipse_fitter"),
    ("elcl_tt_power", "illuminator", "Host: elcl_tt_power"),
    ("pupil_size_diameter", "size", "Host: pupil_size_diameter"),
    ("sample_rate", "advanced", "Host: sample_rate"),
    ("elcl_select_configuration", "advanced", "Host: mount"),
)

# Nothing on the Host PC's camera setup screen sets a pupil or CR size limit
# by key in the manual examined: the blue pupil and the CR patch change size
# with the thresholds, which is not a detection limit.
UNAVAILABLE = {
    "size": "No size limit by key on the Host PC: check its screen and F1 help",
}


class EyeLinkCamera:
    """The camera-setup side of an EyeLink link: named actions in, Host keys
    and a mouse state out. Owns no link and no loop; everything is called
    from the session's own thread, inside pylink's callbacks."""

    def __init__(
        self,
        pylink_module: Any,
        *,
        now: Callable[[], float],
        eye: str,
        monocular: bool,
    ) -> None:
        self._pylink = pylink_module
        self._now = now
        self._eye = eye
        self._monocular = monocular
        # Whether the calibration's camera section is open (OPEN), can be
        # asked for (REACHABLE) or neither; closed until the backend says.
        self._section = CLOSED
        self._wanted = False
        # The Host PC's mode as last read at a poll, and when; None before
        # the first poll and after the setup screen closes.
        self._mode: int | None = None
        self._polled_at: float | None = None
        # Keys waiting for the next key poll: (code, modifier, queued at).
        self._keys: list[tuple[int, int, float]] = []
        # A click waiting for the mouse poll: image px, and when it was made.
        self._click: tuple[float, float, float] | None = None
        self._title: str | None = None
        self._colour: Any = None
        self._reported: dict[str, str] = {}
        # Whether a Host calibration began after the last tracking action.
        self._calibrated_since_change: bool | None = None

    # ------------------------------------------------------------------
    # What the backend tells this
    # ------------------------------------------------------------------

    def _named(self, name: str, fallback: int) -> int:
        return int(getattr(self._pylink, name, fallback))

    def note_mode(self, mode: int | None) -> None:
        """The Host PC's mode, read at a poll (None: the read failed)."""
        was = self._mode
        self._mode, self._polled_at = mode, self._now()
        if mode == was:
            return
        if mode == self._named("EL_CALIBRATE_MODE", EL_CALIBRATE_MODE):
            # A calibration that starts now is fitted on the settings in
            # force now.
            self._calibrated_since_change = True
        if not self._on_setup() and (self._keys or self._click is not None):
            log.warning(
                "EyeLink camera setup: the Host PC left its setup screen; %d waiting "
                "key(s) dropped",
                len(self._keys),
            )
            self.release()

    def note_section(self, section: str) -> None:
        """Where the calibration that owns the keys stands (CLOSED,
        REACHABLE, OPEN). Anything still waiting when the section is not
        open is dropped: it was asked for in a camera section that is over."""
        self._section = section
        if section != OPEN and (self._keys or self._click is not None):
            log.warning(
                "EyeLink camera setup: the camera section closed; %d waiting key(s) dropped",
                len(self._keys),
            )
            self.release()
        if section != REACHABLE:
            self._wanted = False

    def take_wanted(self) -> bool:
        """Whether the camera section was asked for since the last call."""
        wanted, self._wanted = self._wanted, False
        return wanted

    def colour_frame(self, image: Any) -> None:
        """A finished camera image in the Host PC's own colours, overlays
        drawn in: kept for the frame the backend builds next."""
        self._colour = image

    def take_colour(self, shape: tuple[int, ...]) -> Any:
        """The colour image of the grey frame of ``shape`` just built, or
        None when there is none of that size. Given once."""
        colour, self._colour = self._colour, None
        if colour is None or tuple(colour.shape[:2]) != tuple(shape[:2]):
            return None
        return colour[..., :3]

    def note_title(self, title: str | None) -> None:
        """The Host PC's caption for the image it is sending."""
        self._title = title

    def note_reported(self, values: Mapping[str, Any]) -> None:
        """What the Host PC answered at the backend's last offline read."""
        self._reported = {name: str(value) for name, value in values.items()}

    def release(self) -> None:
        """Forget every key and click not yet handed over: the setup screen
        closed, or the link did."""
        self._keys.clear()
        self._click = None

    # ------------------------------------------------------------------
    # What pylink's callbacks take
    # ------------------------------------------------------------------

    def take_keys(self) -> list[tuple[int, int]]:
        """The keys to hand the Host PC at this key poll, oldest first; a
        key that waited too long is dropped, not sent late."""
        now = self._now()
        fresh = [(code, mod) for code, mod, t in self._keys if now - t <= KEY_EXPIRES_S]
        if len(fresh) != len(self._keys):
            log.warning(
                "EyeLink camera setup: %d key(s) waited over %g s for a poll and were dropped",
                len(self._keys) - len(fresh),
                KEY_EXPIRES_S,
            )
        self._keys.clear()
        return fresh if self._on_setup() else []

    def mouse(self, image_size: tuple[int, int]) -> tuple[tuple[float, float], int]:
        """pylink's mouse poll: the image's centre, not pressed, unless a
        click from the live monitor is being delivered. The click is in the
        px of the image the Host PC is sending, and is pressed for
        CLICK_HELD_S, then released at the same place."""
        width, height = image_size
        centre = (width / 2.0, height / 2.0)
        if self._click is None:
            return (centre, 0)
        x, y, t = self._click
        age = self._now() - t
        if (
            age > CLICK_EXPIRES_S
            or not self._on_setup()
            or not (0 <= x < width and 0 <= y < height)
        ):
            self._click = None
            return (centre, 0)
        if age > CLICK_HELD_S:
            self._click = None
            return ((x, y), 0)
        return ((x, y), 1)

    # ------------------------------------------------------------------
    # The optional camera capability (protocol.py)
    # ------------------------------------------------------------------

    def _on_setup(self) -> bool:
        """Whether the calibration has its camera section open and the Host
        PC said, at a poll within the last POLL_STALE_S, that it is on its
        setup menu or showing its camera image. Polls stop when
        ``doTrackerSetup()`` returns, so an old answer is no answer."""
        if self._section != OPEN:
            return False
        if self._polled_at is None or self._now() - self._polled_at > POLL_STALE_S:
            return False
        return self._mode is not None and self._mode in (
            self._named("EL_SETUP_MENU_MODE", EL_SETUP_MENU_MODE),
            self._named("EL_IMAGE_MODE", EL_IMAGE_MODE),
        )

    def _reachable(self) -> bool:
        """A calibration is running and has not yet a fit to accept: the
        camera section can be asked for, which puts the walk aside."""
        return (
            self._section == REACHABLE
            and self._polled_at is not None
            and self._now() - self._polled_at <= POLL_STALE_S
        )

    def phase(self) -> str:
        """What the tracker is doing, as a camera-setup phase."""
        if self._on_setup():
            return SETUP
        if self._reachable():
            return "calibration"
        return {
            self._named("EL_CALIBRATE_MODE", EL_CALIBRATE_MODE): "calibration",
            self._named("EL_VALIDATE_MODE", EL_VALIDATE_MODE): "validation",
            self._named("EL_DRIFT_CORR_MODE", EL_DRIFT_CORR_MODE): "drift",
        }.get(self._mode if self._mode is not None else -1, ELSEWHERE)

    def fit_is_fresh(self) -> bool | None:
        """Whether a Host calibration began after the last tracking action
        sent from here; None when no action was sent or no mode was read."""
        return self._calibrated_since_change

    def _reason(self, key: HostKey, bench: bool) -> str | None:
        if key.action in RIG_OWNED:
            return HOST_ONLY_RATE
        if self._monocular and key.action in RIG_OWNED_WHEN_MONOCULAR:
            return SET_BY_RIG
        if not bench and key.action not in ESTABLISHED:
            return NOT_VERIFIED
        if self._on_setup() or (key.action == "image_request" and self._reachable()):
            return None
        return WALKING if self._reachable() else NOT_ON_SETUP

    def capabilities(self, context: CameraContext) -> list[Capability]:
        """Every Host action in its place, greyed with the reason where it
        cannot be taken now, and what is known of the Host PC's state."""
        eyes = "monocular" if self._monocular else "the Host PC chooses"
        listed: list[Capability] = [
            Capability(
                name="recorded_eye",
                slot="eye",
                label="Recorded eye",
                kind="measurement",
                value=f"{self._eye} eye ({eyes})" if self._monocular else eyes,
                evidence="requested",
            ),
            Capability(
                name="inspected_view",
                slot="eye",
                label="Image shown",
                kind="measurement",
                # The caption travels with the image: it is what the Host PC
                # is showing, not a setting read back.
                value=self._title,
                evidence="host only" if self._title is not None else "unknown",
            ),
        ]
        for key in HOST_KEYS:
            capability = Capability(
                name=key.action,
                slot=key.slot,
                label=key.label,
                kind="action",
                effect=key.effect,
                phases=OPENS_SECTION if key.action == "image_request" else SETUP_ONLY,
                # A key press has no reply: nothing is known of its result.
                evidence="unknown",
                extra={"host_key": key.host_key},
            )
            reason = self._reason(key, context.bench)
            listed.append(capability.disabled(reason) if reason is not None else capability)
        click = Capability(
            name="pointer_click",
            slot="search_limits",
            label="Click in image",
            kind="action",
            phases=SETUP_ONLY,
            extra={"pointer": True},
        )
        reason = (
            NOT_VERIFIED
            if not context.bench
            else None
            if self._on_setup()
            else WALKING
            if self._reachable()
            else NOT_ON_SETUP
        )
        listed.append(click.disabled(reason) if reason is not None else click)
        for variable, slot, label in READOUTS:
            if variable in self._reported:
                listed.append(
                    Capability(
                        name=f"host_{variable}",
                        slot=slot,
                        label=label,
                        kind="measurement",
                        value=f"{self._reported[variable]} (at the last offline read)",
                        evidence="read back",
                    )
                )
        return listed

    def act(self, request: CameraRequest) -> CameraOutcome:
        """Queue the one Host key of a named action, once. Never a procedure
        key, never a free-form one; refused unless the Host PC is on its
        setup screen now."""
        if request.action == "image_request" and self._reachable():
            # Not a key: the calibration that owns the keys leaves its walk
            # and opens the section itself (eyelink_drive.py).
            self._wanted = True
            return CameraOutcome(
                "unverified",
                detail="the calibration is put aside for the camera; Resume starts it "
                "again from its first target",
            )
        if not self._on_setup():
            return rejected(WALKING if self._reachable() else NOT_ON_SETUP)
        if request.action == "pointer_click":
            return self._clicked(request)
        key = KEYS_BY_ACTION.get(request.action)
        if key is None:
            return rejected("this tracker has no such camera action")
        if key.action in RIG_OWNED:
            return rejected(HOST_ONLY_RATE)
        if self._monocular and key.action in RIG_OWNED_WHEN_MONOCULAR:
            return rejected(SET_BY_RIG)
        code, modifier = resolve_key(key.key, dict(key.modifiers), self._pylink)
        self._keys.append((code, modifier, self._now()))
        if key.effect == "tracking":
            self._calibrated_since_change = False
        return CameraOutcome(
            "unverified",
            detail=f"Host key {key.host_key or key.key} handed over; check the Host PC's screen",
        )

    def _clicked(self, request: CameraRequest) -> CameraOutcome:
        if not valid_point(request.value) or request.geometry is None:
            return rejected("a click needs a point and the image it was made on")
        point: Any = request.value
        self._click = (float(point["x"]), float(point["y"]), self._now())
        self._calibrated_since_change = False
        return CameraOutcome(
            "unverified",
            detail="click handed over; check the Host PC's screen",
        )
