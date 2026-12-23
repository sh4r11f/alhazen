"""ProcedureControl: the live monitor's hold on a running eye-tracker procedure.

An eye-tracker procedure (a calibration, a validation, a drift correction)
takes the subject's screen over and walks its targets, reading the
experimenter's keys between frames. Before this, nothing on the live monitor
could reach it: the page refused every button while a procedure ran, and its
Trial view went on showing the last trial. This is what lets the page take
part, for as long as one procedure runs:

- **the walk's keys from the page.** Resume, Back and Pause on the page are
  SPACE, BACKSPACE and the walk's stop key at the rig. The session offers them
  to the page when the procedure starts (``OperatorCommands.offer``), the walk
  reads them between its own key reads — a tracker that draws its own walk
  through ``set_command_source`` (devices/eyetracker/protocol.py), the shared
  validation and drift-correction walks through the keys merged into their key
  source (``walk_keys``) — and each is acknowledged as it is taken. A
  calibration of a tracker with no ``set_command_source``
  reads none of them, and the page says so instead of offering buttons that
  would do nothing.
- **the Trial view's picture.** The procedure's targets in dva, the one on the
  subject's screen now highlighted, published on the Trial view's channel at
  the start, at every new target and at the end (``progress``). The camera
  streams through all of it (session/eyetracker.py), and the Trial view shows
  it as live.
- **gaze, where a calibrated one exists.** A validation and a drift
  correction measure gaze through the current calibration; their samples are
  sent to the Trial view as a trial's are (live_monitor/gaze.py), so the
  operator sees the eye land on each target. A calibration's walk has no model
  to read gaze through yet, and the picture says so.

Interface: ``begin``, ``end``, ``progress``, ``walk_source``, ``walk_keys``,
``gaze_tracker``. Callers must not rely on how many pictures a procedure
publishes, only on one at its start, one per new target and one at its end.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from typing import Any

from alhazen.config.models import SELF_DRIVEN_CALIBRATION_TYPES, EyeTrackerConfig
from alhazen.core.clock import Clock
from alhazen.core.trial import InputFrame
from alhazen.devices.eyetracker.procedures import (
    ABORT_KEY,
    ACCEPT_KEYS,
    NEW_PICTURE_KEY,
    REDO_KEY,
    SKIP_KEY,
    GazeCorrection,
    validation_targets,
)
from alhazen.display.schematic import Circle
from alhazen.display.screen import Screen
from alhazen.live_monitor.gaze import GazeFeed, GazeSink, GazeSwitch
from alhazen.session.operator_commands import Offer, OperatorCommands, Result
from alhazen.session.procedure_guide import Kind

# The status a procedure publishes under (session/eyetracker.py PROCEDURE_STATUS).
log = logging.getLogger(__name__)

STATUS = "calibrating"

TITLES: dict[str, str] = {
    "calibration": "Calibration",
    "validation": "Validation",
    "drift_correction": "Drift correction",
}

# Each page command as the walk reads it: the key that means the same at the
# rig. The shared walks (procedures.py) stop on ESC; a tracker's own walk
# maps the names to its own keys (set_command_source).
WALK_KEYS = {
    "resume": ACCEPT_KEYS[0],
    "back": REDO_KEY,
    "pause": ABORT_KEY,
    "skip_target": SKIP_KEY,
    "new_picture": NEW_PICTURE_KEY,
}

# What each acknowledgement says, as the walk will act on it.
_NOTES = {
    "resume": "SPACE for the walk: starts it at the guide, or accepts the target on screen",
    "back": "BACKSPACE for the walk: back one target",
    "pause": "the walk stops; the gaze model is kept (a TRACKPixx3 walk that had begun "
    "has cleared the device's calibration)",
}
# Offered where the walk can do them: Skip target on every walk but a
# calibration the tracker's own host runs (the EyeLink's, whose host has no
# key that leaves a point untaken), New picture where the target is a picture.
SKIP_COMMAND = "skip_target"
NEW_PICTURE_COMMAND = "new_picture"
_SKIP_NOTES = {
    "calibration": "S for the walk: the target is left unaccepted and unpaid, and comes "
    "back after the others",
    "validation": "S for the walk: the target is left unpaid and counts as missed",
    "drift_correction": "S for the walk: nothing is measured and no correction is made",
}
_NEW_PICTURE_NOTE = "N for the walk: another picture on the target, where it is"
# The page's Reward button, offered during a walk on a rig with a reward line.
REWARD_COMMAND = "manual_reward"
# The key each page command stands for at the rig, as the page prints it.
_PAGE_KEYS = {"resume": "space", "back": "backspace", "pause": "escape"}

# The radius the targets are marked with, in dva: a position marker, not the
# target's size (the note under the picture says so).
MARKER_DVA = 0.35

CameraState = Callable[[], dict[str, Any]]
ViewSink = Callable[[dict[str, Any]], object]


class _GazeTee:
    """A tracker that also hands every gaze position it reports to the Trial
    view: what a validation or drift correction reads, read once.

    Everything but ``get_gaze`` is the tracker's own (``__getattr__``), so a
    procedure that starts and stops a recording segment, or asks for an
    optional capability with ``hasattr``, meets exactly the tracker."""

    def __init__(
        self,
        tracker: Any,
        feed: GazeFeed,
        screen: Screen,
        correction: GazeCorrection | None,
        trial_index: int,
        clock: Clock,
    ) -> None:
        self._tracker = tracker
        self._feed = feed
        self._screen = screen
        self._correction = correction
        self._trial_index = trial_index
        self._clock = clock
        self._frame = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tracker, name)

    def get_gaze(self) -> Any:
        sample = self._tracker.get_gaze()
        gaze: tuple[float, float] | None = None
        gaze_t: float | None = None
        time_base: str | None = None
        read_t: float | None = None
        if sample is not None:
            # The conversion the walk itself makes (procedures.py gaze_now),
            # so the page shows what the measurement used.
            gaze = self._screen.screen_to_centered(sample.gx, sample.gy)
            if self._correction is not None:
                gaze = self._correction.apply(gaze)
            gaze_t = sample.t
            time_base = getattr(sample, "time_base", None)
            read_t = getattr(sample, "t_read", None)
        self._frame += 1
        self._feed.note(
            self._trial_index,
            self._frame,
            self._clock.now(),
            InputFrame(gaze=gaze, gaze_t=gaze_t, gaze_time_base=time_base, gaze_read_t=read_t),
        )
        return sample


class ProcedureControl:
    """See the module docstring. Built by the runner when a live monitor is
    open, and handed to the session's EyeTrackerMonitor."""

    def __init__(
        self,
        *,
        operator: OperatorCommands,
        screen: Screen,
        clock: Clock,
        publish_view: ViewSink | None,
        camera: CameraState,
        trial_index: Callable[[], int],
        gaze_sink: GazeSink | None = None,
        gaze_switch: GazeSwitch | None = None,
        manual_reward: Callable[[], tuple[Result, str, str]] | None = None,
    ) -> None:
        self._operator = operator
        # The page's Reward button during a walk: delivers one reward and
        # returns (result, the acknowledgement's note, the line to show).
        # None on a rig with no reward line.
        self._manual_reward = manual_reward
        self.reward_lines: list[str] = []
        self._screen = screen
        self._clock = clock
        self._publish_view = publish_view
        self._camera = camera
        self._trial_index = trial_index
        self._gaze_sink = gaze_sink
        self._gaze_switch = gaze_switch
        self._kind: str | None = None
        self._id = 0.0
        self._positions: list[tuple[float, float]] = []
        self._gaze = False
        self._reads_page = False
        self._last: tuple[Any, ...] | None = None
        # A calibration whose tracker orders its own targets: where it says
        # which it has shown (``calibration_targets_shown``).
        self._shown: Callable[[], list[tuple[float, float]]] | None = None
        self._taken: Callable[[], frozenset[int]] | None = None
        # How many targets the tracker had put up at the walk's last read of
        # the page (its calibration_target_serial), where it tells.
        self._serial: Callable[[], int] | None = None
        self._serial_read = 0

    # ------------------------------------------------------------------
    # The procedure's start and end
    # ------------------------------------------------------------------

    def begin(self, kind: Kind, tracker: Any, cfg: EyeTrackerConfig) -> None:
        """A procedure starts: offer the page its keys (when its walk reads
        them) and publish its picture. Called before its first publish."""
        self._kind = kind
        self._id = self._clock.now()
        self._last = None
        self._serial, self._serial_read = None, 0
        # A validation that follows a calibration at once has its own targets.
        self._shown = None
        self._taken = None
        if kind == "calibration":
            # A tracker whose calibration alhazen runs reads the page. Its
            # targets are the layout's, or, on a tracker that orders its own
            # (the EyeLink), the ones it has shown so far.
            self._reads_page = hasattr(tracker, "set_command_source")
            self._shown = getattr(tracker, "calibration_targets_shown", None)
            self._serial = getattr(tracker, "calibration_target_serial", None)
            self._taken = getattr(tracker, "calibration_targets_taken", None)
            self._positions = (
                _calibration_positions(cfg, self._screen)
                if self._reads_page and self._shown is None
                else []
            )
            self._gaze = False
        elif kind == "validation":
            self._reads_page = True
            self._positions = list(validation_targets(cfg, self._screen))
            self._gaze = self._gaze_sink is not None
        else:
            self._reads_page = True
            self._positions = [(0.0, 0.0)]
            self._gaze = self._gaze_sink is not None
        title = TITLES[kind].lower()
        if self._reads_page:
            notes = dict(_NOTES)
            keys = dict(_PAGE_KEYS)
            if self._manual_reward is not None:
                notes[REWARD_COMMAND] = "one reward; the walk carries on"
            if not (kind == "calibration" and self._shown is not None):
                notes[SKIP_COMMAND] = _SKIP_NOTES[kind]
                keys[SKIP_COMMAND] = SKIP_KEY
            if cfg.calibration_target.appearance != "standard":
                notes[NEW_PICTURE_COMMAND] = _NEW_PICTURE_NOTE
                keys[NEW_PICTURE_COMMAND] = NEW_PICTURE_KEY
            if kind == "calibration":
                if (pause := self._operator.pause_key_label) is not None:
                    keys["pause"] = pause
                else:
                    keys.pop("pause", None)
                if self._shown is not None:
                    # A calibration the tracker fits (the EyeLink's).
                    notes["pause"] = "the calibration is abandoned: no fit is made"
                    # Sent, not taken: the tracker takes a target only while
                    # it sees the eye, and the target count says if it did.
                    notes["resume"] = (
                        "SPACE sent to the tracker, which takes the target only while it "
                        "sees a steady eye; the target number shows whether it did"
                    )
            self._operator.offer(Offer(STATUS, notes, keys, f"the {title}"))
        else:
            self._operator.offer(
                Offer(
                    STATUS,
                    {},
                    {},
                    f"the {title}",
                    none_because=(
                        "this tracker's calibration does not read the live monitor; use the "
                        "keys at the rig"
                    ),
                )
            )
        self.progress(None, None, "starting")

    def end(self, verdict: str) -> None:
        """The outermost procedure has ended: the page's keys are withdrawn
        (anything still sent to it is discarded and acknowledged so), and the
        picture says how it ended."""
        if self._kind is None:
            return
        self._operator.withdraw(f"the {TITLES[self._kind].lower()} had ended; not acted on")
        self._publish(None, None, verdict or "ended", ended=True)
        self._kind = None
        self._shown = None

    def progress(self, step: int | None, n: int | None, line: str) -> None:
        """A report from the running procedure: its picture is republished
        when the target or the line changed."""
        if self._kind is None:
            return
        self._publish(step, n, line)

    def _waiting_resumes(self, *, first: bool, step: int) -> None:
        """The tracker has put another target up since the walk last read
        the page (a read is one display frame or less): a Resume waiting
        now was clicked before the target was there. The walk's first target
        takes one of them (the click that meant "go"); a later target takes
        none, since each was a click at the target before it, and a
        fixation is never taken before the subject has looked."""
        keep = 1 if first else 0
        dropped = self._operator.drop_waiting(
            "resume",
            keep,
            "dropped: clicked before this target was up"
            + ("; one Resume was kept for it" if keep else ""),
        )
        if dropped and self._kind is not None:
            log.info(
                "%s: %d Resume click(s) made before the target now up (the %d. shown) were dropped",
                TITLES[self._kind],
                dropped,
                step,
            )

    def deliver_rewards(self) -> None:
        """The page's Reward button, taken between the walk's reports: the
        walk itself never sees it, so the target on screen and its timing are
        as they were."""
        if self._manual_reward is None or not self._reads_page:
            return
        reward = self._manual_reward

        def deliver(_name: str) -> tuple[Result, str]:
            result, note, line = reward()
            self.reward_lines.append(line)
            return result, note

        self._operator.take_offered((REWARD_COMMAND,), act=deliver)

    # ------------------------------------------------------------------
    # The page's keys, for the walks
    # ------------------------------------------------------------------

    def walk_source(self, accepted: Collection[str]) -> list[str]:
        """For a tracker's own walk (``set_command_source``): the page
        commands it can act on now, by name ("resume", "back", "pause",
        "skip_target", "new_picture"), oldest first, each acknowledged as it is taken."""
        if self._kind is None or not self._reads_page:
            return []
        serial = self._serial() if self._serial is not None else 0
        if serial != self._serial_read:
            first, self._serial_read = self._serial_read == 0, serial
            self._waiting_resumes(first=first, step=serial)
        return self._operator.take_offered(accepted)

    def walk_keys(self) -> list[str]:
        """For the shared walks (procedures.py): the page's commands as the
        keys they stand for, to merge with the keyboard's."""
        return [WALK_KEYS[name] for name in self.walk_source(tuple(WALK_KEYS))]

    def gaze_tracker(self, tracker: Any, correction: GazeCorrection | None) -> Any:
        """The tracker a validation or drift correction should read: one that
        also feeds the Trial view, or the tracker itself when there is no gaze
        channel."""
        if not self._gaze or self._gaze_sink is None:
            return tracker
        feed = GazeFeed(
            self._gaze_sink,
            self._screen.px_per_deg,
            enabled=self._gaze_switch,
            px2deg=None if self._screen.model == "linear" else self._screen.px2deg,
        )
        return _GazeTee(tracker, feed, self._screen, correction, self._trial_index(), self._clock)

    # ------------------------------------------------------------------
    # The Trial view's picture
    # ------------------------------------------------------------------

    def _publish(self, step: int | None, n: int | None, line: str, *, ended: bool = False) -> None:
        if self._publish_view is None or self._kind is None:
            return
        if self._shown is not None and self._kind == "calibration":
            self._positions = list(self._shown())
        taken = self._taken() if self._taken is not None and not ended else None
        key = (self._kind, step, line, ended, len(self._positions), taken)
        if key == self._last:
            return
        self._last = key
        self._publish_view(self.view(step, n, line, ended=ended, taken=taken))

    def view(
        self,
        step: int | None,
        n: int | None,
        line: str,
        *,
        ended: bool = False,
        taken: frozenset[int] | None = None,
    ) -> dict[str, Any]:
        """The Trial view's payload for the running procedure."""
        assert self._kind is not None
        deg = self._screen.px2deg
        shapes = []
        current = step - 1 if step is not None and not ended else None
        for index, (x, y) in enumerate(self._positions):
            on = index == current
            shapes.append(
                Circle(
                    (deg(x), deg(y)),
                    MARKER_DVA,
                    name="Target on screen" if on else "Target",
                    role="stimulus" if on else "annotation",
                ).payload()
            )
        # The same targets for the operator's map, each with where the walk
        # is on it. A target the walk has left is "collected" in a
        # calibration (it moves on only once the fixation is taken) and
        # only "shown" in a validation, which measures at its end and may
        # have missed it. A walk that can skip a target and come back to it
        # says which ones it has taken (``taken``): the rest are to come.
        left = "collected" if self._kind == "calibration" else "shown"
        targets = [
            {
                "n": index + 1,
                "at": [deg(x), deg(y)],
                "state": "active"
                if index == current
                else left
                if ended
                or (
                    index in taken if taken is not None else current is not None and index < current
                )
                else "pending",
            }
            for index, (x, y) in enumerate(self._positions)
        ]
        return {
            "trial_index": self._trial_index(),
            "attempt": 0,
            "t": self._clock.now(),
            "screen": {
                "width_dva": deg(self._screen.width_px),
                "height_dva": deg(self._screen.height_px),
            },
            "source": "procedure",
            "shapes": shapes,
            "undrawn": [],
            "condition": {},
            "procedure": {
                "id": self._id,
                "kind": self._kind,
                "title": TITLES[self._kind],
                "step": step if not ended else None,
                "n": n
                if n is not None
                else (len(self._positions) or None if self._shown is None else None),
                "line": line,
                "ended": ended,
                "targets_known": bool(self._positions),
                "targets": targets,
                # The targets are added as the tracker shows them (one that
                # orders its own: the EyeLink).
                "targets_as_shown": self._shown is not None,
                "reads_page": self._reads_page,
            },
            "gaze": self._gaze,
            "camera": self._camera(),
        }


def _calibration_positions(cfg: EyeTrackerConfig, screen: Screen) -> list[tuple[float, float]]:
    """The calibration walk's targets in its order, centered px — the layout
    the TRACKPixx3 and the mouse stand-in walk (viewpixx.calibration_targets),
    or none for a layout alhazen cannot lay out."""
    if cfg.calibration_type not in SELF_DRIVEN_CALIBRATION_TYPES:
        return []
    from alhazen.devices.eyetracker.viewpixx import calibration_targets

    return list(calibration_targets(cfg.calibration_type, screen, cfg.calibration_area))
