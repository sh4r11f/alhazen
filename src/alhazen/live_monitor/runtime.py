"""Isolated local HTTP runtime for the live monitor.

The child process owns every socket and every byte of browser rendering. The
experiment process only performs non-blocking queue operations between trials.
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import multiprocessing as mp
import queue
import secrets
import signal
import socketserver
import sys
import threading
import time
import webbrowser
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from alhazen.config.models import (
    IRIS_SIZE_RANGE_PX,
    LED_INTENSITY_RANGE,
    LED_INTENSITY_RANGE_NHP,
    PUPIL_THRESHOLD_RANGE,
    LiveMonitorConfig,
)
from alhazen.devices.eyetracker.camera_setup import (
    ACTION_NAMES,
    EYES,
    PHASES,
    CameraRequest,
    valid_geometry,
    valid_point,
    valid_rectangle,
)
from alhazen.errors import SessionError
from alhazen.live_monitor.controls import KNOWN_COMMANDS, status_refusal
from alhazen.live_monitor.heatmap import check_heatmap
from alhazen.live_monitor.panels import panel_payload
from alhazen.live_monitor.presentation import present
from alhazen.live_monitor.spec import LiveMonitorSpec
from alhazen.live_monitor.trial_state import TrialState, state_payload

log = logging.getLogger(__name__)

# How long a publish waits for the snapshot it replaces to reach the queue's
# pipe (LiveMonitorController.publish). Only a publish that lands on top of
# one made a moment before ever waits, and then for about a millisecond.
REPLACE_WAIT_S = 0.05

# The two files the live monitor leaves in a run's `figures/` at teardown:
# its final state, and the page with that state baked in. Run-directory file
# names are an on-disk contract that changes only in a MAJOR version
# (docs/versioning.md §3), pinned in tests/fixtures/contracts.json. They were
# `dashboard_state.json` and `dashboard.html` until 2.0; a run recorded
# before then keeps those names, and nothing in alhazen reads either back.
SAVED_STATE = "live_monitor_state.json"
SAVED_PAGE = "live_monitor.html"

# ---- operator commands [workstream B] ----------------------------------
# Which command names the server forwards to the session, and in which status,
# is controls.py's table (KNOWN_COMMANDS, status_refusal): a name outside it is
# a bad request, and a known name the status does not allow is a conflict with
# the reason. On top of the status, the session publishes which commands it
# will act on right now (state["controls"]["available"], with a reason for
# every other one), and the server holds a POST to that too.

# The tracker settings the page may change, with the range a value must lie in.
# Checked here so a malformed request never reaches the session; the session
# reads the device back and says what it then holds.
_TRACKER_SETTINGS = {
    "iris_size_px": IRIS_SIZE_RANGE_PX,
    # The widest the device takes (the non-human-primate species' range). The
    # session holds a value to its own range (1-8 unless the rig says
    # species: nhp and the subject is a declared monkey), sends the device
    # nothing outside it, and answers on the page.
    "led_intensity": (LED_INTENSITY_RANGE[0], LED_INTENSITY_RANGE_NHP[1]),
    "pupil_threshold": PUPIL_THRESHOLD_RANGE,
    # The calibration routine: 0 manual, 1 automated (session/eyetracker.py).
    "calibration_routine": (0, 1),
}
# When the server passes a setting on: while paused, and while an eye-tracker
# procedure runs ("calibrating", session/eyetracker.py PROCEDURE_STATUS),
# because an eye dropping out mid-calibration is exactly when the experimenter
# needs to change one without abandoning the walk.
_SETTING_STATUSES = frozenset({"paused", "calibrating"})

# The longest text value a camera request may carry (a choice's value).
_MAX_CHOICE_CHARS = 32


def _camera_request_problem(body: Mapping[str, Any]) -> str | None:
    """Why a named camera request is malformed; None when it is well formed.
    Whether it still applies is the session's question, asked when it is
    taken off the queue (session/camera_setup.py)."""
    action = body.get("action")
    if not isinstance(action, str) or action not in ACTION_NAMES:
        return f"unknown camera action {action!r}"
    value = body.get("value")
    plain = value is None or (isinstance(value, int) and not isinstance(value, bool))
    text = isinstance(value, str) and 0 < len(value) <= _MAX_CHOICE_CHARS
    if not (plain or text or valid_rectangle(value) or valid_point(value)):
        return "value must be a whole number, a choice, a rectangle or a point in camera px"
    generation = body.get("generation")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        return "generation must be the setup generation the page was showing"
    if body.get("phase") not in PHASES:
        return f"phase must be one of {', '.join(PHASES)}"
    if body.get("eye") is not None and body.get("eye") not in EYES:
        return f"eye must be one of {', '.join(EYES)}"
    geometry = body.get("geometry")
    if geometry is not None and not valid_geometry(geometry):
        return "geometry must be the frame's width, height and seq"
    if valid_point(value) and geometry is None:
        return "a point needs the geometry of the frame it was clicked on"
    return None


# The largest POST body the server reads. A command or a tracker setting is a
# few dozen bytes of JSON; the cap is generous for that and small enough that
# no request can make a handler thread buffer an arbitrary amount of memory.
_MAX_BODY_BYTES = 4096
# The longest request id the server keeps for deduplication. The page sends
# a UUID (36 characters); the cap bounds what one remembered id can cost.
_MAX_REQUEST_ID_CHARS = 64
# How many request ids each queue remembers. A retried click arrives within
# seconds, so the most recent thousand is far more than enough, and the bound
# keeps a long session's memory from growing with its clicks.
_REMEMBERED_REQUEST_IDS = 1024
# What a refused request id is told.
_REQUEST_ID_RULE = f"request_id must be a string of 1 to {_MAX_REQUEST_ID_CHARS} characters"

# ---- live streams the operator can switch off ----------------------------
# Two of the page's channels cost the experiment process work while they run:
# the Trial view's gaze traces (GazeFeed, a check and a batch about thirty
# times a second during trials) and the eye camera (a device read and a copy
# of the image about fifteen times a second while paused or calibrating). On a
# slow machine the operator can switch either off. Off is a switch at the
# source, not a hidden panel: the session stops producing that stream, the
# server stops serving it and the page stops asking for it. Neither switch
# touches the stimulus, the trial logic, fixation, calibration or what is
# recorded: the tracker still records every sample to its own file.
#
# The switches live in shared memory, written by the server child when the
# page asks (POST /api/stream) and read by the session with no lock and no
# queue: a frame's check is one byte. Their names are the wire contract and
# the rig's keys (LiveMonitorConfig.gaze_traces, .camera).
GAZE_TRACES = "gaze_traces"
EYE_CAMERA = "camera"
STREAMS: tuple[str, ...] = (GAZE_TRACES, EYE_CAMERA)
# How each is named where a person reads it (the page's buttons, session.log).
STREAM_LABELS = {GAZE_TRACES: "gaze traces", EYE_CAMERA: "eye camera"}


@dataclass(frozen=True)
class LiveMonitorCommand:
    """One command from the page, as the server accepted it.

    ``status`` and ``revision`` are the session state the server held when it
    accepted the command: the session acts on a command only in the status it
    was accepted in (session/operator_commands.py), so a Resume clicked just
    before the keyboard resumed can never fire in the next trial. Defaulted to
    "paused" — the only status that accepted commands before 2.17 — for a
    command built in code."""

    request_id: str
    name: str
    status: str = "paused"
    revision: int = 0


@dataclass(frozen=True)
class _Controls:
    """What the session said it will act on, beside the status it said it in:
    the names it accepts, and why it refuses each other one. ``available``
    None means the snapshot said nothing (a state built without the session),
    and the status's allow-set alone decides."""

    available: frozenset[str] | None = None
    refusals: Mapping[str, str] | None = None


def _published_controls(state: Mapping[str, Any]) -> _Controls:
    """The session's ``controls`` block from a state, as the server keeps it.

    A block that is present but malformed is a bug in the publisher, and is
    raised: a server that took it for "nothing said" would pass on commands
    the session just said it refuses."""
    block = state.get("controls")
    if block is None:
        return _Controls()
    if not isinstance(block, Mapping) or not isinstance(block.get("available"), list):
        raise ValueError(f"a state's controls must carry an 'available' list; got {block!r}")
    refusals = block.get("refused") or {}
    if not isinstance(refusals, Mapping):
        raise ValueError(f"a state's controls 'refused' must be a mapping; got {refusals!r}")
    return _Controls(
        available=frozenset(str(name) for name in block["available"]),
        refusals={str(k): str(v) for k, v in refusals.items()},
    )


class LiveMonitorController:
    """Parent-side lifecycle and IPC facade."""

    def __init__(self, *, port: int = 0, auto_open: bool = True) -> None:
        ctx = mp.get_context("spawn")
        # The operator's stream switches (STREAMS, in that order), shared with
        # the server child, which sets them; see the block above STREAMS. Both
        # on until set_stream says otherwise (the rig's live_monitor.gaze_traces
        # and .camera, before start()).
        self._streams: Any = ctx.RawArray(ctypes.c_bool, [True] * len(STREAMS))
        self._updates: Any = ctx.Queue(maxsize=1)
        # The camera's own one-slot queue, beside the state's: a frame reaches
        # the page without a state publish, and a newer frame replaces one the
        # child has not collected yet (publish_camera).
        self._camera: Any = ctx.Queue(maxsize=1)
        self._commands: Any = ctx.Queue(maxsize=64)
        # The session's acknowledgements of those commands, on a one-slot
        # queue of their own like the camera's: the newest record replaces an
        # unread one, so an acknowledgement reaches the page mid-trial without
        # a state publish (publish_commands).
        self._acks: Any = ctx.Queue(maxsize=1)
        # Tracker settings from the page, kept apart from the commands: a
        # setting is applied where it lands, even mid-procedure, and never
        # taken for a pause-menu choice.
        self._settings: Any = ctx.Queue(maxsize=64)
        # What was taken off that queue and not yet handed to the session.
        self._pending_settings: list[tuple[str, object]] = []
        self._pending_requests: list[CameraRequest] = []
        self._ready: Any = ctx.Queue(maxsize=1)
        # --- Trial view (live_monitor/gaze.py, task/schematic.py) ----------
        # Two more channels: the picture of the trial that is about to run,
        # published once at its start, and batches of gaze samples while it
        # runs. Neither waits for the child (publish_trial, publish_gaze).
        self._trial: Any = ctx.Queue(maxsize=_TRIAL_VIEWS_QUEUED)
        self._gaze: Any = ctx.Queue(maxsize=1)
        # The running trial's phase and live values (live_monitor/
        # trial_state.py): one slot, the newest state supersedes an unread
        # one at the source (publish_trial_state answers False when full).
        self._trial_state: Any = ctx.Queue(maxsize=1)
        self._trial_state_down_reported = False
        self._gaze_down_reported = False
        self._trial_full_reported = False
        # --- end Trial view -------------------------------------------------
        self._stop: Any = ctx.Event()
        self._port = port
        self._auto_open = auto_open
        self._token = secrets.token_urlsafe(32)
        self._process: Any | None = None
        self.url: str | None = None
        # Said once, not once per frame: publish_camera runs fifteen times a
        # second while the image is live.
        self._camera_down_reported = False

    def start(self, timeout_s: float = 20.0) -> str:
        """Spawn the server and wait for it to bind.

        The timeout is generous on purpose: it exists to catch a server that
        will never start, not to race a cold interpreter. A spawned child
        re-imports pydantic before it can bind, which on a loaded machine is
        seconds, and a session that refused to start because an import was
        slow would be a worse failure than the one this guards against.
        """
        if self._process is not None:
            assert self.url is not None
            return self.url
        process = mp.get_context("spawn").Process(
            target=_serve,
            args=(
                self._updates,
                self._camera,
                self._commands,
                self._acks,
                self._settings,
                self._ready,
                self._stop,
                self._token,
                self._port,
                self._trial,
                self._gaze,
                self._streams,
                self._trial_state,
            ),
            name="alhazen-live-monitor",
            daemon=True,
        )
        self._process = process
        process.start()
        try:
            result = self._ready.get(timeout=timeout_s)
        except queue.Empty as e:
            # Say which failure this was. A child that is still running and
            # has not bound is a different problem from one that died on
            # import, and the two need different things looked at.
            fate = (
                "it is still running"
                if process.is_alive()
                else f"it exited with code {process.exitcode}"
            )
            self.stop()
            raise SessionError(
                f"live monitor server did not start within {timeout_s:g} seconds ({fate})"
            ) from e
        if "error" in result:
            self.stop()
            raise SessionError(f"live monitor server failed to start: {result['error']}")
        self.url = f"http://127.0.0.1:{result['port']}/?token={self._token}"
        # Start the gaze channel's feeder thread now, outside any trial: a
        # multiprocessing queue starts that thread on its first put, and a
        # thread start is not work for the middle of a trial's frames. An
        # empty batch adds no sample.
        self._gaze.put_nowait([])
        # The same for the trial-state channel; the child skips the None.
        self._trial_state.put_nowait(None)
        if self._auto_open and not webbrowser.open(self.url, new=1):
            log.warning("could not open live monitor browser; open %s", self.url)
        return self.url

    # --- Live stream switches --------------------------------------------

    def gaze_traces_on(self) -> bool:
        """Whether the Trial view's gaze traces are on. Read on every frame
        (GazeFeed), so it is one shared byte and nothing else."""
        return bool(self._streams[0])

    def camera_on(self) -> bool:
        """Whether the eye camera is on: frames are read and sent only then."""
        return bool(self._streams[1])

    def set_stream(self, name: str, on: bool) -> None:
        """Switch one stream (STREAMS) on or off from the session's side: how
        the session starts it, from the rig. The page switches it through
        the server; whichever wrote last holds."""
        if name not in STREAMS:
            raise ValueError(f"unknown live monitor stream {name!r}; expected one of {STREAMS}")
        self._streams[STREAMS.index(name)] = bool(on)

    def streams(self) -> dict[str, bool]:
        """Both switches by name (STREAMS), as every state publish carries them."""
        return {name: bool(self._streams[i]) for i, name in enumerate(STREAMS)}

    def publish(self, state: dict[str, Any]) -> None:
        """Replace any unread snapshot; monitoring must never block a session."""
        if self._process is not None and not self._process.is_alive():
            log.error("live monitor process exited; the experiment will continue without it")
            return
        # One serialisation, not two plus a pickle: the queue carries the
        # JSON the child is going to send anyway, with the revision beside it
        # so the child can answer long-polls without parsing it.
        snapshot = (
            int(state.get("revision", 0)),
            str(state.get("status", "")),
            _published_controls(state),
            # The switches as they stand now, so a page that did not flip them
            # (a second tab, the dashboard's frame) shows them right.
            json.dumps({**state, "streams": self.streams()}, default=str),
        )
        try:
            self._updates.put_nowait(snapshot)
            return
        except queue.Full:
            pass
        # Replace the unread one. A snapshot put a moment ago can still be in
        # the queue's feeder thread, not yet in the pipe, where get_nowait
        # cannot see it — and then the NEWER snapshot was the one dropped,
        # every time two publishes came back to back (a procedure's last
        # report and its end; the end and the pause that follows). The wait
        # is for that thread, a millisecond or so, bounded by REPLACE_WAIT_S.
        with suppress(queue.Empty):
            self._updates.get(timeout=REPLACE_WAIT_S)
        try:
            self._updates.put_nowait(snapshot)
        except queue.Full:
            log.warning("live monitor update queue remained full; dropping revision")

    def publish_camera(
        self,
        pixels: Any,
        t: float,
        eyes: Sequence[Mapping[str, Any]] | None = None,
        grey: Mapping[str, Any] | None = None,
        rgb: Any = None,
    ) -> None:
        """Replace any unread camera frame with this one.

        The camera travels on its own channel so the page can redraw the image
        alone. A state publish carries a session's worth of JSON and makes the
        page rebuild every panel, which is why an image sent that way moved
        about once a second; a frame here is its bytes, its size and its time.
        Like publish(), it never blocks the session: an unread frame is
        replaced by the newer one, the only frame worth drawing.

        ``pixels`` is the tracker's frame, 8-bit grey of shape (height,
        width). Anything else is refused: the page draws one byte per pixel,
        and a frame laid out otherwise would come out as noise, not as an
        error.

        ``eyes`` is where the tracker found each eye in this frame, as the
        page draws them (session/eyetracker.py ``eye_markers``): an empty
        list when it found none, None when the tracker cannot say. They
        travel with the frame, never in a state publish, so a circle is
        always drawn on the picture it was read with. Markers that cannot be
        written as JSON (a NaN position) are refused for the same reason a
        mis-shaped frame is.

        ``rgb`` is the same frame in colour, 8-bit of shape (height, width,
        3), from a tracker whose image has colours that mean something (the
        EyeLink Host PC's palette and overlays). It travels beside the grey
        frame, never instead of it: a page that does not ask for colour is
        served the grey bytes it always was.

        ``grey`` is the frame's grey levels (session/eyetracker.py
        ``grey_record``), or None from a tracker that measures none. They
        travel with the frame as the markers do, and are refused on the same
        terms.
        """
        if self._process is not None and not self._process.is_alive():
            if not self._camera_down_reported:
                log.error("live monitor process exited; camera frames are no longer sent")
                self._camera_down_reported = True
            return
        if not self.camera_on():
            # Switched off: no copy of the pixels and nothing on the channel.
            # The session's own check (EyeTrackerMonitor.stream_camera) means
            # a frame is not even read; this keeps any other caller honest.
            return
        shape = tuple(getattr(pixels, "shape", ()))
        if len(shape) != 2 or str(getattr(pixels, "dtype", "")) != "uint8":
            raise ValueError(
                "a camera frame is 8-bit grey of shape (height, width); got dtype "
                f"{getattr(pixels, 'dtype', type(pixels).__name__)} and shape {shape}"
            )
        height, width = int(shape[0]), int(shape[1])
        markers: str | None = None
        if eyes is not None:
            try:
                # Compact and ASCII, because it is sent as an HTTP header.
                markers = json.dumps(list(eyes), allow_nan=False, separators=(",", ":"))
            except (TypeError, ValueError) as e:
                raise ValueError(f"a camera frame's eye markers must be finite JSON: {e}") from e
        levels: str | None = None
        if grey is not None:
            try:
                levels = json.dumps(dict(grey), allow_nan=False, separators=(",", ":"))
            except (TypeError, ValueError) as e:
                raise ValueError(f"a camera frame's grey levels must be finite JSON: {e}") from e
        colour: bytes | None = None
        if rgb is not None:
            rgb_shape = tuple(getattr(rgb, "shape", ()))
            if rgb_shape != (height, width, 3) or str(getattr(rgb, "dtype", "")) != "uint8":
                raise ValueError(
                    "a camera frame's colour is 8-bit RGB of shape (height, width, 3) matching "
                    f"its grey frame {shape}; got dtype "
                    f"{getattr(rgb, 'dtype', type(rgb).__name__)} and shape {rgb_shape}"
                )
            colour = rgb.tobytes()
        frame: _CameraFrame = (
            width,
            height,
            float(t),
            pixels.tobytes(),
            markers,
            levels,
            colour,
        )
        try:
            self._camera.put_nowait(frame)
            return
        except queue.Full:
            pass
        # The child has not collected the previous frame: take it back and put
        # this one in its place. If the child collected it in between, the slot
        # is already free and the put below succeeds.
        with suppress(queue.Empty):
            self._camera.get_nowait()
        try:
            self._camera.put_nowait(frame)
        except queue.Full:
            # The slot refilled in that instant, with a frame at most a
            # fifteenth of a second older than this one; the next frame
            # replaces it.
            log.debug("camera frame dropped: the queue refilled while it was being replaced")

    # --- Trial view ------------------------------------------------------

    def publish_trial(self, view: dict[str, Any]) -> None:
        """Hand the server the picture of the trial about to run.

        Called once per trial, before its first frame (session/runner.py).
        Like publish(), it never blocks. Not a replace-in-one-slot like the
        camera's: a multiprocessing queue cannot take back an item its feeder
        thread has not yet written, so a replace could lose the NEWEST
        picture. The channel holds a few instead, the child keeps the last
        one it takes off, and a full channel (a child that stopped taking
        them) drops the picture being offered.
        """
        if self._process is not None and not self._process.is_alive():
            return
        try:
            self._trial.put_nowait(json.dumps(view, allow_nan=False))
        except queue.Full:
            # The child has not taken the last several pictures, so the page
            # is showing an old trial. Said once in the session log (the page
            # cannot be told: it is the child that stopped), and the next
            # trial's picture tries again.
            if not self._trial_full_reported:
                log.warning(
                    "live monitor: trial %s's picture not sent, the server has not collected "
                    "the last %d; the Trial view shows an older trial until it does",
                    view.get("trial_index"),
                    _TRIAL_VIEWS_QUEUED,
                )
                self._trial_full_reported = True
            return
        self._trial_full_reported = False

    def publish_gaze(self, samples: list[tuple[int, float, float | None, float | None]]) -> bool:
        """Offer a batch of gaze samples (live_monitor/gaze.py ``GazeSample``).

        True when the batch was taken, False when the child has not collected
        the previous one: the caller keeps the samples and offers them again
        with the next batch. Never blocks, and never raises for a full slot.
        A dead child takes nothing, so True — there is nobody to keep them
        for — and says so once. With the gaze traces switched off nothing is
        sent either, and True for the same reason.
        """
        if not self.gaze_traces_on():
            return True
        if self._process is not None and not self._process.is_alive():
            if not self._gaze_down_reported:
                log.error("live monitor process exited; gaze is no longer sent")
                self._gaze_down_reported = True
            return True
        try:
            self._gaze.put_nowait(samples)
        except queue.Full:
            return False
        return True

    def publish_trial_state(self, state: TrialState) -> bool:
        """Offer the running trial's phase and live values
        (live_monitor/trial_state.py ``TrialState``, a small tuple: the child
        serialises it). True when taken, False when the child has not
        collected the previous one: the feed keeps its state dirty and offers
        the newer one next time, so states coalesce rather than queue. Never
        blocks. A dead child takes nothing, so True, said once."""
        if self._process is not None and not self._process.is_alive():
            if not self._trial_state_down_reported:
                log.error("live monitor process exited; the trial's phase is no longer sent")
                self._trial_state_down_reported = True
            return True
        try:
            self._trial_state.put_nowait(state)
        except queue.Full:
            return False
        return True

    # --- end Trial view --------------------------------------------------

    def poll_commands(self) -> list[LiveMonitorCommand]:
        commands: list[LiveMonitorCommand] = []
        while True:
            try:
                item = self._commands.get_nowait()
            except queue.Empty:
                return commands
            commands.append(
                LiveMonitorCommand(
                    request_id=item["request_id"],
                    name=item["name"],
                    status=item["status"],
                    revision=item["revision"],
                )
            )

    def publish_commands(self, records: Sequence[Mapping[str, Any]]) -> None:
        """Replace any unread acknowledgement record with this one.

        ``records`` is the session's newest acknowledgements, oldest first
        (session/operator_commands.py), the same list a state publish carries
        as ``commands``. Sent on its own one-slot channel so the page learns
        that a Reward clicked mid-trial was taken without waiting for the
        trial to end; never blocks, like publish()."""
        if self._process is not None and not self._process.is_alive():
            return
        payload = json.dumps(list(records), default=str)
        try:
            self._acks.put_nowait(payload)
            return
        except queue.Full:
            pass
        with suppress(queue.Empty):
            self._acks.get_nowait()
        try:
            self._acks.put_nowait(payload)
        except queue.Full:
            # Refilled in between with an older record; the next
            # acknowledgement, or the next state publish, carries this one.
            log.debug("acknowledgement record dropped: the queue refilled while being replaced")

    def poll_settings(self) -> list[tuple[str, object]]:
        """The tracker settings the page sent since the last call, oldest
        first: the numeric requests every page has sent since 2.x."""
        self._drain_tracker_queue()
        settings, self._pending_settings = self._pending_settings, []
        return settings

    def poll_camera_requests(self) -> list[CameraRequest]:
        """The named camera-setup requests the page sent since the last call,
        oldest first (session/camera_setup.py)."""
        self._drain_tracker_queue()
        requests, self._pending_requests = self._pending_requests, []
        return requests

    def _drain_tracker_queue(self) -> None:
        """Both kinds of tracker request share one queue, so the session sees
        them in the order they were clicked within each kind."""
        while True:
            try:
                item = self._settings.get_nowait()
            except queue.Empty:
                return
            if "action" in item:
                self._pending_requests.append(
                    CameraRequest(
                        action=item["action"],
                        request_id=item["request_id"],
                        value=item.get("value"),
                        generation=item.get("generation"),
                        phase=item.get("phase"),
                        eye=item.get("eye"),
                        geometry=item.get("geometry"),
                    )
                )
            else:
                self._pending_settings.append((item["setting"], item["value"]))

    def save(self, figures_dir: Path, state: dict[str, Any]) -> None:
        # Written as UTF-8 explicitly, never in whatever the platform prefers:
        # the page declares that charset and carries µ, Δ and — in its own
        # labels, and `write_text` on Windows defaults to cp1252, which cannot
        # encode them. A saved figure that only exists on Linux is not a
        # record.
        figures_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state, indent=2, sort_keys=True, default=str)
        # SAVED_STATE and SAVED_PAGE: the names 2.0 gave these two files.
        state_path = figures_dir / SAVED_STATE
        state_path.write_text(payload + "\n", encoding="utf-8")
        page = page_html(payload)
        (figures_dir / SAVED_PAGE).write_text(page, encoding="utf-8")

    def alive(self) -> bool:
        return bool(self._process is not None and self._process.is_alive())

    def stop(self, timeout_s: float = 2.0) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        self._stop.set()
        process.join(timeout_s)
        if process.is_alive():
            process.terminate()
            process.join(timeout_s)


def start_live_streams(controller: Any, cfg: LiveMonitorConfig) -> None:
    """Set the live monitor's two switchable streams as the rig starts them
    (live_monitor.gaze_traces, .camera), before its server starts. Looked up
    like publish_trial: a stand-in controller without switches is left as it
    is, streaming whatever it streams."""
    set_stream = getattr(controller, "set_stream", None)
    if set_stream is None:
        return
    set_stream(GAZE_TRACES, cfg.gaze_traces)
    set_stream(EYE_CAMERA, cfg.camera)


class _State:
    """The child's copy of the latest snapshot, as (revision, JSON text).

    Held as text rather than as a dict: the parent already serialised it, and
    the child's only job with it is to write it to a socket.
    """

    def __init__(self) -> None:
        self.revision = 0
        # Kept beside the payload rather than parsed back out of it: this is
        # the server's authorization boundary (a command passes only in a
        # status that allows it, and only if the session said it will act on
        # it), and it should not depend on re-reading JSON.
        self.status = "starting"
        self.controls = _Controls()
        self.payload = json.dumps({"revision": 0, "status": "starting"})
        self.condition = threading.Condition()

    def set(self, revision: int, status: str, controls: _Controls, payload: str) -> None:
        with self.condition:
            self.revision = revision
            self.status = status
            self.controls = controls
            self.payload = payload
            self.condition.notify_all()

    def admit(self, name: str) -> tuple[str | None, str, int]:
        """Whether a command may pass now: (refusal or None, status, revision),
        read together under the lock so the stamp a command carries is the
        state it was judged against."""
        with self.condition:
            refusal = status_refusal(name, self.status)
            available = self.controls.available
            if refusal is None and available is not None and name not in available:
                refusal = (self.controls.refusals or {}).get(
                    name, "the session does not accept this command now"
                )
            return refusal, self.status, self.revision

    def wait_after(self, revision: int, timeout: float = 15.0) -> str:
        with self.condition:
            if self.revision <= revision:
                self.condition.wait(timeout)
            return self.payload


# A camera frame as it crosses to the server child: ``(width, height, t,
# pixels, eyes, grey)``. Its size, the session time it was read at, one grey
# byte per pixel (row-major, top row first), the eye markers as JSON text, or
# None when the tracker cannot say where the eyes are, and the frame's grey
# levels as JSON text, or None when the tracker measures none.
# Last, the same frame as RGB bytes (three per pixel), or None for a tracker
# whose image is grey only.
_CameraFrame = tuple[int, int, float, bytes, "str | None", "str | None", "bytes | None"]


class _AckState:
    """The child's newest acknowledgement record (JSON text), numbered so a
    page can ask for the record after the one it already has."""

    def __init__(self) -> None:
        self.seq = 0
        self.payload = "[]"
        self.condition = threading.Condition()

    def set(self, payload: str) -> None:
        with self.condition:
            self.seq += 1
            self.payload = payload
            self.condition.notify_all()

    def wait_after(self, seq: int, timeout: float) -> tuple[int, str] | None:
        with self.condition:
            if self.seq <= seq:
                self.condition.wait(timeout)
            if self.seq <= seq:
                return None
            return self.seq, self.payload


class _CameraState:
    """The child's newest camera frame (``_CameraFrame``), numbered so a page
    can ask for the frame after the one it already drew."""

    def __init__(self) -> None:
        self.seq = 0
        self.frame: _CameraFrame | None = None
        self.condition = threading.Condition()

    def set(self, frame: _CameraFrame) -> None:
        with self.condition:
            self.seq += 1
            self.frame = frame
            self.condition.notify_all()

    def forget(self) -> None:
        """Drop the newest frame (the eye camera was switched off), so a page
        opened later is not handed an old picture as if it were current. The
        numbering goes on from where it was."""
        with self.condition:
            self.frame = None

    def wait_after(self, seq: int, timeout: float) -> tuple[int, _CameraFrame] | None:
        """The newest frame and its number if it is newer than ``seq``,
        waiting up to ``timeout`` seconds for one; None when none came."""
        with self.condition:
            if self.seq <= seq:
                self.condition.wait(timeout)
            if self.frame is None or self.seq <= seq:
                return None
            return self.seq, self.frame


# --- Trial view (child side) --------------------------------------------

# How many trial pictures wait for the child: far more than trials can start
# between two of its reads (it takes them as they come, on its own thread).
_TRIAL_VIEWS_QUEUED = 8


class _TrialViewState:
    """The child's newest trial picture, as JSON text, numbered."""

    def __init__(self) -> None:
        self.seq = 0
        self.payload: str | None = None
        self.condition = threading.Condition()

    def set(self, payload: str) -> None:
        with self.condition:
            self.seq += 1
            self.payload = payload
            self.condition.notify_all()

    def wait_after(self, seq: int, timeout: float) -> tuple[int, str] | None:
        with self.condition:
            if self.seq <= seq:
                self.condition.wait(timeout)
            if self.payload is None or self.seq <= seq:
                return None
            return self.seq, self.payload


# How many gaze samples the child keeps: ten seconds at the feed's 60 Hz,
# more than any trail the page draws, so a page that reloads mid-trial gets
# the trial's trail back.
_GAZE_KEPT = 600


class _GazeState:
    """The child's recent gaze samples, each numbered, oldest dropped first."""

    def __init__(self, kept: int = _GAZE_KEPT) -> None:
        self.seq = 0
        self.samples: deque[tuple[int, Any]] = deque(maxlen=kept)
        self.condition = threading.Condition()

    def add(self, batch: Sequence[Any]) -> None:
        with self.condition:
            for sample in batch:
                self.seq += 1
                self.samples.append((self.seq, sample))
            self.condition.notify_all()

    def wait_after(self, seq: int, timeout: float) -> dict[str, Any] | None:
        """The samples numbered after ``seq``, waiting up to ``timeout`` for
        one; None when none came. ``missed`` counts those already dropped."""
        with self.condition:
            if self.seq <= seq:
                self.condition.wait(timeout)
            if self.seq <= seq:
                return None
            newer = [sample for number, sample in self.samples if number > seq]
            oldest = self.samples[0][0] if self.samples else self.seq + 1
            return {
                "seq": self.seq,
                "missed": max(0, oldest - seq - 1),
                "samples": [list(sample) for sample in newer],
            }


class _TrialStateState:
    """The child's newest trial state (phase and live values), numbered.
    Kept as the tuple the session sent; turned into JSON when a page asks."""

    def __init__(self) -> None:
        self.seq = 0
        self.state: TrialState | None = None
        self.condition = threading.Condition()

    def set(self, state: TrialState | None) -> None:
        if state is None:  # the controller's start-up put, not a state
            return
        with self.condition:
            self.seq += 1
            self.state = state
            self.condition.notify_all()

    def wait_after(self, seq: int, timeout: float) -> dict[str, Any] | None:
        with self.condition:
            if self.seq <= seq:
                self.condition.wait(timeout)
            if self.state is None or self.seq <= seq:
                return None
            return state_payload(self.seq, self.state)


# --- end Trial view (child side) ----------------------------------------


def _query_params(query: str) -> dict[str, list[str]]:
    """A request's query string, parsed once, with every value of every key.

    Blank values are kept (``after=``) so that the checks below see them and
    refuse them, rather than the parser dropping them without a word.
    """
    return parse_qs(query, keep_blank_values=True)


def _query_int(params: dict[str, list[str]], name: str, default: int) -> int:
    """An integer query parameter, or ``default`` when it is absent.

    A value that is present but not an integer, or a name given twice, raises
    ValueError: the page sends these itself, so a malformed one is a bug to
    report (the caller answers 400), not to guess around. Every integer
    parameter goes through here, so all of them follow that one rule.
    """
    values = params.get(name)
    if values is None:
        return default
    if len(values) != 1:
        raise ValueError(f"{name} was given {len(values)} times")
    return int(values[0])


def _valid_request_id(request_id: object) -> bool:
    """Whether a POST's request id can be remembered for deduplication.

    It must be a string: a JSON list or object is unhashable, and looking it
    up in the memory of seen ids would raise TypeError outside any handler
    and kill the request's thread. It must be short, so a remembered id costs
    a bounded amount of memory, and non-empty, so it identifies something.
    """
    return isinstance(request_id, str) and 0 < len(request_id) <= _MAX_REQUEST_ID_CHARS


class _RecentRequestIds:
    """The request ids one queue has already accepted, oldest first.

    A browser can send the same click twice (a retry after a lost response),
    and the id is how the server forwards it only once. Each queue has its
    own instance, so a command and a tracker setting that happen to share an
    id never block each other. Only the most recent ``limit`` ids are kept,
    the oldest forgotten first, so memory stays bounded however long the
    session runs.

    Handler threads run concurrently, so the check and the record happen
    under one lock: two copies of one click arriving together still reach
    the queue once.
    """

    def __init__(self, limit: int = _REMEMBERED_REQUEST_IDS) -> None:
        self._limit = limit
        # A dict rather than a set: it keeps insertion order, which is what
        # lets the oldest id be the one forgotten.
        self._ids: dict[str, None] = {}
        self._lock = threading.Lock()

    def forward_once(self, request_id: str, put: Callable[[], None]) -> None:
        """Call ``put`` unless this id was forwarded before.

        If ``put`` raises (a full queue), the id is not recorded, so the
        page's retry of the same click is forwarded once there is room.
        """
        with self._lock:
            if request_id in self._ids:
                return
            put()
            self._ids[request_id] = None
            if len(self._ids) > self._limit:
                del self._ids[next(iter(self._ids))]


class _BadBody(Exception):
    """A POST body the server refuses, with the status and reason to answer."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# The longest a camera request may be held open waiting for a newer frame.
# The page asks for two seconds: an idle camera (a session running trials,
# when no frames are read) then costs a request every two seconds. The cap
# keeps a request that asks for more from parking a server thread for minutes.
_CAMERA_WAIT_MAX_MS = 5000


def _serve(
    updates: Any,
    camera_updates: Any,
    commands: Any,
    acks_in: Any,
    settings: Any,
    ready: Any,
    stop: Any,
    token: str,
    port: int,
    trial_updates: Any = None,
    gaze_updates: Any = None,
    streams: Any = None,
    trial_state_updates: Any = None,
) -> None:
    # A stop (Ctrl-C, or the dashboard's Stop) interrupts the whole process
    # group. The session ends this server through `stop`; an interrupt here
    # would only print a traceback over the session's own last line.
    with suppress(ValueError, OSError):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    state = _State()
    camera = _CameraState()
    acks = _AckState()
    # Trial view: the picture of the running trial, and its gaze.
    trial_view = _TrialViewState()
    gaze = _GazeState()
    trial_state = _TrialStateState()
    # One memory of accepted request ids per queue (see _RecentRequestIds).
    seen_commands = _RecentRequestIds()
    seen_settings = _RecentRequestIds()
    # The token as bytes, once. secrets.compare_digest refuses a str holding
    # non-ASCII characters, and a header or a decoded query value may hold
    # anything; bytes compare whatever they hold.
    token_bytes = token.encode("utf-8")

    def token_matches(candidate: str | None) -> bool:
        """Whether a presented token is the session's. Compared in constant
        time, so how long a refusal takes says nothing about how much of a
        guess was right."""
        return candidate is not None and secrets.compare_digest(
            candidate.encode("utf-8"), token_bytes
        )

    def stream_switches() -> dict[str, bool]:
        """The operator's stream switches by name; both on for a caller that
        shares none (an older controller's arguments)."""
        if streams is None:
            return dict.fromkeys(STREAMS, True)
        return {name: bool(streams[i]) for i, name in enumerate(STREAMS)}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path, _, query = self.path.partition("?")
            params = _query_params(query)
            if path == "/":
                self._send(
                    HTTPStatus.OK,
                    page_html("null"),
                    "text/html; charset=utf-8",
                )
                return
            if path == "/api/state":
                if not self._authorized(params):
                    return
                # Refused like the camera's parameters, not ignored: a
                # revision the server could not read used to be taken as 0,
                # which hid a page bug behind an answer that looked right.
                try:
                    revision = _query_int(params, "revision", 0)
                except ValueError:
                    self._send(HTTPStatus.BAD_REQUEST, "revision must be an integer", "text/plain")
                    return
                payload = state.wait_after(revision)
                self._send(HTTPStatus.OK, payload, "application/json")
                return
            if path == "/api/streams":
                if not self._authorized(params):
                    return
                self._send(HTTPStatus.OK, json.dumps(stream_switches()), "application/json")
                return
            if path == "/api/camera":
                if not self._authorized(params):
                    return
                try:
                    after = _query_int(params, "after", 0)
                    wait_ms = _query_int(params, "wait_ms", 2000)
                except ValueError:
                    self._send(
                        HTTPStatus.BAD_REQUEST, "after and wait_ms must be integers", "text/plain"
                    )
                    return
                wait_s = min(max(wait_ms, 0), _CAMERA_WAIT_MAX_MS) / 1000.0
                newest = camera.wait_after(after, wait_s)
                if newest is None:
                    # Nothing newer than the frame the page already drew: no
                    # frames are being read (the session is running trials),
                    # or none has arrived yet. The page asks again.
                    self._send_bytes(HTTPStatus.NO_CONTENT, b"", "application/octet-stream")
                    return
                seq, (width, height, t, pixels, eyes, grey, colour) = newest
                # Colour only for a page that asks for it and a frame that
                # has it; everything else is the grey frame, as before.
                if colour is not None and params.get("format", [""])[0] == "rgb":
                    pixels, frame_format = colour, "rgb8"
                else:
                    frame_format = "gray8"
                frame_headers = {
                    "X-Frame-Format": frame_format,
                    "X-Frame-Seq": str(seq),
                    "X-Frame-Width": str(width),
                    "X-Frame-Height": str(height),
                    "X-Frame-Time": f"{t:.3f}",
                }
                # Where the tracker found each eye in THIS frame, so the page
                # draws its circles on the picture they were read with. Left
                # out altogether when the tracker cannot say: the page then
                # draws no markers, which is not the same as "no eye found"
                # (an empty list).
                if eyes is not None:
                    frame_headers["X-Frame-Eyes"] = eyes
                # The frame's grey levels, beside the markers and on the
                # same terms.
                if grey is not None:
                    frame_headers["X-Frame-Grey"] = grey
                self._send_bytes(HTTPStatus.OK, pixels, "application/octet-stream", frame_headers)
                return
            # Long-polled channels, each answered like the camera: 204 when
            # nothing newer came in time. [workstream B] /api/commands carries
            # the session's acknowledgements; [trial view] /api/trial the
            # picture of the running trial and /api/gaze its gaze samples;
            # /api/trial_state the running trial's phase and live values.
            if path in ("/api/commands", "/api/trial", "/api/gaze", "/api/trial_state"):
                if not self._authorized(params):
                    return
                try:
                    after = _query_int(params, "after", 0)
                    wait_ms = _query_int(params, "wait_ms", 2000)
                except ValueError:
                    self._send(
                        HTTPStatus.BAD_REQUEST, "after and wait_ms must be integers", "text/plain"
                    )
                    return
                wait_s = min(max(wait_ms, 0), _CAMERA_WAIT_MAX_MS) / 1000.0
                if path == "/api/commands":
                    record = acks.wait_after(after, wait_s)
                    if record is None:
                        self._send_bytes(HTTPStatus.NO_CONTENT, b"", "application/json")
                        return
                    seq, payload = record
                    body = f'{{"seq": {seq}, "commands": {payload}}}'
                    self._send(HTTPStatus.OK, body, "application/json")
                    return
                if path == "/api/trial":
                    newest_view = trial_view.wait_after(after, wait_s)
                    if newest_view is None:
                        self._send_bytes(HTTPStatus.NO_CONTENT, b"", "application/json")
                        return
                    seq, payload = newest_view
                    self._send_bytes(
                        HTTPStatus.OK,
                        payload.encode(),
                        "application/json",
                        {"X-Trial-Seq": str(seq)},
                    )
                    return
                if path == "/api/trial_state":
                    newest_state = trial_state.wait_after(after, wait_s)
                    if newest_state is None:
                        self._send_bytes(HTTPStatus.NO_CONTENT, b"", "application/json")
                        return
                    self._send(
                        HTTPStatus.OK, json.dumps(newest_state, allow_nan=False), "application/json"
                    )
                    return
                newer = gaze.wait_after(after, wait_s)
                if newer is None:
                    self._send_bytes(HTTPStatus.NO_CONTENT, b"", "application/json")
                    return
                self._send(HTTPStatus.OK, json.dumps(newer, allow_nan=False), "application/json")
                return
            self._send(HTTPStatus.NOT_FOUND, "not found", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            if not token_matches(self.headers.get("X-Alhazen-Token")):
                self._send(HTTPStatus.FORBIDDEN, "forbidden", "text/plain")
                return
            if self.path == "/api/tracker":
                self._tracker_setting()
                return
            if self.path == "/api/stream":
                self._stream_switch()
                return
            if self.path != "/api/command":
                self._send(HTTPStatus.FORBIDDEN, "forbidden", "text/plain")
                return
            try:
                body = self._json_body()
            except _BadBody as refused:
                self._send(refused.status, refused.message, "text/plain")
                return
            try:
                name, request_id = body["name"], body["request_id"]
            except (KeyError, TypeError):
                self._send(HTTPStatus.BAD_REQUEST, "invalid command", "text/plain")
                return
            if not _valid_request_id(request_id):
                self._send(HTTPStatus.BAD_REQUEST, _REQUEST_ID_RULE, "text/plain")
                return
            # The type first: a JSON list or object is unhashable, and the
            # set lookup would raise instead of refusing it.
            if not isinstance(name, str) or name not in KNOWN_COMMANDS:
                self._send(HTTPStatus.BAD_REQUEST, "unknown command", "text/plain")
                return
            refusal, status, revision = state.admit(name)
            if refusal is not None:
                self._send(HTTPStatus.CONFLICT, refusal, "text/plain")
                return
            item = {"name": name, "request_id": request_id, "status": status, "revision": revision}
            try:
                seen_commands.forward_once(request_id, lambda: commands.put_nowait(item))
            except queue.Full:
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, "command queue full", "text/plain")
                return
            self._send(HTTPStatus.ACCEPTED, "accepted", "text/plain")

        def _stream_switch(self) -> None:
            """Switch one live stream on or off: ``{"stream": name, "on": bool}``.

            Accepted in every status, because it changes what the page is
            sent, never what the session does to the subject. Answers with
            both switches as they now stand. Setting a switch to what it
            already is changes nothing, so a retried click needs no request
            id. The session reads the switch itself (see STREAMS); the
            server's part is to stop serving what was switched off.
            """
            try:
                body = self._json_body()
            except _BadBody as refused:
                self._send(refused.status, refused.message, "text/plain")
                return
            try:
                name, on = body["stream"], body["on"]
            except (KeyError, TypeError):
                self._send(HTTPStatus.BAD_REQUEST, "invalid stream switch", "text/plain")
                return
            if streams is None:
                self._send(HTTPStatus.CONFLICT, "this server has no stream switches", "text/plain")
                return
            if not isinstance(name, str) or name not in STREAMS:
                self._send(HTTPStatus.BAD_REQUEST, f"unknown stream {name!r}", "text/plain")
                return
            if not isinstance(on, bool):
                self._send(HTTPStatus.BAD_REQUEST, "on must be true or false", "text/plain")
                return
            streams[STREAMS.index(name)] = on
            if name == EYE_CAMERA and not on:
                camera.forget()
            self._send(HTTPStatus.OK, json.dumps(stream_switches()), "application/json")

        def _tracker_setting(self) -> None:
            """A tracker setting from the page: the camera panel's iris size, IR
            intensity or pupil threshold.

            Refused unless it names a setting this server knows, with a whole
            number inside that setting's range, while the session is paused or
            a procedure runs. Deduplicated by request id, like a command.
            """
            try:
                body = self._json_body()
            except _BadBody as refused:
                self._send(refused.status, refused.message, "text/plain")
                return
            if isinstance(body, dict) and "action" in body:
                self._camera_request(body)
                return
            try:
                setting, value, request_id = body["setting"], body["value"], body["request_id"]
            except (KeyError, TypeError):
                self._send(HTTPStatus.BAD_REQUEST, "invalid tracker setting", "text/plain")
                return
            if not _valid_request_id(request_id):
                self._send(HTTPStatus.BAD_REQUEST, _REQUEST_ID_RULE, "text/plain")
                return
            bounds = _TRACKER_SETTINGS.get(setting) if isinstance(setting, str) else None
            if bounds is None:
                self._send(
                    HTTPStatus.BAD_REQUEST, f"unknown tracker setting {setting!r}", "text/plain"
                )
                return
            low, high = bounds
            # bool is an int in Python, and JSON's true must not become 1 px.
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                self._send(
                    HTTPStatus.BAD_REQUEST,
                    f"{setting} must be a whole number from {low} to {high}",
                    "text/plain",
                )
                return
            if state.status not in _SETTING_STATUSES:
                self._send(
                    HTTPStatus.CONFLICT,
                    "tracker settings can be changed only while paused or calibrating",
                    "text/plain",
                )
                return
            try:
                seen_settings.forward_once(
                    request_id,
                    lambda: settings.put_nowait(
                        {"setting": setting, "value": value, "request_id": request_id}
                    ),
                )
            except queue.Full:
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, "setting queue full", "text/plain")
                return
            self._send(HTTPStatus.ACCEPTED, "accepted", "text/plain")

        def _camera_request(self, body: dict[str, Any]) -> None:
            """POST /api/tracker with ``action``: one named camera-setup
            request. Only a name on the list passes (never a command string
            or a key), with the generation, phase and eye the page was
            showing, so the session can discard it if any moved on. Accepted
            means queued, not applied: the outcome comes back in the Camera
            panel's ``setup.outcomes``."""
            action, request_id = body.get("action"), body.get("request_id")
            if not _valid_request_id(request_id):
                self._send(HTTPStatus.BAD_REQUEST, _REQUEST_ID_RULE, "text/plain")
                return
            problem = _camera_request_problem(body)
            if problem is not None:
                self._send(HTTPStatus.BAD_REQUEST, problem, "text/plain")
                return
            if state.status not in _SETTING_STATUSES:
                self._send(
                    HTTPStatus.CONFLICT,
                    "the camera setup can be changed only while paused or calibrating",
                    "text/plain",
                )
                return
            item = {
                key: body.get(key)
                for key in (
                    "action",
                    "value",
                    "request_id",
                    "generation",
                    "phase",
                    "eye",
                    "geometry",
                )
            }
            try:
                seen_settings.forward_once(str(request_id), lambda: settings.put_nowait(item))
            except queue.Full:
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, "setting queue full", "text/plain")
                return
            log.debug("camera request %s queued (%s)", action, request_id)
            self._send(HTTPStatus.ACCEPTED, "queued", "text/plain")

        def _json_body(self) -> Any:
            """The POST body, parsed as JSON; raises _BadBody when it cannot be.

            The length is checked before anything is read. A negative one
            would make ``rfile.read`` read until the client closes the
            connection, parking this thread for as long as the client likes,
            and an unbounded one would buffer whatever the client sends.
            """
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as e:
                raise _BadBody(HTTPStatus.BAD_REQUEST, "Content-Length must be an integer") from e
            if length < 0:
                raise _BadBody(HTTPStatus.BAD_REQUEST, "Content-Length must not be negative")
            if length > _MAX_BODY_BYTES:
                raise _BadBody(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    f"a request body may be at most {_MAX_BODY_BYTES} bytes",
                )
            try:
                return json.loads(self.rfile.read(length))
            except ValueError as e:  # a JSONDecodeError or a UnicodeDecodeError
                raise _BadBody(HTTPStatus.BAD_REQUEST, "the request body is not JSON") from e

        def _authorized(self, params: dict[str, list[str]]) -> bool:
            # The page's GETs carry the token in the query (a long-poll URL
            # is simplest that way); the header is accepted as well. A token
            # given twice in the query is refused rather than one picked.
            query_tokens = params.get("token", [])
            query_token = query_tokens[0] if len(query_tokens) == 1 else None
            if token_matches(query_token) or token_matches(self.headers.get("X-Alhazen-Token")):
                return True
            self._send(HTTPStatus.FORBIDDEN, "forbidden", "text/plain")
            return False

        def _send(self, status: HTTPStatus, body: str, content_type: str) -> None:
            self._send_bytes(status, body.encode(), content_type)

        def _send_bytes(
            self,
            status: HTTPStatus,
            data: bytes,
            content_type: str,
            headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            # frame-ancestors: the experiment workspace (`alhazen dashboard`,
            # another loopback server, so another origin) embeds this page in
            # an iframe while the session runs. Local pages may frame it;
            # without the directive any page could, and a framed monitor with
            # a leaked token would put its pause-menu buttons under someone
            # else's overlay. `python run.py` from a terminal is unaffected:
            # the page is then the top-level document and no ancestor exists.
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "font-src data:; frame-ancestors 'self' http://127.0.0.1:* http://localhost:*",
            )
            # A camera frame's size and time ride in headers, so the body can
            # be the pixels alone; the page reads both from one response.
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            return

    class Server(ThreadingHTTPServer):
        # On Windows SO_REUSEADDR lets this bind a port another program is
        # listening on, and the two then share its connections at random.
        allow_reuse_address = sys.platform != "win32"

        def server_bind(self) -> None:
            """Bind without asking a name server who 127.0.0.1 is.

            ``HTTPServer.server_bind`` calls ``socket.getfqdn(host)`` to fill
            in a ``server_name`` this server never reads. That is a reverse
            DNS lookup, and on a machine with a slow or absent resolver — a
            macOS rig with no network, most of all — it blocks for tens of
            seconds while the experimenter waits for a live monitor that has
            already been told which port to use.
            """
            socketserver.TCPServer.server_bind(self)
            self.server_name = "127.0.0.1"
            self.server_port = self.server_address[1]

        def handle_error(self, request: Any, client_address: Any) -> None:
            """A page that closed or reloaded mid-response is not an error.

            The browser hangs up while a frame is being written (a tab closed,
            a reload, the monitor stopped), and socketserver would print that
            ConnectionResetError's traceback into the session's console. Any
            other failure is still reported.
            """
            if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
                return
            super().handle_error(request, client_address)

    try:
        server = Server(("127.0.0.1", port), Handler)
    except Exception as e:
        ready.put({"error": str(e)})
        return
    server.timeout = 0.2
    ready.put({"port": server.server_address[1]})

    def pump() -> None:
        while not stop.is_set():
            try:
                revision, status, controls, payload = updates.get(timeout=0.2)
            except queue.Empty:
                continue
            state.set(revision, status, controls, payload)

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()

    def pump_camera() -> None:
        while not stop.is_set():
            try:
                frame = camera_updates.get(timeout=0.2)
            except queue.Empty:
                continue
            camera.set(frame)

    # A thread of its own: a frame must not wait behind a state snapshot being
    # handed over, or the image would move at the state's pace again.
    camera_thread = threading.Thread(target=pump_camera, daemon=True)
    camera_thread.start()

    # The channels added after the camera's ([workstream B] acknowledgements,
    # the Trial view's picture and gaze) are pumped the camera's way, each on a
    # thread of its own so nothing waits behind a state snapshot being handed
    # over; one loop serves them all.
    def pump_slot(slot: Any, take: Callable[[Any], None]) -> None:
        while not stop.is_set():
            try:
                item = slot.get(timeout=0.2)
            except queue.Empty:
                continue
            take(item)

    for slot, take in (
        (acks_in, acks.set),
        (trial_updates, trial_view.set),
        (gaze_updates, gaze.add),
        (trial_state_updates, trial_state.set),
    ):
        if slot is not None:
            threading.Thread(target=pump_slot, args=(slot, take), daemon=True).start()
    # --- end Trial view ---------------------------------------------------
    # The session that started this child. If it dies without stopping it (it
    # was killed: SIGKILL, a dashboard's kill after a hung exit, Task Manager),
    # the child must not outlive it: an orphan would keep the port, the
    # session's inherited pipes and the resource tracker alive indefinitely.
    # None when _serve runs in the calling process (nothing to outlive).
    parent = mp.parent_process()
    while not stop.is_set():
        if parent is not None and not parent.is_alive():
            log.warning("live monitor: the session process is gone; stopping")
            break
        server.handle_request()
    server.server_close()


def live_monitor_state(
    *,
    revision: int,
    status: str,
    identity: dict[str, Any],
    trials: list[dict[str, Any]],
    events: list[dict[str, Any]],
    spec: LiveMonitorSpec,
    condition_fields: Sequence[str] = (),
    training: dict[str, Any] | None = None,
    message: str | None = None,
    max_rows: int | None = None,
    extra_panels: Sequence[dict[str, Any]] = (),
    on_invalid_panel: Callable[[str, str], None] | None = None,
    controls: Mapping[str, Any] | None = None,
    commands: Sequence[Mapping[str, Any]] = (),
    procedure: Mapping[str, Any] | None = None,
    calibration_routine: Mapping[str, Any] | None = None,
    has_eye_tracker: bool = True,
    choice_labels: Mapping[str, str] | None = None,
    answered_by_gaze: bool = False,
    devices: Sequence[Mapping[str, Any]] | None = None,
    gaze_traces: Any = None,
) -> dict[str, Any]:
    """Construct the stable wire shape consumed by the bundled frontend.

    Each panel travels with the data it draws, computed by
    :func:`alhazen.live_monitor.panels.panel_payload` over the *whole* session —
    never over the truncated echo below, or a long session's cumulative curve
    would start wherever the window happened to begin.

    ``condition_fields`` are the factors the paradigm varies, in the order the
    task names them. They colour the spatial panels and earn accuracy and
    landing panels of their own, so an experiment's own conditions appear on
    its live monitor without being declared twice.

    ``max_rows`` caps how many of the most RECENT trials and events travel as
    that echo. Every update serialises what it sends, so sending the whole
    history after every trial makes a session's publishing cost grow with the
    square of its length. The totals travel alongside as ``n_trials``/
    ``n_events``, and the state written at teardown is produced with no cap at
    all, so the saved copy is the complete record.

    ``extra_panels`` are panels whose data does not come from the trial
    records at all — a live analysis's receptive-field map, computed by the
    session process between trials (task/live.py), or the eye tracker's
    camera image and calibration results (session/eyetracker.py). Each entry
    arrives as a finished ``{"title", "section", "data"}`` payload in the
    same wire shapes panels.py produces, so the page draws them exactly like
    every other panel. Validated here, loudly: a malformed entry would
    otherwise render as a permanently and inexplicably blank card.

    A ``heatmap`` is checked in full
    (:func:`~alhazen.live_monitor.heatmap.check_heatmap`). What happens to
    one that fails depends on ``on_invalid_panel``:

    - ``None`` (the default): :class:`~alhazen.errors.SessionError`, naming
      the panel and the problem. A test or a tool that builds a state itself
      gets the exception, as from any other malformed input.
    - a callable: it is called with the panel's title and the problem, and
      the panel goes out as an ``error`` card that says what is wrong, in
      the live page and in the copy saved to ``figures/``. The session
      runner passes one, because a payload can turn malformed through its
      data (a flat surface's limits, a NaN) in the middle of a recording,
      and the live monitor is a view of the data, not the data: a broken
      panel must be loud, but must not end the session.

    ``controls`` is what the session will act on in this status (the
    operator buttons the page enables, and what the server lets through:
    session/operator_commands.py); ``commands`` its newest acknowledgements
    of the page's commands, oldest first. A state without ``controls``
    (built by a test or a tool) leaves the page's buttons off.

    ``procedure`` is the guide to the eye-tracker procedure the operator is
    in (session/procedure_guide.py: heading, instruction, eye line, step,
    outcome, failure, check), published as ``state["procedure"]``; None —
    the default, and the saved copy's — when there is none, and the page
    then shows no guide panel.

    ``calibration_routine`` is the manual/automated choice the page offers
    while paused or calibrating; None (the saved copy, a rig with no
    tracker) and the page offers none.

    ``has_eye_tracker`` says whether the session reads gaze (a simulated
    tracker counts): False leaves out the default gaze panels
    (``LiveMonitorSpec.resolved_panels``) and is published as
    ``state["has_eye_tracker"]`` for the page's keyboard-rig layout.
    ``choice_labels`` maps a raw response (a key, or a saccade's region) to
    the label a task's ``Choice`` gave it, collected from the trials so far;
    the responses panel shows them as display twins of the raw names.
    ``devices`` is the session's own summary of the devices it uses
    (devices/device_status.py), passed through as it is.

    ``answered_by_gaze`` says every trial so far was answered by eye alone;
    an empty responses panel then says that rather than waiting for a key.
    Each is handed on only when it says something (no tracker, some labels),
    so a spec or panel function without those arguments still works.

    ``gaze_traces`` is where the eye-trace panel reads each recent trial's
    gaze (live_monitor/traces.py ``TraceSource``; the runner's
    ``TraceStore``). None, a state built from records alone, leaves the
    default eye-trace panel out.
    """
    resolve_options: dict[str, Any] = {} if has_eye_tracker else {"has_eye_tracker": False}
    if gaze_traces is None:
        resolve_options["has_gaze_traces"] = False
    payload_options: dict[str, Any] = (
        {"choice_labels": dict(choice_labels)} if choice_labels else {}
    )
    if answered_by_gaze:
        payload_options["answered_by_gaze"] = True
    if gaze_traces is not None:
        payload_options["traces"] = gaze_traces
    for panel in extra_panels:
        missing = [key for key in ("title", "data") if key not in panel]
        if missing:
            raise SessionError(
                f"an extra live monitor panel is missing {missing}; each entry of "
                f"panels() must carry title and data (got keys {sorted(panel)})"
            )
    return {
        "revision": revision,
        "status": status,
        "identity": identity,
        "trials": trials if max_rows is None else trials[-max_rows:],
        "events": events if max_rows is None else events[-max_rows:],
        "n_trials": len(trials),
        "n_events": len(events),
        "panels": [
            *(
                {
                    **panel.model_dump(mode="json"),
                    "section": panel.resolved_section,
                    "data": panel_payload(panel, trials, events, **payload_options),
                }
                for panel in spec.resolved_panels(condition_fields, **resolve_options)
            ),
            # Extra panels last: the trial-record panels are the ones every
            # session has, and a reader scanning top-to-bottom meets the
            # familiar ones first. Defaulted section: the sidebar groups by
            # it, and an unfiled panel would vanish from every group. An
            # entry that names its own section (the eye tracker's do) keeps
            # it, because the entry's keys are spread second.
            # Through the same presentation pass as the trial panels, so an eye
            # tracker's or a live analysis's panel reads like every other one.
            *(
                {"section": "Live analysis", **panel, "data": _extra_data(panel, on_invalid_panel)}
                for panel in extra_panels
            ),
        ],
        "training": training,
        "message": message,
        # [workstream B] operator commands
        **({"controls": dict(controls)} if controls is not None else {}),
        "commands": [dict(record) for record in commands],
        # The eye-tracker procedure guide (session/procedure_guide.py), or None.
        "procedure": dict(procedure) if procedure is not None else None,
        # Which calibration routine is in force, and the automated one's
        # parameters from the rig config (session/eyetracker.py), or None.
        "calibration_routine": (
            dict(calibration_routine) if calibration_routine is not None else None
        ),
        "has_eye_tracker": bool(has_eye_tracker),
        # What the session knows of each device it uses
        # (devices/device_status.py). Left out when the session gives none,
        # so a page reading an older session's state sees no key at all.
        **({"devices": [dict(unit) for unit in devices]} if devices is not None else {}),
        "updated_at": time.time(),
    }


def _extra_data(
    panel: dict[str, Any], on_invalid_panel: Callable[[str, str], None] | None
) -> dict[str, Any]:
    """One extra panel's data as it goes out: presented for print, or — for
    a heatmap that fails its check — raised, or replaced by an error card
    (see ``live_monitor_state``'s ``on_invalid_panel``)."""
    data = panel["data"]
    if isinstance(data, dict) and data.get("form") == "heatmap":
        try:
            check_heatmap(data)
        except SessionError as error:
            if on_invalid_panel is None:
                # The check knows the field; only the caller's loop knows
                # which of a session's panels it came from.
                raise SessionError(f"live monitor panel {panel['title']!r}: {error}") from error
            on_invalid_panel(str(panel["title"]), str(error))
            # Not through present(): its prose pass would spell a field name
            # such as x_edges out as words, and the card must name the field
            # exactly as the payload does.
            return {"form": "error", "message": f"Malformed map: {error}"}
    return present(data)


_ASSETS = Path(__file__).parent / "assets"


@lru_cache(maxsize=1)
def _page_template() -> str:
    """The page, assembled once from its three source files.

    The stylesheet and the renderer live beside this module as real ``.css``
    and ``.js`` files rather than inside a Python string: a 900-line renderer
    in a string literal cannot be linted, highlighted or usefully diffed. They
    are inlined here — and only here — because the page has to be
    self-contained. The server answers no second request for an asset, and the
    copy saved into ``figures/`` must open from a filesystem with no server at
    all.
    """
    wanted = (
        "index.html",
        "live_monitor.css",
        "live_monitor.js",
        "device_view.css",
        "device_view.js",
        "target_map.css",
        "target_map.js",
    )
    missing = [name for name in wanted if not (_ASSETS / name).is_file()]
    if missing:
        # An installed package that shipped without its assets would otherwise
        # serve a blank page and look like a browser problem.
        raise SessionError(
            f"live monitor assets are missing from the installed package: {', '.join(missing)} "
            f"(expected under {_ASSETS})"
        )
    return (
        (_ASSETS / "index.html")
        .read_text(encoding="utf-8")
        .replace(
            "__STYLE__",
            _font_faces()
            + (_ASSETS / "live_monitor.css").read_text(encoding="utf-8")
            + (_ASSETS / "device_view.css").read_text(encoding="utf-8")
            + (_ASSETS / "target_map.css").read_text(encoding="utf-8"),
        )
        # The device view first: the page's script calls it. One file shared
        # with the experiment workspace, which serves it as an asset.
        .replace(
            "__SCRIPT__",
            (_ASSETS / "device_view.js").read_text(encoding="utf-8")
            + (_ASSETS / "target_map.js").read_text(encoding="utf-8")
            + (_ASSETS / "live_monitor.js").read_text(encoding="utf-8"),
        )
    )


# The page's two typefaces (the experiment workspace's own, both SIL OFL; the
# licences sit beside the files): family, file, weight range.
_FONTS = (
    ("Albert Sans", "AlbertSans-latin.woff2", "100 900"),
    ("JetBrains Mono", "JetBrainsMono-latin.woff2", "100 800"),
)


def _font_faces() -> str:
    """The page's fonts as ``@font-face`` rules that carry the files themselves.

    Inside the page for the reason the stylesheet is: the session's server
    answers no second request, the saved copy opens with no server at all, and
    neither may depend on the workspace running. A font file that is missing
    is left out and the page falls back to the system's faces.
    """
    rules = []
    for family, name, weights in _FONTS:
        path = _ASSETS / "fonts" / name
        if not path.is_file():
            continue
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        rules.append(
            f'@font-face {{ font-family: "{family}"; '
            f'src: url("data:font/woff2;base64,{data}") format("woff2"); '
            f"font-weight: {weights}; font-style: normal; font-display: swap; }}"
        )
    return "\n".join(rules) + "\n"


def page_html(static_state: str) -> str:
    """The live monitor page with its snapshot embedded.

    ``static_state`` is ``"null"`` for the live page, which polls the server,
    and a JSON document for the standalone copy written to ``figures/``.

    The JSON sits inside a ``<script>`` element, where the HTML parser, not
    the JavaScript one, decides where the script ends: a ``</script>`` inside
    a string value (a task name, an event's text) would end it early, and a
    ``<!--`` changes how the parser reads the rest. Every ``<`` is therefore
    written as ``\\u003c``. A ``<`` can only occur inside a JSON string
    (JSON's own syntax has none), where that escape reads back as the same
    character, so the page's data is unchanged.
    """
    return _page_template().replace("__STATIC_STATE__", static_state.replace("<", "\\u003c"))
