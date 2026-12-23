"""EyeLinkTracker: the real SR Research EyeLink backend, via ``pylink``.

Physical picture: the tracker samples the eye at up to 2 kHz and streams
samples over a dedicated link to a Host PC, which writes its own EDF file on
its own disk. That EDF — not anything on this machine — is the permanent eye
record; the messages this class sends into it are what let analysis align the
eye trace to the task afterwards. ``shutdown()`` is where the file is
retrieved.

``pylink`` is imported inside :meth:`connect`, never at module import: it
ships only with SR Research's EyeLink Developer's Kit, so importing it
eagerly would break ``import alhazen`` on every machine that is not the rig.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from alhazen.config.models import EyeTrackerConfig
from alhazen.core.clock import Clock
from alhazen.core.commands import DEFAULT_KEYMAP, Command
from alhazen.devices.eyetracker import host_files
from alhazen.devices.eyetracker.calibration_targets import CalibrationTargets
from alhazen.devices.eyetracker.camera_setup import (
    CameraContext,
    CameraOutcome,
    CameraRequest,
    Capability,
    rejected,
)
from alhazen.devices.eyetracker.eyelink_camera import CLOSED as SECTION_CLOSED
from alhazen.devices.eyetracker.eyelink_camera import ELSEWHERE as CAMERA_ELSEWHERE
from alhazen.devices.eyetracker.eyelink_camera import OPEN as SECTION_OPEN
from alhazen.devices.eyetracker.eyelink_camera import REACHABLE as SECTION_REACHABLE
from alhazen.devices.eyetracker.eyelink_camera import UNAVAILABLE as CAMERA_UNAVAILABLE
from alhazen.devices.eyetracker.eyelink_camera import EyeLinkCamera
from alhazen.devices.eyetracker.eyelink_drive import (
    ABANDONED,
    BACK,
    CAMERA,
    CAMERA_CLOSED,
    CAMERA_COMMANDS,
    CAMERA_IMAGE,
    ENTERING,
    EXIT,
    FIT,
    LEFT_EARLY,
    NEW_PICTURE,
    OPEN,
    PAUSE,
    RESUME,
    WALK,
    CalibrationDrive,
    TrackerSays,
)
from alhazen.devices.eyetracker.eyelink_result import (
    EL_CALIBRATE_MODE,
    NO_REPLY,
    OK_RESULT,
    ResultReader,
)
from alhazen.devices.eyetracker.guide import target_count
from alhazen.devices.eyetracker.procedures import NEW_PICTURE_KEY
from alhazen.devices.eyetracker.protocol import (
    AUTO,
    MANUAL,
    MANUAL_SENT,
    PAYS_AT_PRESS,
    PAYS_MEASURED,
    TIME_BASE_FIRST_READ,
    AcceptPays,
    CalibrationResult,
    CameraFrame,
    CommandSource,
    GazeSample,
    HostOutcome,
    HostShape,
    ProgressHook,
    TargetAcceptedHook,
)
from alhazen.devices.eyetracker.settings import ReportedSettings
from alhazen.display.backend import DisplayBackend
from alhazen.display.screen import Screen
from alhazen.errors import NoCameraImageYet, TrackerError

log = logging.getLogger(__name__)

# Every EyeLink model reports this value for a coordinate it could not
# measure. Read from pylink at runtime; this is the fallback for SDK builds
# that do not expose the constant.
MISSING_DATA = -32768

# How often, at most, the setup screen's poll reports where the Host PC is:
# each report is also the session's moment to answer the live monitor, so a
# command sent during the setup is refused then and not left in a queue.
DRIVE_REPORT_S = 0.1
# The poll does not report over a camera image that arrived this recently:
# the image's own reports carry the line then.
CAMERA_REPORT_QUIET_S = 0.5

# What eyeAvailable() answers (the C API's eyelink_eye_available(); -1 is no
# eye data). Read from pylink at runtime through _eye_code(); these are the
# fallbacks for SDK builds that do not expose the names: PyLink 2.2.596 has
# none of the three, and its eyeAvailable() docstring gives the values of SR
# Research's eyelink.h, LEFT_EYE (0), RIGHT_EYE (1), BINOCULAR (2).
LEFT_EYE = 0
RIGHT_EYE = 1
BINOCULAR = 2
_EYE_CODES = {"LEFT_EYE": LEFT_EYE, "RIGHT_EYE": RIGHT_EYE, "BINOCULAR": BINOCULAR}


def _camera_section(state: str, *, sending: bool = False) -> str:
    """Where a calibration's camera section stands for the camera setup
    (eyelink_camera.py): open while the drive rests in it and sends no key
    of its own, reachable while the walk can still be put aside for it."""
    if state == CAMERA:
        return SECTION_CLOSED if sending else SECTION_OPEN
    return SECTION_REACHABLE if state in (OPEN, ENTERING, WALK) else SECTION_CLOSED


def _eye_code(pylink: Any, name: str) -> int:
    """pylink's own code for an eye, or eyelink.h's where pylink has no such name."""
    code = getattr(pylink, name, None)
    return _EYE_CODES[name] if code is None else code


# What pylink's isRecording() answers (the C API's check_recording(), which
# SR Research's own examples call to notice a tracker that stopped): TRIAL_OK
# while the Host PC records, otherwise the code its recording ended with.
# Read from pylink at runtime; the numbers here are the fallbacks for SDK
# builds that do not expose the names (the values in SR Research's eyelink.h),
# each with what it means in a fault's detail.
TRIAL_OK = 0
RECORDING_ENDED: dict[str, tuple[int, str]] = {
    "TRIAL_ERROR": (-1, "the Host PC is no longer recording"),
    "REPEAT_TRIAL": (1, "its operator ended the recording (repeat trial)"),
    "SKIP_TRIAL": (2, "its operator ended the recording (skip trial)"),
    "ABORT_EXPT": (3, "its operator aborted the experiment"),
}

# The color of the trial's cross and boxes on the Host PC's own screen: its
# ``draw_cross`` and ``draw_box`` commands each END with a color, 0 to 15,
# and a command without one is refused as incomplete ("Unexpected EOL").
# 15 is the brightest of the Host PC's sixteen.
HOST_OVERLAY_COLOR = 15
# The Host PC's raw modes (eyelink.h, EyeLink.getTrackerMode) a stopped
# recording may be found in, in words. EL_RECORD_MODE is the one it records in.
EL_RECORD_MODE = 14
HOST_MODES: dict[int, str] = {
    1: "idle (offline)",
    2: "its camera image",
    3: "its setup menu",
    5: "a menu on its own screen (the abort menu is one)",
    6: "a menu on its own screen",
    7: "a menu on its own screen",
    8: "its options menu",
    9: "its output menu",
    10: "its demo menu",
    EL_CALIBRATE_MODE: "its calibration",
    12: "its validation",
    13: "its drift correction",
}
HOST_MENU_MODES = frozenset({5, 6, 7})

# How long the Host PC is given to answer a command (commandResult()) before
# the wait is over: it answers within a few milliseconds.
COMMAND_REPLY_MS = 500

# The Host PC variables read back for the run's record (reported_settings),
# unless the rig names its own (``eyetracker.eyelink_read_variables``): the
# sampling rate, the camera configuration and illuminator power, the
# filters, the pupil and corneal-reflection modes, the eye, the parser, and
# what the EDF and the link carry. Names as the Host PC's .INI files and
# SR Research's manuals write them. Which of them a given Host PC answers a
# read of has not been checked on hardware, and the first one it does not
# answer ends the batch (reported_settings), so they are in the order they
# matter to a methods section.
READ_VARIABLES = (
    "sample_rate",
    "elcl_select_configuration",
    "elcl_tt_power",
    "heuristic_filter",
    "pupil_size_diameter",
    "use_ellipse_fitter",
    "corneal_mode",
    "binocular_enabled",
    "active_eye",
    "recording_parse_type",
    "select_parser_configuration",
    "saccade_velocity_threshold",
    "saccade_acceleration_threshold",
    "saccade_motion_threshold",
    "saccade_pursuit_fixup",
    "fixation_update_interval",
    "file_event_filter",
    "file_sample_data",
    "link_event_filter",
    "link_sample_data",
    "calibration_type",
    "enable_automatic_calibration",
    "screen_pixel_coords",
)
# How long one read waits for the Host PC's answer (SR Research's own
# examples wait 500 ms). At most one wait runs out per batch: the batch ends
# there.
READ_REPLY_MS = 500


class EyeLinkCommandError(TrackerError):
    """The Host PC did not take a command: the command, and what came back."""


class EyeLinkEyeModeError(EyeLinkCommandError):
    """An eye mode command failed, with the commands attempted so far."""

    def __init__(self, message: str, attempted_commands: tuple[str, ...]) -> None:
        super().__init__(message)
        self.attempted_commands = attempted_commands


class EyeLinkDataFileError(TrackerError):
    """The Host PC did not open, close or hand over its EDF."""


class HostFileNotRecovered(EyeLinkDataFileError):
    """Raised by review 2.3 for an earlier run's EDF still on the Host PC.
    No longer raised: every connect opens a name of its own
    (host_files.py), and the earlier file is warned of instead. Kept for
    code that names it."""


# The keyboard's keys during a calibration, as the walk's commands: the
# same three every tracker's walk takes.
# Step failures in a row after which the calibration is ended.
_STEP_FAILURE_LIMIT = 5
_KEY_COMMANDS = {
    "space": RESUME,
    "backspace": BACK,
    "escape": PAUSE,
    NEW_PICTURE_KEY: NEW_PICTURE,
    # The session's pause key stops a calibration as ESC does, on every tracker.
    **{key: PAUSE for key, command in DEFAULT_KEYMAP.items() if command is Command.PAUSE},
}


def is_missing_gaze(gx: float, gy: float, missing_sentinel: float) -> bool:
    """True when either raw coordinate is the tracker's MISSING_DATA sentinel.

    A blink is *data arriving that says "no eye"*, not an absence of data:
    samples keep streaming, but the gaze coordinates are set to this sentinel
    rather than the sample being dropped or the eye struct being None. Code
    that only checks for a missing struct hands (-32768, -32768) px back as a
    real position — tens of thousands of degrees off screen — and any phase
    that latches "the last known gaze" then records that as the trial's
    measurement. Subjects blink constantly; this is not an edge case.

    A free function, not an inlined check, precisely so the decision is
    testable on a machine with no tracker attached.
    """
    return gx == missing_sentinel or gy == missing_sentinel


# pylink's documentation of EyeLink.sendMessage (SR Research EyeLink
# Developers Kit, pylink API): "The maximum text length is 130 characters. If
# the given string has more than 130 characters, the first 130 characters
# will be sent". The cut is silent, so nothing longer is ever handed to it.
MAX_MESSAGE_CHARS = 130


class EyeLinkTracker:
    """pylink-backed EyeTracker for a real EyeLink rig.

    The default test suite runs it against a stand-in pylink (the calibration
    around ``doTrackerSetup()``, and the recording and dropout detection
    against a simulated Host PC in tests/fake_sdk.py); only a real tracker
    proves the SDK behaves as the stand-in does, which is what ``alhazen
    check-rig`` and real sessions are for. Kept thin on purpose: each method
    is one piece of the documented EyeLink startup / per-trial / shutdown
    sequence and nothing more.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    # The longest message the tracker writes whole; the message subscriber
    # refuses a longer text and leaves the tag off one it would push over
    # (devices/eyetracker/messages.py).
    max_message_chars = MAX_MESSAGE_CHARS

    # What the live monitor's Trial view says in place of a live camera image
    # (session/eyetracker.py EyeTrackerMonitor.trial_camera). The EyeLink
    # sends its camera image over the link only in camera setup (pylink's
    # EyeLinkCustomDisplay image callbacks); while it records, the eye image is
    # on the Host PC's display alone. docs/live_monitor.md, "Trial view".
    camera_while_recording = (
        "The EyeLink sends its camera image only during camera setup, never while it "
        "records. During a trial the eye image is on the Host PC's own display."
    )
    # When the camera image is live, for the live monitor's camera panel
    # (session/eyetracker.py): only while the setup screen shows it.
    camera_live_when = "while a calibration has the camera image open (Camera setup: Show camera)"
    # Why camera_frame() has nothing to give before the experimenter has
    # opened the camera image on the setup screen.
    NO_CAMERA_IMAGE_YET = (
        "no EyeLink camera image yet: the tracker sends it only while a calibration has "
        "the camera image open (Calibrate, then Show camera in Camera setup)"
    )

    def __init__(
        self,
        cfg: EyeTrackerConfig,
        display: DisplayBackend | None,
        screen: Screen,
        clock: Clock,
        *,
        calibration_rng: np.random.Generator | None = None,
        host_file_guard: Path | None = None,
        for_check: bool = False,
    ) -> None:
        self._cfg = cfg
        # The rig's setting until the live monitor chooses otherwise.
        self._advance: str = cfg.calibration_advance
        # What the calibration target looks like, the pictures it may show
        # and the record of every target shown (calibration_targets.py).
        # ``calibration_rng`` is the session seed's calibration_target stream,
        # read only by a random picture order.
        self._targets = CalibrationTargets(cfg.calibration_target, calibration_rng)
        # The calibration running now and what the tracker says of it
        # (eyelink_drive.py, eyelink_result.py); made anew by every calibrate().
        self._drive: CalibrationDrive | None = None
        # The calibration graphics (configure), for the walk's commands on
        # the target up, and the targets of this walk already told to the
        # target hook (one-based): one paid at an accept's press is not
        # paid again when the tracker is inferred to have taken it.
        self._graphics: Any = None
        self._told_targets: set[int] = set()
        # Those an accept was sent for and not paid at the press.
        self._sent_targets: set[int] = set()
        self._told_walk = 0
        self._reader: ResultReader | None = None
        self._in_setup = False
        self._step_failures = 0
        self._step_error: RuntimeError | None = None
        # Told each calibration target inferred taken (protocol.py
        # set_calibration_target_hook), and what it raised: after that no
        # further target is reported and calibrate() raises it.
        self._on_calibration_target: TargetAcceptedHook | None = None
        # When an experimenter's accept is told to it
        # (set_calibration_accept_pays).
        self._accept_pays: AcceptPays = PAYS_MEASURED
        self._target_hook_error: BaseException | None = None
        self._drive_reported_at = float("-inf")
        self._camera_reported_at = float("-inf")
        self._preview_start = 0.0
        self._preview_frames = 0
        # The live monitor's commands for a calibration (set_command_source).
        self._command_source: CommandSource | None = None
        self._keyboard_commands = _KEY_COMMANDS
        self._session_bindings: tuple[str, ...] = ()
        self._untaken_warned = False
        # Where review 2.3 kept its marker for this rig's file name
        # (<data_root>/eyelink/<edf_host_filename>.on-host.json). Its
        # directory holds the records of the EDFs still on the Host PC
        # (host_files.py); None keeps no record.
        self._host_file_guard = host_file_guard
        self._ledger = (
            host_files.HostFileLedger(host_file_guard.parent, cfg.edf_host_filename, cfg.host_ip)
            if host_file_guard is not None
            else None
        )
        # A check (check-rig) keeps no recording: it opens the one name kept
        # for checks, which no session is given, and writes no record.
        self._for_check = for_check
        # The name this connect opened its EDF under on the Host PC; None
        # until connect(). Never edf_host_filename itself.
        self.host_file: str | None = None
        # The EDFs earlier runs left on the Host PC, as found at connect().
        self.unrecovered_host_files: list[host_files.HostFile] = []
        # Where this run's EDF is to go, when the session has said
        # (expect_recording), so that a session that dies leaves it on record.
        self._expected_destination: Path | None = None
        # The size the Host PC said the EDF has, once a transfer has said.
        self._edf_bytes_said: int | None = None
        # Commands the Host PC refused, or did not answer, while a session
        # ran: (command, what came back). Logged and kept, never raised
        # (_command, required=False).
        self.command_failures: list[tuple[str, str]] = []
        # None is legitimate: check-rig constructs this class to exercise the
        # real connect()/shutdown() path without opening a subject window.
        # Only configure() (calibration graphics) reads the window.
        self._display = display
        self._screen = screen
        self._clock = clock
        # Everything below is hardware-derived state; the sentinels are how
        # stop_trial()/shutdown() know whether there is anything real to undo.
        self._tracker: Any = None  # pylink.EyeLink connection, once connected
        self._pylink: Any = None  # the lazily-imported module itself
        self._eye_index = 0  # 0=left, 1=right; re-resolved every trial
        self._recording_eye_available: int | None = None
        self._recording = False
        # The newest link sample's own timestamp (tracker ms) and the session
        # time it was first read at. get_gaze() is called once per display
        # frame, and getNewestSample() hands back the same sample until a
        # newer one arrives; keeping the first-read time for it is what makes
        # a repeat recognisable as a repeat (protocol.py, GazeSample.t).
        self._sample_tracker_time: float | None = None
        self._sample_session_t = 0.0
        # Dropout detection (recording_fault). How long the newest sample may
        # go unreplaced mid-trial (eyetracker.max_sample_gap_ms), and the
        # session time this trial's recording began delivering: a gap is
        # counted from the later of that and the newest sample, so the
        # inter-trial interval — no recording, so no samples — is never
        # mistaken for a gap inside the trial.
        self._max_gap_s = cfg.sample_gap_limit_s
        self._segment_t = 0.0
        # What recording_fault() reported for the open segment, once it has:
        # the dropout, kept until the next start_trial(). Also what lets
        # stop_trial() and send_message() log, rather than raise, a link
        # failure that the dropout already explains (see there).
        self._dropout: str | None = None
        # True from a draw_host_overlay() to the start_trial() it was drawn
        # for: that start leaves the Host PC's screen as it was drawn.
        self._overlay_drawn = False
        # Where calibrate() reports its stages (the live monitor, via the
        # session's monitor); None until someone asks to be told.
        self._progress: ProgressHook | None = None
        # The newest camera image the Host PC sent on its setup screen, as the
        # live monitor draws it (camera_frame), and its caption. Never drawn
        # on the subject's screen (calibration.py).
        self._camera: CameraFrame | None = None
        # The live monitor's camera setup (eyelink_camera.py): named Host
        # actions in, keys and a mouse state for pylink's polls out.
        self._camera_setup: EyeLinkCamera | None = None
        self._idle: Callable[[], None] | None = None

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """Open the link to the Host PC and start its EDF file."""
        try:
            import pylink
        except ImportError as e:
            raise TrackerError(
                "pylink is not installed. It ships with SR Research's EyeLink Developer's "
                "Kit, which is installed on the rig from SR Research's own installer — it "
                "is NOT on PyPI, and the PyPI project named 'pylink' is an unrelated "
                "package that must never be installed here. Install the Developer's Kit on "
                "the rig, or use eyetracker backend 'mouse_sim' for development."
            ) from e

        self._pylink = pylink
        # Before the link is opened: the EDFs earlier runs left on the Host
        # PC are said, and left alone.
        self._warn_of_unrecovered_host_files()
        try:
            tracker = pylink.EyeLink(self._cfg.host_ip)
        except RuntimeError as e:
            raise TrackerError(self._connect_failed(e)) from e
        try:
            self.host_file = self._new_host_file()
            self._open_data_file(tracker)
            log.info(
                "EyeLink: this connect's EDF is %r on the Host PC at %s%s",
                self.host_file,
                self._cfg.host_ip,
                f", to be saved as {self._expected_destination}"
                if self._expected_destination is not None
                else "",
            )
            # Stamped into the EDF header so a file found later on the Host
            # PC's disk can be traced back to the software that recorded it.
            self._command(
                "add_file_preamble_text 'RECORDED BY alhazen'",
                tracker=tracker,
                link_failure_raises=True,
            )
        except BaseException as e:
            # The link is open and this tracker will never be connected, so
            # nothing else would close it: released here, as the SpikeGLX and
            # NI-DAQ backends release theirs after a failed connect. Nothing
            # was recorded into the file this opened, so no record is kept.
            self._clear_host_file_record()
            # BaseException, so a Ctrl+C here releases the link too.
            try:
                tracker.close()
            except Exception as close_error:  # pylink's error types are not all documented
                # The connect error is the one that says what went wrong;
                # close()'s is logged rather than raised over it.
                log.error(
                    "EyeLink close() failed as well (%s), after the connect had already "
                    "failed (%s)",
                    close_error,
                    e,
                )
            if isinstance(e, RuntimeError):
                raise TrackerError(self._connect_failed(e)) from e
            raise
        # Kept only once connected: a tracker that failed to connect holds no
        # link, so shutdown() has nothing to release.
        self._tracker = tracker

    def _open_data_file(self, tracker: Any) -> None:
        """Open the EDF on the Host PC, or raise an EyeLinkDataFileError that
        names the file: pylink's openDataFile() answers 0 for a file it
        opened and an error code otherwise, and raises RuntimeError on some
        builds."""
        name = self.host_file
        try:
            error = tracker.openDataFile(name)
        except RuntimeError as e:
            raise EyeLinkDataFileError(
                f"EyeLink connect to {self._cfg.host_ip} failed: the Host PC did not open "
                f"data file {name!r} ({e}). Check the link, and that the name is one the "
                f"Host PC accepts (it starts with the first two characters of "
                f"eyetracker.edf_host_filename: letters or digits)."
            ) from e
        if error:
            raise EyeLinkDataFileError(
                f"EyeLink connect to {self._cfg.host_ip} failed: the Host PC did not open "
                f"data file {name!r} (openDataFile code {error}). Check that the name is one "
                f"the Host PC accepts (it starts with the first two characters of "
                f"eyetracker.edf_host_filename: letters or digits) and that its disk is not "
                f"full."
            )

    def _command(
        self,
        text: str,
        *,
        required: bool = True,
        tracker: Any = None,
        link_failure_raises: bool = False,
        drawing: bool = False,
    ) -> None:
        """Send one Host PC command and check what came back.

        Two answers are checked: what ``sendCommand()`` returns (0 for a
        command it sent, else a link error), and the Host PC's own verdict
        on the command (``commandResult()``: OK_RESULT, an error code for a
        command it could not run, NO_REPLY until it has answered), waited
        for up to COMMAND_REPLY_MS on a pylink that has it.

        ``required`` (setup, before a session's first trial): a command that
        was not sent or that the Host PC refused raises an
        EyeLinkCommandError naming it. Not required (a command sent while a
        session runs, which draws on the Host PC's screen or labels it): the
        same is logged and kept in ``command_failures``, and the session
        carries on. A Host PC that does not answer in time has refused
        nothing: logged and kept, never raised. A link that fails raises
        pylink's RuntimeError for a command that is not required (and for
        connect()'s, ``link_failure_raises``), as it always did, for the
        caller that knows what the link's loss means.

        ``drawing`` (a command that only draws on the Host PC's own screen
        or labels it): pylink also raises RuntimeError, with the Host PC's
        words, for a command the Host PC could not parse. With the link
        still up (``isConnected()``) that is a refused drawing: logged and
        kept like any other, and the trial runs. With the link down, or on a
        pylink that cannot say, it is raised as before: a link failure is
        never taken for a refused drawing.
        """
        tracker = self._tracker if tracker is None else tracker
        try:
            error = tracker.sendCommand(text)
        except RuntimeError as e:
            if drawing and not required and self._link_is_up(tracker):
                refusal = f"the Host PC refused it ({e})"
                self.command_failures.append((text, refusal))
                log.warning("EyeLink command %r: %s; carrying on", text, refusal)
                return
            if not required or link_failure_raises:
                raise
            raise EyeLinkCommandError(
                f"EyeLink command {text!r} was not sent: the link failed ({e}). Check the "
                f"link to the Host PC at {self._cfg.host_ip}."
            ) from e
        problem: str | None = None
        refused = False
        if error:
            problem, refused = f"sendCommand code {error}", True
        else:
            reply = self._command_reply(tracker)
            no_reply = getattr(self._pylink, "NO_REPLY", NO_REPLY)
            if reply == no_reply:
                problem = f"no answer from the Host PC within {COMMAND_REPLY_MS} ms"
            elif reply is not None and reply != getattr(self._pylink, "OK_RESULT", OK_RESULT):
                problem, refused = f"the Host PC answered error code {reply}", True
        if problem is None:
            return
        if required and refused:
            raise EyeLinkCommandError(
                f"the EyeLink Host PC did not take the command {text!r}: {problem}. Nothing "
                f"was recorded; check the command against this Host PC's software version."
            )
        self.command_failures.append((text, problem))
        log.warning("EyeLink command %r: %s; carrying on", text, problem)

    @staticmethod
    def _link_is_up(tracker: Any) -> bool:
        """Whether the link to the Host PC answers as connected. False when
        it cannot be asked: an error is then treated as the link's."""
        try:
            return bool(tracker.isConnected())
        except Exception:  # noqa: BLE001 - no answer is not a link that is up
            return False

    def _command_reply(self, tracker: Any) -> int | None:
        """The Host PC's result for the last command, None on a pylink (or a
        stand-in) that cannot say."""
        result = getattr(tracker, "commandResult", None)
        if result is None:
            return None
        no_reply = getattr(self._pylink, "NO_REPLY", NO_REPLY)
        deadline = time.monotonic() + COMMAND_REPLY_MS / 1000.0
        try:
            reply = result()
            while reply == no_reply and time.monotonic() < deadline:
                time.sleep(0.001)
                reply = result()
        except RuntimeError as e:
            log.warning("EyeLink commandResult() failed (%s); the command's result is unknown", e)
            return None
        return None if reply is None else int(reply)

    # ------------------------------------------------------------------
    # The Host PC's file names: one per connect, earlier files left alone
    # ------------------------------------------------------------------

    def expect_recording(self, destination: Path) -> None:
        """Where this run's EDF is to be retrieved to, said before connect().

        An optional capability the session build calls. It goes into the
        Host file's record when the file is opened, so that a session that
        dies before shutdown() leaves on record which run the file on the
        Host PC belongs to. shutdown()'s destination is still the one used.
        """
        self._expected_destination = Path(destination)

    def _warn_of_unrecovered_host_files(self) -> None:
        """Say which EDFs earlier runs left on the Host PC, each by the name
        it has there and where it belongs, and carry on.

        Nothing is asked of the Host PC and nothing on it is touched: this
        connect opens a name none of them has (_new_host_file). A record
        whose destination now holds the file is a recovery made by hand and
        is cleared; a check clears nothing.
        """
        ledger = self._ledger
        if ledger is None:
            return
        if not self._for_check:
            ledger.clear_recovered()
        self.unrecovered_host_files = ledger.pending()
        for host_file in self.unrecovered_host_files:
            said = host_file.describe(self._cfg.host_ip)
            destination = host_file.destination
            if destination is not None and (destination.exists() or destination.is_symlink()):
                # Something is at the path and did not pass the check a
                # transfer has to pass: the record is kept.
                said += (
                    f" A file is at that path and is not taken for the recording: "
                    f"{ledger.not_recovered(host_file)}."
                )
            log.warning("%s", said)

    def _new_host_file(self) -> str:
        """The name this connect opens on the Host PC, with its record.

        Made from the clock and this rig's records (host_files.py), never by
        asking the Host PC: openDataFile() replaces a file that exists
        without saying so, so it cannot be the check. A record that cannot
        be written refuses the session, since nothing has started.
        """
        ledger = self._ledger
        try:
            if self._for_check:
                if ledger is not None:
                    return ledger.check_name()
                return host_files.check_names(self._cfg.edf_host_filename)[0]
            if ledger is None:
                return host_files.unrecorded_session_name(self._cfg.edf_host_filename)
            return ledger.reserve(self._expected_destination)
        except host_files.NoFreeHostFileName as e:
            raise EyeLinkDataFileError(
                f"EyeLink connect to {self._cfg.host_ip} failed: no name for this session's "
                f"EDF on the Host PC ({e}). Nothing was opened or replaced."
            ) from e
        except OSError as e:
            raise EyeLinkDataFileError(
                f"cannot write the record of this session's EDF under "
                f"{self._host_file_guard.parent if self._host_file_guard else None} ({e}): it "
                f"is what says a file left on the Host PC is there, and which run it belongs "
                f"to. Check the rig's data root."
            ) from e

    def _mark_host_file(self, state: str, destination: Path | None, why: str) -> None:
        """Write this connect's own record. Logged when it cannot be written:
        at teardown the error that names the EDF is the one to raise."""
        if self._ledger is None or self._for_check or self.host_file is None:
            return
        try:
            self._ledger.write(
                self.host_file, state, destination, why, expected_bytes=self._edf_bytes_said
            )
        except OSError as e:
            log.error(
                "EyeLink: could not write %s (%s); EDF state: %s",
                self._ledger.record_path(self.host_file),
                e,
                why,
            )

    def _clear_host_file_record(self) -> None:
        """Remove this connect's own record, and no other file's."""
        if self._ledger is None or self._for_check or self.host_file is None:
            return
        self._ledger.clear(self.host_file)

    def _connect_failed(self, error: RuntimeError) -> str:
        return (
            f"EyeLink connect to {self._cfg.host_ip} failed: {error}. Check the tracker "
            f"link/IP, or use eyetracker backend 'mouse_sim'."
        )

    def configure(self, screen: Screen, clock: Clock) -> None:
        """Set data filters, hand the tracker the display geometry, and
        register the calibration graphics.

        The clock arrives here as well as at construction so every backend's
        configure step has the same shape; gaze is stamped from it, never from
        the tracker's own clock (invariant 2).
        """
        self._clock = clock
        # The calibration target is checked first — that it fits the screen
        # at the outermost point, and every picture it may show decoded —
        # before anything is sent to the Host PC, so a bad choice is refused
        # here, at session build, and never in front of a subject.
        self._targets.prepare(screen, self._cfg.calibration_area)
        tracker = self._tracker
        # The Host must not be recording while its configuration changes.
        tracker.setOfflineMode()

        # SR Research's standard filter set: every eye event saved to the EDF
        # and available over the link. HTARGET (head-target data) is only
        # requested where the tracker software supports it — asking an older
        # tracker for it is rejected outright, hence the version check.
        # PUPIL is the documented name for raw pupil coordinates in
        # file_sample_data (EyeLink 1000 Plus User Manual, "File Data
        # Control"; the Host PC's DATA.INI); "RAW", sent before review 2.3,
        # is not in that list. Every command here is checked (_command): one
        # the Host PC refuses stops the setup, before a subject is recorded.
        version = int(tracker.getTrackerVersionString().split()[-1].split(".")[0])
        file_event_flags = "LEFT,RIGHT,FIXATION,SACCADE,BLINK,MESSAGE,BUTTON,INPUT"
        link_event_flags = "LEFT,RIGHT,FIXATION,SACCADE,BLINK,BUTTON,FIXUPDATE,INPUT"
        if version > 3:
            file_sample_flags = (
                "LEFT,RIGHT,GAZE,HREF,PUPIL,AREA,HTARGET,GAZERES,BUTTON,STATUS,INPUT"
            )
            link_sample_flags = "LEFT,RIGHT,GAZE,GAZERES,AREA,HTARGET,STATUS,INPUT"
        else:
            file_sample_flags = "LEFT,RIGHT,GAZE,HREF,PUPIL,AREA,GAZERES,BUTTON,STATUS,INPUT"
            link_sample_flags = "LEFT,RIGHT,GAZE,GAZERES,AREA,STATUS,INPUT"
        self._command(f"file_event_filter = {file_event_flags}")
        self._command(f"file_sample_data = {file_sample_flags}")
        self._command(f"link_event_filter = {link_event_flags}")
        self._command(f"link_sample_data = {link_sample_flags}")

        # Tell the tracker the exact pixel grid, so ITS gaze and calibration
        # coordinates line up with what we draw.
        w, h = screen.width_px, screen.height_px
        self._command(f"screen_pixel_coords = 0 0 {w - 1} {h - 1}")
        tracker.sendMessage(f"DISPLAY_COORDS 0 0 {w - 1} {h - 1}")

        self._command(f"calibration_type = {self._cfg.calibration_type}")
        # Both grids get the same area: a subject trained on a smaller
        # effective field would otherwise be calibrated over the full screen
        # and validated somewhere else entirely.
        area = self._cfg.calibration_area
        self._command(f"calibration_area_proportion {area} {area}")
        self._command(f"validation_area_proportion {area} {area}")
        # Who moves the calibration from one target to the next: the
        # experimenter (NO: a key per target) or the Host PC by itself once
        # gaze has settled (YES). The Host PC's own pacing applies in auto.
        auto = "YES" if self._advance == "auto" else "NO"
        self._command(f"enable_automatic_calibration = {auto}")
        # ... and how long the tracker gives each target in auto: the rig's
        # settle plus fixation, the same two the walks alhazen draws use.
        pacing = round(
            self._cfg.calibration_auto_settle_ms + self._cfg.calibration_auto_fixation_ms
        )
        self._command(f"automatic_calibration_pacing = {pacing}", required=False)
        # One eye or the Host PC's choice (eyetracker.monocular).
        self.apply_eye_mode()

        if self._display is None:
            raise TrackerError(
                "EyeLinkTracker.configure() needs an open display for its calibration "
                "graphics; this instance was constructed without one (check-rig does that "
                "deliberately and never calls configure)."
            )
        # Calibration draws into this session's own window through alhazen's
        # implementation of pylink's callback surface (calibration.py). The
        # import is local because that module's factory needs pylink and
        # psychopy, neither of which may exist off the rig.
        from alhazen.devices.eyetracker.calibration import make_calibration_graphics

        self._camera_setup = EyeLinkCamera(
            self._pylink, now=clock.now, eye=self._cfg.eye, monocular=self._cfg.monocular
        )
        graphics = make_calibration_graphics(
            tracker,
            self._display.window,
            screen,
            targets=self._targets,
            now=clock.now,
            camera_sink=self._camera_image_arrived,
            on_target=self._drive_target,
            on_clear=self._drive_cleared,
            drive_keys=self._drive_keys,
            key_bindings=self._calibration_key_bindings,
            camera_input=self._camera_setup,
        )
        self._graphics = graphics
        self._pylink.openGraphicsEx(graphics)
        if not self._cfg.calibration_target.is_default:
            log.info("EyeLink calibration target: %s", self._targets.style)

    def apply_eye_mode(self) -> tuple[str, ...]:
        """On a monocular rig, tell the Host PC to track only ``eyetracker.eye``.

        Two Host PC commands, sent over the link while the tracker is offline:
        ``binocular_enabled = NO`` (monocular mode) and ``active_eye = LEFT``
        or ``RIGHT`` (which eye that mode tracks). The Host PC's calibration,
        validation, drift correction, EDF and link samples then all follow
        that one eye. Sent at configure() and again before every calibration,
        because the experimenter can switch eyes on the Host PC's setup screen
        and a calibration must start from what the rig says. Whether the Host
        PC took them is checked where it can be, at every start_trial(): the
        recording must report that eye (eyeAvailable()).

        A binocular rig (the default) sends nothing: the Host PC's own setting
        decides, exactly as before. Return the commands sent; raise
        EyeLinkEyeModeError if a command fails.
        """
        if not self._cfg.monocular:
            return ()
        eye = self._cfg.eye.upper()
        commands = ("binocular_enabled = NO", f"active_eye = {eye}")
        for index, command in enumerate(commands):
            try:
                error = self._tracker.sendCommand(command)
            except RuntimeError as e:
                raise EyeLinkEyeModeError(
                    f"EyeLink did not take {command!r} over the link ({e}); the rig is "
                    f"monocular ({self._cfg.eye} eye). Check the link to the Host PC at "
                    f"{self._cfg.host_ip}.",
                    commands[: index + 1],
                ) from e
            # pylink returns 0 for a command it sent; anything else is the
            # link refusing it. None (an SDK that returns nothing) is no error.
            # The Host PC's own verdict (commandResult) is asked as well.
            reply = None if error else self._command_reply(self._tracker)
            no_reply = getattr(self._pylink, "NO_REPLY", NO_REPLY)
            ok_result = getattr(self._pylink, "OK_RESULT", OK_RESULT)
            if reply in (None, no_reply, ok_result):
                reply = None
            if error or reply is not None:
                code = error if error else reply
                raise EyeLinkEyeModeError(
                    f"EyeLink refused {command!r} (code {code}); the rig is monocular "
                    f"({self._cfg.eye} eye). Check the Host PC accepts monocular tracking.",
                    commands[: index + 1],
                )
        log.info("EyeLink set to MONOCULAR, %s eye (binocular_enabled = NO, active_eye)", eye)
        return commands

    def set_calibration_rng(self, rng: np.random.Generator) -> None:
        """Optional capability (protocol.py): the random generator a random
        calibration picture order is dealt from — the session seed's
        ``calibration_target`` stream, handed over by the session builder."""
        self._targets.use_rng(rng)

    @property
    def calibration_targets(self) -> CalibrationTargets:
        """Optional capability (protocol.py): the target this tracker's
        calibration draws, which the session's validation and drift
        correction draw too (procedures.py)."""
        return self._targets

    def set_progress_hook(self, hook: ProgressHook | None) -> None:
        """Where calibrate() reports its stages; None to stop reporting."""
        self._progress = hook

    def set_calibration_target_hook(self, hook: TargetAcceptedHook | None) -> None:
        """Optional capability (protocol.py): told each calibration target
        once in a walk, by its one-based order of first appearance: as
        ``manual_sent`` when an accept (SPACE, the live monitor's Resume) is
        sent to the tracker for a target that is up — the experimenter's
        judgement, which the tracker does not acknowledge and may not act on
        — otherwise as ``auto`` when the tracker is inferred to have taken
        it (eyelink_drive.py: pylink has no call that says so). An accept
        that was not sent (the step failed, no target was up) is not told.
        What the hook raises ends the calibration and is raised by
        ``calibrate()``."""
        self._on_calibration_target = hook

    def set_calibration_accept_pays(self, mode: AcceptPays) -> None:
        """Optional capability (protocol.py). ``press``: as above.
        ``measured``: an accept sent is not told; its target is told as
        ``manual`` when the tracker is inferred to have taken it."""
        self._accept_pays = mode

    # ------------------------------------------------------------------
    # The camera image (optional capability, protocol.py)
    # ------------------------------------------------------------------

    def camera_frame(self) -> CameraFrame:
        """The newest camera image the tracker sent.

        The EyeLink sends its eye image over the link only while it is open
        in a calibration's camera section (``camera_action``). That image
        is never drawn on the subject's screen; it
        reaches the experimenter here, on the live monitor's camera view
        (session/eyetracker.py streams it during the procedure, and the
        Trial view keeps the last one with its age). Between camera setups
        this is the last image received, stamped when it arrived, so its age
        says how old it is. Before the first one: NoCameraImageYet (a
        TrackerError that is not a fault), with what to do to see one.
        """
        if self._camera is None:
            raise NoCameraImageYet(self.NO_CAMERA_IMAGE_YET)
        return self._camera

    def _camera_image_arrived(self, pixels: np.ndarray, caption: str | None) -> None:
        """A finished camera image from the calibration graphics (8-bit grey,
        the Host PC's overlays drawn white) and the Host PC's caption for it
        ("Left eye ..."). Kept as the newest frame, and the
        session's progress hook told: the hook is how a blocking procedure
        hands the session a moment to stream the frame to the live monitor
        (session/eyetracker.py ``_on_progress`` -> ``stream_camera``), which
        throttles both the stream and the status line itself."""
        self._camera_reported_at = self._clock.now()
        if self._drive is not None:
            self._drive.image_arrived()
        self._preview_frames += 1
        if self._preview_frames == 1:
            log.info(
                "EyeLink camera first frame in %.0f ms",
                1000 * (self._camera_reported_at - self._preview_start),
            )
            self._preview_start = self._camera_reported_at
        elif self._preview_frames % 60 == 1:
            elapsed = self._camera_reported_at - self._preview_start
            if elapsed > 0:
                log.info("EyeLink camera input: %.1f fps", 60 / elapsed)
            self._preview_start = self._camera_reported_at
        rgb = None
        if self._camera_setup is not None:
            self._camera_setup.note_title(caption)
            rgb = self._camera_setup.take_colour(pixels.shape)
        self._camera = CameraFrame(pixels=pixels, t=self._clock.now(), rgb=rgb)
        where = "shown on the live monitor"
        self._report("camera image", f"{caption} · {where}" if caption else where)

    # ------------------------------------------------------------------
    # The camera setup (optional capability, protocol.py; eyelink_camera.py)
    # ------------------------------------------------------------------

    camera_unavailable = CAMERA_UNAVAILABLE

    def _camera_polled(self, drive: CalibrationDrive, mode: int | None) -> list[str]:
        """One key poll of a calibration, before its drive's turn: the camera
        setup is told the tracker's mode and whether the calibration has its
        camera section open, then the session is given a moment to take the
        page's requests, whether or not an image or a report comes. Returns
        the drive command a request asked for (opening the section)."""
        camera = self._camera_setup
        if camera is None:
            return []
        camera.note_mode(mode)
        camera.note_section(_camera_section(drive.state))
        if self._idle is not None:
            try:
                self._idle()
            except Exception:  # noqa: BLE001 - nothing is raised into pylink's loop
                log.exception("the camera setup's requests could not be served at this poll")
        return [CAMERA_IMAGE] if camera.take_wanted() else []

    def set_idle_hook(self, hook: Callable[[], None] | None) -> None:
        """Called at each key poll of a calibration, so camera-setup requests
        are taken while nothing else reports."""
        self._idle = hook

    def camera_capabilities(self, context: CameraContext) -> list[Capability]:
        return self._camera_setup.capabilities(context) if self._camera_setup is not None else []

    def camera_action(self, request: CameraRequest) -> CameraOutcome:
        if self._camera_setup is None:
            return rejected("the camera setup is not open: the tracker is not configured")
        return self._camera_setup.act(request)

    def camera_phase(self) -> str:
        return self._camera_setup.phase() if self._camera_setup is not None else CAMERA_ELSEWHERE

    def camera_fit_is_fresh(self) -> bool | None:
        return self._camera_setup.fit_is_fresh() if self._camera_setup is not None else None

    def _report(self, stage: str, detail: str) -> None:
        if self._progress is not None:
            self._progress(stage, detail)

    def set_calibration_advance(self, advance: str) -> None:
        """Choose who takes each target of a calibration, "manual" (Resume
        or SPACE) or "auto" (the tracker's automatic acceptance), for this
        session (the live monitor's routine choice)."""
        self._advance = advance
        if self._tracker is not None:
            auto = "YES" if advance == "auto" else "NO"
            try:
                # While a session runs: a refusal is recorded, not raised.
                self._command(f"enable_automatic_calibration = {auto}", required=False)
            except RuntimeError as e:
                self.command_failures.append((f"enable_automatic_calibration = {auto}", str(e)))
                log.error(
                    "EyeLink did not take enable_automatic_calibration = %s: the link failed (%s)",
                    auto,
                    e,
                )

    def set_command_source(self, source: CommandSource | None) -> None:
        """Where the live monitor's commands for a calibration come from
        (protocol.py): Resume, Back and Pause for the walk. None: the
        keyboard alone. The camera section is not worked from here: it is
        the Camera setup panel's (``camera_action``)."""
        self._command_source = source

    def calibration_target_serial(self) -> int:
        """How many times a target has come up in the calibration running
        now (0 before the first): it changes when another target is put up,
        so a click that was waiting at the change was made before that
        target was there (session/procedure_control.py)."""
        return self._drive.appearances if self._drive is not None else 0

    def calibration_targets_shown(self) -> list[tuple[float, float]]:
        """The targets of the calibration running now, in the order the
        tracker first showed them (centered px), for the live monitor's
        picture: the EyeLink orders its own targets, so only those it has
        shown are known."""
        return list(self._drive.positions) if self._drive is not None else []

    def calibrate(self) -> CalibrationResult:
        """Run alhazen's calibration with the EyeLink as its backend, and
        return when it is done.

        One call, no key to start it: the tracker is put into its
        calibration, shows each target through this window
        (calibration.py), takes each fixation (by itself in ``auto``, on
        Resume / SPACE in ``manual``), and when the last target is taken the
        fit is accepted and the tracker's setup left. The steps are
        CalibrationDrive's (eyelink_drive.py); ``doTrackerSetup()`` is
        pylink's loop that carries them. Nothing is typed at the tracker's
        own computer, and nothing but targets is drawn on the subject's
        screen.

        The result is ``ok=True`` for a fit (every target taken, the fit
        accepted, the calibration left; the tracker's result code 0 or not
        given), ``aborted`` when it was abandoned, and ``ok=False`` with the
        reason in words otherwise: the tracker did not enter or left its
        calibration early, reported a failure, or the link was lost.
        """
        if self._display is None:
            raise TrackerError(
                "EyeLinkTracker.calibrate() needs an open display for its targets; this "
                "instance was constructed without one (check-rig does that deliberately "
                "and never calibrates)."
            )
        self._targets.begin_procedure()
        n = target_count(self._cfg.calibration_type)
        reader = self._reader = ResultReader(self._tracker, self._pylink)
        self._told_targets, self._told_walk = set(), 0
        self._sent_targets = set()
        drive = self._drive = CalibrationDrive(
            n,
            self._advance,
            self._clock,
            ok_code=reader.ok_code,
            abort_code=reader.abort_code,
            camera_first=bool(getattr(self._cfg, "calibration_opens_camera", False)),
        )
        log.info(
            "EyeLink calibration: %s, %d targets over %.0f%% of the screen, %s advance, %s",
            self._cfg.calibration_type,
            n,
            self._cfg.calibration_area * 100,
            self._advance,
            f"{self._cfg.eye} eye only" if self._cfg.monocular else "the eye the tracker reports",
        )
        # Whatever was on the screen (the pause menu, the last trial) is
        # taken down: the subject sees the empty background, then targets.
        self._display.flip()
        error: RuntimeError | None = None
        self._step_failures, self._step_error = 0, None
        self._target_hook_error = None
        self._untaken_warned = False
        self._in_setup = True
        try:
            # The calibration opens on the rig's eye mode, whatever an
            # earlier one was switched to.
            self._tracker.setOfflineMode()
            self.apply_eye_mode()
            reader.begin()
            self._report_drive(force=True)
            self._tracker.doTrackerSetup()
        except RuntimeError as e:
            error = e
        finally:
            self._in_setup = False
            if self._camera_setup is not None:
                self._camera_setup.note_section(SECTION_CLOSED)
        error = error or self._step_error
        reader.poll()
        drive.finished()
        hook_error = self._target_hook_error
        if (error is not None or hook_error is not None) and self._link_is_up(self._tracker):
            self._tracker.exitCalibration()
        if hook_error is not None:
            # The target hook (the session's reward) failed during the walk:
            # the calibration was ended there, and its failure is the
            # caller's, raised here where pylink's loop is no longer below.
            raise hook_error
        if error is None:
            # A result that came as the setup closed: outside pylink's loop,
            # so what the hook raises goes straight to the caller.
            self._confirm_fit(drive, reader, closed=True)
            self._report_accepted(drive, [])
        return self._calibration_result(drive, reader, error)

    def _confirm_fit(
        self, drive: CalibrationDrive, reader: ResultReader, closed: bool = False
    ) -> None:
        """Count the last target as taken (eyelink_drive.py) on the
        tracker's good result, as soon as it gives one. A tracker that gives
        none to read (no code, and the text its last calibration left) is
        taken at its word once the setup has ``closed``: the drive's own
        outcome is a fit, which is what records the calibration as made."""
        if reader.text_failure() is not None:
            return
        made = (
            closed
            and drive.outcome is not None
            and drive.outcome.kind == FIT
            and reader.code in (None, reader.ok_code)
        )
        if reader.confirms_fit() or made:
            drive.confirm_fit()

    def _report_accepted(self, drive: CalibrationDrive, sent: list[str]) -> None:
        """Tell the target hook each target accepted since the last turn,
        once in a walk: first those an accept goes to the tracker for at
        this turn (``manual_sent``: the experimenter's SPACE or Resume,
        among ``sent``, the keys this turn hands pylink), then those the
        drive newly infers taken that were not told already (``auto``: the
        tracker took them itself). An accept sent says the experimenter
        judged the eye on the target, not that the tracker took it: the
        tracker acknowledges no key, and takes a target only while it sees
        a steady eye. Raises what the hook raises; the targets after it are
        not told."""
        hook = self._on_calibration_target
        graphics = self._graphics
        if drive.walks != self._told_walk:
            # A walk started over pays its targets again, once each.
            self._told_walk, self._told_targets = drive.walks, set()
            self._sent_targets = set()
        for _ in range(drive.take_new_pictures()):
            swap = getattr(graphics, "new_target_picture", None)
            if swap is None or not swap():
                log.info("new picture ignored: the target is not a picture")
        asked = drive.take_asked()
        if asked and "space" not in sent:
            # The step that took the accept failed after it: no key goes to
            # the tracker at this turn, so nothing was accepted or is paid.
            log.warning(
                "EyeLink calibration: the accept for target %d was not sent to the "
                "tracker; nothing is paid for it",
                asked[0],
            )
            asked = []
        for index in asked:
            stop = getattr(graphics, "stop_target_motion", None)
            if stop is not None:
                stop()
            if index in self._told_targets:
                continue
            if self._accept_pays != PAYS_AT_PRESS:
                # ``measured``: the accept is sent and not told; the target
                # is told, as the experimenter's, when the tracker is
                # inferred to have taken it.
                self._sent_targets.add(index)
                continue
            self._told_targets.add(index)
            log.info(
                "EyeLink calibration: accept sent for target %d (the experimenter's "
                "judgement; the tracker acknowledges no key and has not been seen to "
                "take the target)",
                index,
            )
            if hook is not None:
                hook(index, MANUAL_SENT)
        for index in drive.take_accepted():
            log.info(
                "EyeLink calibration: target %d counted as taken (inferred from the "
                "tracker's progress or result; pylink reports no per-target acceptance)",
                index,
            )
            if index in self._told_targets:
                continue
            self._told_targets.add(index)
            if hook is not None:
                hook(index, MANUAL if index in self._sent_targets else AUTO)

    def _calibration_key_bindings(self) -> tuple[str, ...] | None:
        """The bindings a calibration key press is named among (calibration.py
        ``key_bindings``): None without a rig's own keys, or outside setup."""
        if not self._in_setup or self._keyboard_commands is _KEY_COMMANDS:
            return None
        return (*self._keyboard_commands, *self._session_bindings)

    def set_keyboard_pause_keys(
        self,
        keys: tuple[str, ...],
        _read_keys: Callable[[], list[str]],
        bindings: tuple[str, ...] = (),
    ) -> None:
        # Every binding of the rig, so a press is named among all of them:
        # ctrl+space bound to quit is not this screen's SPACE.
        self._session_bindings = bindings
        self._keyboard_commands = {
            **dict.fromkeys(keys, PAUSE),
            **{key: command for key, command in _KEY_COMMANDS.items() if command != PAUSE},
            "escape": PAUSE,
        }

    def _drive_keys(self, pressed: list[str]) -> list[str]:
        """What the tracker is sent at one ``get_input_key()`` (calibration.py
        ``drive_keys``). During a calibration: the drive's keys, for the
        keyboard's SPACE / BACKSPACE / ESC and the live monitor's commands,
        and nothing else that was pressed. Outside one (a drift check draws
        through the same graphics) every key pressed, as before. Never
        raises: this runs inside pylink's loop.

        The target hook is called from here, after the step: the key poll is
        the one place this side runs during the walk. What it raises is not
        raised into pylink and not dropped: it is kept, the tracker's
        calibration is ended, no further target is reported, and
        ``calibrate()`` raises it once ``doTrackerSetup()`` has returned."""
        drive, reader = self._drive, self._reader
        if not self._in_setup or drive is None or reader is None:
            return pressed
        if self._target_hook_error is not None:
            return []
        keys = self._drive_step(drive, reader, pressed)
        try:
            self._report_accepted(drive, keys)
        except BaseException as e:  # noqa: BLE001 - kept for calibrate() to raise
            self._target_hook_error = e
            log.error("EyeLink calibration ended: the calibration target hook failed (%s)", e)
            with contextlib.suppress(Exception):
                self._tracker.exitCalibration()
            return []
        return keys

    def _drive_step(
        self, drive: CalibrationDrive, reader: ResultReader, pressed: list[str]
    ) -> list[str]:
        """One turn of the drive (``_drive_keys``). Never raises."""
        try:
            if drive.state == CAMERA:
                reader.poll_mode()
            else:
                reader.poll()
            says = TrackerSays(reader.calibrating, reader.code, reader.mode)
            commands = [
                self._keyboard_commands[key] for key in pressed if key in self._keyboard_commands
            ]
            commands += self._camera_polled(drive, reader.mode)
            if self._command_source is not None:
                # Only what the drive can act on now: a Resume clicked
                # before a target is up waits for it, and is not
                # acknowledged for a key that was never sent.
                # The camera section is not among them: it has one way
                # in, the camera setup's named actions (_camera_polled).
                offered = tuple(c for c in drive.accepts(says) if c not in CAMERA_COMMANDS)
                commands += [c for c in self._command_source(offered) if c in offered]
            before = (drive.state, drive.current)
            keys = drive.step(says, commands)
            self._confirm_fit(drive, reader)
            if drive.state == CAMERA and before[0] != CAMERA:
                self._preview_start = self._clock.now()
                self._preview_frames = 0
            if self._camera_setup is not None and (keys or drive.state != CAMERA):
                # The drive sent a key or left its camera section at this
                # turn: no camera key goes with it or after it.
                self._camera_setup.note_section(_camera_section(drive.state, sending=bool(keys)))
            self._step_failures = 0
            if commands or keys or drive.state != before[0]:
                # What was asked, what the tracker was sent and where it
                # was: a key sent is not a target taken, and the log of a
                # rig run has to show which it was.
                log.info(
                    "EyeLink calibration step: %s -> %s, asked %s, sent %s, tracker %s "
                    "(result code %s), target %s up, %d taken",
                    before[0],
                    drive.state,
                    commands or "nothing",
                    keys or "nothing",
                    "in its calibration" if reader.calibrating else "not in its calibration",
                    reader.code,
                    "none" if drive.current is None else drive.current + 1,
                    drive.taken,
                )
            warn = drive.untaken and not self._untaken_warned
            self._untaken_warned = drive.untaken
            if warn:
                log.warning(
                    "EyeLink calibration: SPACE was sent for target %d and the tracker has not "
                    "taken it; it takes a target only while it sees a steady eye",
                    (drive.current or 0) + 1,
                )
            if drive.state == ENTERING and before[0] != ENTERING:
                # A new walk (the first, or after the camera section): what
                # the tracker holds now is not its result.
                reader.begin()
            self._report_drive(force=(drive.state, drive.current) != before or warn)
            if EXIT in keys:
                keys = [key for key in keys if key != EXIT]
                self._tracker.exitCalibration()
            return keys
        except Exception as e:  # noqa: BLE001 - nothing is raised into pylink's loop
            self._step_failures += 1
            log.warning("EyeLink calibration step failed", exc_info=True)
            if self._step_failures == _STEP_FAILURE_LIMIT:
                # Not left to spin with the subject at a blank screen: the
                # calibration is ended, as a failure, with the reason.
                self._step_error = RuntimeError(f"alhazen's calibration step failed: {e}")
                with contextlib.suppress(Exception):
                    self._tracker.exitCalibration()
            return []

    def _drive_target(self, position: tuple[float, float] | None) -> None:
        """A target drawn at ``position`` (centered px), or taken down
        (None): from the calibration graphics."""
        if not self._in_setup or self._drive is None:
            return
        before = self._drive.current
        self._drive.target(position)
        if self._drive.current != before:
            self._report_drive(force=True)

    def _drive_cleared(self) -> None:
        """The calibration display was set up, cleared or closed."""
        if self._in_setup and self._drive is not None:
            self._drive.display_cleared()

    def _report_drive(self, *, force: bool = False) -> None:
        """Where the calibration is, to the session's progress hook."""
        if self._drive is None:
            return
        now = self._clock.now()
        if not force and (
            now - self._drive_reported_at < DRIVE_REPORT_S
            or now - self._camera_reported_at < CAMERA_REPORT_QUIET_S
        ):
            return
        self._drive_reported_at = now
        self._report(*self._drive.progress())

    def _calibration_result(
        self, drive: CalibrationDrive, reader: ResultReader, error: RuntimeError | None
    ) -> CalibrationResult:
        """The calibration's result: what alhazen saw it do (the drive's
        outcome), with what the tracker said of it as evidence."""
        outcome = drive.outcome
        assert outcome is not None
        said = reader.outcome()
        n = target_count(self._cfg.calibration_type)
        evidence = said.describe_evidence()
        if not self._link_is_up(self._tracker):
            note = (
                f"the link to the tracker was lost after {outcome.taken} of {n} targets"
                + (f" ({error})" if error is not None else "")
                + " — check the tracker and its cable, then calibrate again"
            )
            log.error("EyeLink calibration: %s", note)
            return self._result(False, note, host_calibration=said)
        if outcome.kind in (ABANDONED, CAMERA_CLOSED):
            note = f"{outcome.note}; no fit was made"
            log.warning("EyeLink calibration: %s", note)
            return self._result(None, note, aborted=True, host_calibration=said)
        if outcome.kind == FIT:
            failure = reader.text_failure()
            if said.ok is False or failure is not None:
                why = f"result code {said.code}" if said.ok is False else f"its text is {failure!r}"
                note = (
                    f"{outcome.note}, but the tracker reports the calibration failed ({why}) "
                    "— calibrate again"
                )
                log.error("EyeLink calibration: %s", note)
                return self._result(False, note, host_calibration=said)
            note = f"{outcome.note}; {evidence}"
            log.info("EyeLink calibration: %s", note)
            return self._result(True, note, host_calibration=said)
        note = outcome.note
        if error is not None and outcome.kind == LEFT_EARLY:
            note += f" ({error})"
        note += f"; {evidence} — calibrate again"
        log.error("EyeLink calibration: %s", note)
        return self._result(False, note, host_calibration=said)

    def calibration_context(self) -> dict[str, Any]:
        """What this tracker says of itself, for matching a recorded
        calibration to it (session/startup_calibration.py): the Host PC's
        own version string. Its tracking mode is not read here."""
        try:
            return {"device": str(self._tracker.getTrackerVersionString()).strip() or None}
        except Exception as e:  # noqa: BLE001 - not known is an answer
            log.warning("EyeLink did not report its version: %s", e)
            return {"device": None}

    def reported_settings(self) -> ReportedSettings:
        """What the Host PC says the tracker is set to.

        Optional capability (protocol.py), for the run's record (settings.py).
        Each variable (``eyetracker.eyelink_read_variables``, or
        READ_VARIABLES) is asked for over the link and kept as the Host PC's
        own text.

        pylink's read is one request and one reply slot, with nothing that
        ties a reply to its request (pylink 2.2.596: ``readRequest(text)``
        returns 0 or a link error code and clears the slot;
        ``readReply()`` returns the reply's text, or an empty string while
        there is none, and goes on returning it until the next request). So
        an answer that arrives after its wait ran out would be read as the
        answer to the NEXT variable. The batch therefore ends at the first
        variable that is not answered within READ_REPLY_MS: it and every
        variable after it are listed as not reported, and none is asked. A
        request the link did not send (a nonzero code) left nothing
        outstanding, so the batch goes on after it. The Host PC must be
        idle (offline), as it is before trial 1 and at teardown.
        """
        tracker, pylink = self._tracker, self._pylink
        if tracker is None:
            raise TrackerError("reported_settings() before connect(): no EyeLink link")
        values: dict[str, Any] = {}
        missing: dict[str, str] = {}
        # The name this run's EDF has on the Host PC: chosen here, opened
        # there, and nothing in the documented API reads it back.
        applied: dict[str, Any] = {"edf_host_file": self.host_file}
        missing["edf_host_file"] = "the Host PC has no call that names its open data file"
        read_by: dict[str, str] = {}
        try:
            version = str(tracker.getTrackerVersionString()).strip()
        except Exception as e:  # noqa: BLE001 - a record, never a failure
            missing["tracker_version"] = f"getTrackerVersionString() failed: {e}"
        else:
            if version:
                values["tracker_version"] = version
                read_by["tracker_version"] = "getTrackerVersionString()"
            else:
                missing["tracker_version"] = "getTrackerVersionString() returned no text"
        sdk = getattr(pylink, "__version__", None)
        if sdk is not None:
            values["pylink_version"] = str(sdk)
            read_by["pylink_version"] = "pylink.__version__"
        else:
            missing["pylink_version"] = "this pylink has no __version__"
        names = self._cfg.eyelink_read_variables
        if names is None:
            names = READ_VARIABLES
        request = getattr(tracker, "readRequest", None)
        reply = getattr(tracker, "readReply", None)
        if request is None or reply is None:
            for name in names:
                missing[name] = "this pylink has no readRequest()/readReply()"
            return ReportedSettings(
                values=values, not_reported=missing, read_by=read_by, applied=applied
            )
        stopped: str | None = None
        for name in names:
            if stopped is not None:
                missing[name] = f"not asked: {stopped}"
                continue
            try:
                code = request(name)
            except Exception as e:  # noqa: BLE001 - a record, never a failure
                missing[name] = f"readRequest() failed: {e}"
                stopped = f"the read of {name} failed on the link ({e})"
                continue
            if code:
                # Not sent, so nothing is outstanding and the next read's
                # reply can only be its own.
                missing[name] = f"readRequest() returned link error code {code}; not sent"
                continue
            try:
                text = self._await_read_reply(reply)
            except Exception as e:  # noqa: BLE001 - a record, never a failure
                missing[name] = f"readReply() failed: {e}"
                stopped = f"the read of {name} failed on the link ({e})"
                continue
            if text is None:
                missing[name] = (
                    f"no answer from the Host PC within {READ_REPLY_MS} ms (a variable it "
                    f"does not have, or a slow link)"
                )
                stopped = (
                    f"{name} was not answered in time, and a late answer to it could not "
                    f"be told from the answer to a later read"
                )
                continue
            values[name] = text
            read_by[name] = f"readRequest({name!r})"
        if self._camera_setup is not None:
            self._camera_setup.note_reported(values)
        return ReportedSettings(
            values=values, not_reported=missing, read_by=read_by, applied=applied
        )

    def _await_read_reply(self, reply: Callable[[], Any]) -> str | None:
        """The text of the reply to the read just requested, or None when
        READ_REPLY_MS pass without one. Anything but non-blank text (None,
        an empty string, a number) is no reply yet. Waits on pylink's own
        clock (``currentTime``, ``msecDelay``) where it has one."""
        now_ms = getattr(self._pylink, "currentTime", None)
        delay = getattr(self._pylink, "msecDelay", None)
        if now_ms is None or delay is None:
            now_ms, delay = (lambda: time.monotonic() * 1000.0), (lambda ms: time.sleep(ms / 1e3))
        deadline = now_ms() + READ_REPLY_MS
        while True:
            answer = reply()
            if isinstance(answer, str) and answer.strip():
                return answer.strip()
            if now_ms() >= deadline:
                return None
            delay(1)

    def _result(
        self,
        ok: bool | None,
        note: str,
        *,
        aborted: bool = False,
        host_calibration: HostOutcome | None = None,
    ) -> CalibrationResult:
        return CalibrationResult(
            ok=ok,
            layout=self._cfg.calibration_type,
            n_targets=target_count(self._cfg.calibration_type),
            eye=self._eye_reported(),
            advance=self._advance,
            t=self._clock.now(),
            note=note,
            aborted=aborted,
            target_style=self._targets.style,
            shown=self._targets.shown_since_begin(),
            host_calibration=host_calibration,
        )

    def _eye_reported(self) -> str:
        """Which eye the tracker says it tracks, in words for the result.

        Outside a recording the tracker may have no sample to answer from;
        that is not an error here, the eye is resolved for real at every
        start_trial().
        """
        pylink = self._pylink
        try:
            eye = self._tracker.eyeAvailable()
        except RuntimeError as e:
            return f"not known yet (not reported: {e})"
        if eye == _eye_code(pylink, "RIGHT_EYE"):
            return "right (reported by the tracker)"
        if eye == _eye_code(pylink, "LEFT_EYE"):
            return "left (reported by the tracker)"
        if eye == _eye_code(pylink, "BINOCULAR"):
            if self._cfg.monocular:
                return (
                    f"both, reported by the tracker, but the rig is monocular "
                    f"({self._cfg.eye}): the Host PC did not take it, and trials will refuse "
                    f"to start"
                )
            return "both (reported by the tracker; the session reads the left)"
        return "not known yet (the tracker reports it when recording starts)"

    # ------------------------------------------------------------------
    # Per trial
    # ------------------------------------------------------------------

    @property
    def recording_eye_available(self) -> int | None:
        """The last start_trial()'s eyeAvailable() reply, even if rejected."""
        return self._recording_eye_available

    def start_trial(self, trial_index: int, status: str) -> None:
        """Open this trial's recording segment and resolve which eye to read.

        This is also where a tracker that dropped out on an earlier trial is
        found to be back, or not. Every failure here is a TrackerError that
        names the Host PC and what to check — never pylink's bare
        RuntimeError — and, when the previous trial's recording had died,
        says what it died of: a start that fails right after a dropout is
        almost always the same fault.
        """
        tracker = self._tracker
        self._recording_eye_available = None
        # What the previous segment died of, if it did: kept for the error
        # message below, since a successful start clears it.
        previous = self._dropout
        try:
            tracker.setOfflineMode()
            # Both draw on the Host PC's own screen and record nothing: one it
            # refuses is logged and kept (command_failures), and the trial
            # runs. A link that fails is the fault below. A screen that
            # draw_host_overlay() has just drawn for this trial is left as
            # drawn; any other start (a validation's segment) clears it.
            overlay_drawn, self._overlay_drawn = self._overlay_drawn, False
            if not overlay_drawn:
                self._command("clear_screen 0", required=False, drawing=True)
            # Operator-facing line on the Host PC's own screen. Distinct from
            # send_message(), which writes into the EDF that analysis reads.
            self._command(
                f"record_status_message 'Trial {trial_index}: {status}'",
                required=False,
                drawing=True,
            )
            error = tracker.startRecording(1, 1, 1, 1)
        except RuntimeError as e:
            # pylink raises RuntimeError when the link itself fails (a pulled
            # cable, a Host PC that is off). Said as a rig fault with the
            # address to check, not as the SDK's own words alone.
            raise TrackerError(
                self._start_failed(trial_index, f"the link failed ({e})", previous)
            ) from e
        if error:
            raise TrackerError(
                self._start_failed(trial_index, f"startRecording failed (code {error})", previous)
            )
        self._recording = True
        self._dropout = None
        try:
            # Let samples start flowing before the first get_gaze() of the trial.
            self._pylink.pumpDelay(100)
            # The dropout check's clock starts here, once samples have had
            # the same 100 ms to arrive that get_gaze() gets: a recording that
            # delivers nothing from here on is dead from its first frame.
            self._segment_t = self._clock.now()

            # Which eye is tracked can change mid-session (a recalibration, a
            # switch to the subject's better eye), so it is resolved per trial
            # rather than assumed — reading a stale eye returns no data at
            # all, which looks exactly like a subject who never fixates.
            eye_used = tracker.eyeAvailable()
            self._recording_eye_available = eye_used
            left_eye = _eye_code(self._pylink, "LEFT_EYE")
            right_eye = _eye_code(self._pylink, "RIGHT_EYE")
            binocular = _eye_code(self._pylink, "BINOCULAR")
            if self._cfg.monocular:
                expected = left_eye if self._cfg.eye == "left" else right_eye
                if eye_used != expected:
                    reported = {
                        left_eye: "the left eye",
                        right_eye: "the right eye",
                        binocular: "both eyes",
                    }.get(eye_used, f"no usable eye ({eye_used})")
                    # Recording on the wrong eye would read gaze from an eye
                    # the rig says is not tracked; the trial is refused, not
                    # quietly switched.
                    raise TrackerError(
                        f"EyeLink is recording {reported} at trial {trial_index}, but the rig "
                        f"is monocular on the {self._cfg.eye} eye. The Host PC did not keep "
                        f"binocular_enabled = NO / active_eye = {self._cfg.eye.upper()} (was "
                        f"the eye switched at the tracker?). Calibrate again (C while "
                        f"paused), which sends them again."
                    )
            if eye_used == right_eye:
                self._eye_index = 1
            elif eye_used in (left_eye, binocular):
                # GazeSample carries one (gx, gy), so binocular has to pick
                # one eye; left is the arbitrary-but-fixed choice.
                self._eye_index = 0
            else:
                raise TrackerError(
                    f"EyeLink eyeAvailable() reported no usable eye ({eye_used}) at trial "
                    f"{trial_index}. Check the eye image (Calibrate, then Camera), then calibrate."
                )
            # The only durable record of which eye this trial's samples came from.
            eye_name = "RIGHT" if self._eye_index == 1 else "LEFT"
            tracker.sendMessage(f"EYE_USED {self._eye_index} {eye_name}")
        except RuntimeError as e:
            # Recording started, then the link failed. The segment is open,
            # and the runner's finally will stop it over the same dead link:
            # kept as this segment's dropout, so that stop is logged rather
            # than raised — and never replaces this error with pylink's own.
            message = self._start_failed(
                trial_index, f"the link failed as recording started ({e})", previous
            )
            self._dropout = message
            raise TrackerError(message) from e

    def _start_failed(self, trial_index: int, what: str, previous: str | None) -> str:
        """The message a failed start raises with: what failed, what to check,
        and what the previous trial's recording died of, if it did."""
        before = (
            f" The previous trial's recording had already been lost: {previous}."
            if previous
            else ""
        )
        return (
            f"EyeLink could not start recording at trial {trial_index}: {what}. Check the "
            f"tracker link (the cable between this machine and the Host PC at "
            f"{self._cfg.host_ip}) and the Host PC's recording status, then start the "
            f"session again.{before}"
        )

    def stop_trial(self) -> None:
        """Close this trial's recording segment. Idempotent: a trial can end
        before start_trial() ever set recording, and the runner calls this in
        a ``finally`` regardless.

        After a dropout (recording_fault() reported one on this segment), a
        link failure here is logged rather than raised. The recording is
        already gone and the trial's fault is on its row; raising in the
        runner's ``finally`` would throw that row away and end the session
        over a stop with nothing left to stop. Whether the tracker is really
        gone is the next start_trial()'s to find out, and it says so loudly.
        Without a dropout, a failure here is as unexpected as it ever was and
        propagates.
        """
        if not self._recording:
            return
        try:
            self._pylink.pumpDelay(100)  # let buffered samples flush first
            self._tracker.stopRecording()
        except RuntimeError as e:
            if self._dropout is None:
                raise
            log.warning(
                "EyeLink stopRecording() failed after this trial's dropout (%s): %s. The "
                "recording was already lost; the next trial's start says whether the tracker "
                "is back.",
                self._dropout,
                e,
            )
        self._recording = False

    def is_recording(self) -> bool:
        """True from start_trial() to stop_trial(): the segment flag, which
        asks the tracker nothing. Whether that recording is still delivering
        is recording_fault()'s question."""
        return self._recording

    def recording_fault(self) -> str | None:
        """Optional capability (protocol.py): None while this trial's
        recording delivers, otherwise what failed — the tracker health
        check's detail.

        The session calls this every frame, so the healthy path asks the
        Host PC nothing. It reads pylink's newest link sample
        (``getNewestSample()``: a copy out of the buffer pylink's own link
        thread fills — no round trip to the Host PC) and compares its
        timestamp with the one seen before. While the Host PC records,
        samples arrive at its rate — 250 to 2000 per second, several per
        frame — and a blink is one of them, carrying the MISSING_DATA
        sentinel with a timestamp that still advances. So a newest sample
        that has not been replaced for ``max_sample_gap_ms`` is a recording
        that stopped, whatever the eye did.

        Only then is the Host PC asked why (``isRecording()``, _ask_host_why):
        the answer is what tells a pulled cable — the Host PC still recording,
        or not answering at all — from a Host PC that stopped recording, and
        which of its codes it stopped with. Asking it once, at the dropout,
        rather than every frame keeps a call whose cost on the rig is not yet
        measured out of the frame loop.
        """
        if not self._recording:
            return None
        if self._dropout is not None:
            return self._dropout  # judged already: say it again, ask nothing again
        try:
            age = self.newest_sample_age_s()
        except RuntimeError as e:
            self._dropout = f"the EyeLink link failed while its newest sample was read ({e})"
            return self._dropout
        assert age is not None  # a segment is open
        if age <= self._max_gap_s:
            return None
        self._dropout = (
            f"no new sample from the EyeLink for {age * 1000:.0f} ms (limit "
            f"{self._max_gap_s * 1000:g} ms); {self._ask_host_why()}"
        )
        return self._dropout

    def newest_sample_age_s(self) -> float | None:
        """Optional capability (protocol.py): seconds since the newest link
        sample was first seen — or since this segment began delivering, when
        none has arrived in it. None with no segment open."""
        if not self._recording:
            return None
        now = self._clock.now()
        self._note_newest_sample(now)
        return now - max(self._sample_session_t, self._segment_t)

    def _ask_host_why(self) -> str:
        """What the Host PC says about the recording, asked once the samples
        have gone stale; in words, for the fault's detail.

        Its mode is asked first (``getTrackerMode()``, which only reads
        what the link already delivered). A Host PC that is in one of its
        menus is named by it, and ``isRecording()`` is NOT called: that call
        is the C API's ``check_recording()``, which on a recording its
        operator aborted finds the "Trial Aborted" menu up, hides the
        display for it and runs it, any setup opened from it included,
        before it returns. From inside a validation that held the session
        for as long as the menu stood, with the live monitor's commands
        unanswered, and drew the Host PC's setup through the calibration
        graphics. The session never runs that menu and never chooses from
        it: the experimenter does, at the Host PC, and the procedure that
        was interrupted ends as a tracker fault, to be asked for again.

        In any other mode ``isRecording()`` is asked, as before: 0
        (TRIAL_OK) while the Host PC records, and otherwise the code
        recording ended with. Three answers, three places to look: 0 means
        the Host PC still believes it is recording, so the samples stopped
        on their way here (the cable, the network); a code means it stopped,
        and which one says whether its operator did it; no answer at all is
        a link that is down.
        """
        pylink = self._pylink
        where = f"the Host PC at {self._cfg.host_ip}"
        try:
            mode: int | None = int(self._tracker.getTrackerMode())
        except Exception:  # noqa: BLE001 - a pylink without it, or a link that is down
            mode = None
        if mode in HOST_MENU_MODES:
            return (
                f"{where} stopped recording and shows a menu of its own (tracker mode {mode}; "
                "its Trial Aborted menu is one): choose there, at the Host PC — the session "
                "selects nothing on it and did not ask isRecording(), which would wait in "
                "that menu. Then run the interrupted procedure again"
            )
        if mode is not None and mode != getattr(pylink, "EL_RECORD_MODE", EL_RECORD_MODE):
            where += f", now in {HOST_MODES.get(mode, 'a mode alhazen does not name')}"
            where += f" (tracker mode {mode}),"
        try:
            code = int(self._tracker.isRecording())
        except RuntimeError as e:
            return (
                f"{where} did not answer isRecording() ({e}): the link to it is down — check "
                f"the cable between this machine and the Host PC"
            )
        if code == getattr(pylink, "TRIAL_OK", TRIAL_OK):
            return (
                f"{where} still reports recording (isRecording 0), so the samples stopped on "
                f"their way here — check the link cable and the network between this machine "
                f"and the Host PC"
            )
        for name, (fallback, meaning) in RECORDING_ENDED.items():
            if code == getattr(pylink, name, fallback):
                return f"{where} reports recording ended (isRecording {code}, {name}): {meaning}"
        return f"{where} reports recording ended (isRecording {code}, a code alhazen does not name)"

    def simulate_dropout(self) -> str:
        """Optional capability (protocol.py), for ``alhazen check-rig`` only:
        stop the open recording through pylink without telling this backend,
        the way the Host PC stops when its operator ends a recording, so the
        check can prove recording_fault() notices a real stop."""
        if not self._recording:
            raise TrackerError("simulate_dropout() needs an open recording: start_trial() first")
        self._tracker.stopRecording()
        return (
            "stopRecording() through pylink, behind the session's back — the Host PC left "
            "record mode, as it does when its operator stops recording"
        )

    def _note_newest_sample(self, now: float) -> Any:
        """Read pylink's newest link sample and note when it was first seen;
        return it (None before any sample has arrived).

        Stamped the first time a sample is seen, and never restamped: the
        tracker's clock says whether it is new, the session clock says when.
        Mixing the two online would break invariant 2, so the tracker's time
        is only compared, never reported. Shared by get_gaze() and the
        dropout check, so the two can never disagree about which sample is
        new.
        """
        sample = self._tracker.getNewestSample()
        if sample is not None:
            tracker_time = sample.getTime()
            if tracker_time != self._sample_tracker_time:
                self._sample_tracker_time = tracker_time
                self._sample_session_t = now
        return sample

    def get_gaze(self) -> GazeSample | None:
        """Newest sample for this trial's resolved eye, or None.

        None means "no verifiable position": no sample has arrived yet, the
        resolved eye is absent from the newest sample, or the sample carries
        the MISSING_DATA sentinel (a blink). All three are routine; the
        phases decide what a gap means, this method never guesses.
        """
        sample = self._note_newest_sample(self._clock.now())
        if sample is None:
            return None

        # isLeftSample()/isRightSample() can be False even when the getter
        # still hands back a non-None (stale) struct, so this is a different
        # check from the None guard below, not a redundant one.
        if self._eye_index == 1 and not sample.isRightSample():
            return None
        if self._eye_index == 0 and not sample.isLeftSample():
            return None

        eye_data = sample.getRightEye() if self._eye_index == 1 else sample.getLeftEye()
        if eye_data is None:
            return None

        gx, gy = eye_data.getGaze()
        missing = getattr(self._pylink, "MISSING_DATA", MISSING_DATA)
        if is_missing_gaze(gx, gy, missing):
            return None  # a blink: data arrived, and it says "no eye"
        return GazeSample(gx=gx, gy=gy, t=self._sample_session_t, time_base=TIME_BASE_FIRST_READ)

    def send_message(self, text: str) -> None:
        """Write one message into the EDF.

        Forwarded verbatim: what the text says is the message subscriber's
        business (devices/eyetracker/messages.py), not this method's. A link
        failure raises (invariant 6) — except right after a dropout on this
        trial, when the engine's own TRIAL_END is on its way here over a link
        the dropout already explains. Raising then would end the session
        inside the trial's own bookkeeping and lose its row, so the message
        is logged as unwritten instead, and the next start_trial() finds out
        loudly whether the tracker is back.
        """
        try:
            self._tracker.sendMessage(text)
        except RuntimeError as e:
            if self._dropout is None:
                raise
            log.warning(
                "EyeLink message %r was not written into the EDF: the link failed (%s) after "
                "this trial's dropout (%s)",
                text,
                e,
                self._dropout,
            )

    def draw_host_overlay(self, shapes: list[HostShape]) -> None:
        """Draw the coming trial's cross and boxes on the Host PC's own
        screen. Called BEFORE the trial's ``start_trial()``: the Host PC
        takes its drawing commands while offline, not while it records, so
        the screen is cleared and drawn here and the recording starts on it.

        Each command ends with its color (``draw_cross x y color``,
        ``draw_box x1 y1 x2 y2 color``). The drawing is a courtesy to
        whoever watches the Host PC: one it refuses is logged and kept
        (``command_failures``) and the trial runs. A link that fails is
        left for ``start_trial()``, called next, which meets the same link
        and says so as the rig fault it is. Asked for while a recording is
        open, nothing is sent.
        """
        if self._recording:
            log.warning(
                "EyeLink Host PC overlay not drawn: a recording is open, and the Host PC "
                "draws only while offline (draw_host_overlay() comes before start_trial())"
            )
            return
        color = HOST_OVERLAY_COLOR
        try:
            self._tracker.setOfflineMode()
            self._command("clear_screen 0", required=False, drawing=True)
            for shape in shapes:
                if shape.kind == "cross":
                    text = f"draw_cross {shape.x1} {shape.y1} {color}"
                else:
                    text = f"draw_box {shape.x1} {shape.y1} {shape.x2} {shape.y2} {color}"
                self._command(text, required=False, drawing=True)
        except RuntimeError as e:
            log.warning(
                "EyeLink Host PC overlay not drawn: the link failed (%s); the recording "
                "that starts next will meet the same link",
                e,
            )
            return
        self._overlay_drawn = True

    # ------------------------------------------------------------------
    # Teardown
    # ------------------------------------------------------------------

    def shutdown(self, edf_destination: Path | None, /) -> None:
        """Close the EDF, retrieve it from the Host PC, and drop the link.

        A failed transfer *raises*: the EDF is the only permanent record of
        the session's eye data and it lives on the Host PC's disk. Swallowing
        a failure here is how a completed session's eye data quietly never
        makes it off that machine.

        So does a link that is down, or dies, before the transfer, whenever a
        destination says a run wants its EDF. A warning in the log is not
        something the runner can see: the run would be recorded as complete
        with its eye data still on the Host PC. Raised, it is a failed
        teardown step, so the run ends ``failed`` and the message says
        where the file is. With no destination (check-rig, the accuracy
        measurement) nothing was asked for and nothing is lost, so a link
        found down is logged and the check is not failed over it; a link
        that fails while the EDF is being closed is a TrackerError all the
        same, which check-rig reports as a failed check.

        Whatever happened, the link is released (``close()``) in a
        ``finally``, as the TRACKPixx3 backend releases its device: nothing
        after teardown would close it otherwise. When close() fails as well,
        the error already on its way out is the one that propagates — it is
        the one that names the EDF — and close()'s is logged rather than
        lost.
        """
        if self._tracker is None:
            return  # connect() never ran: no file was ever opened
        # The error leaving the EDF steps, if one is: what the finally checks
        # before letting a failed close() raise over it. BaseException, not
        # Exception: a Ctrl+C during the 500 ms wait must not be replaced by
        # close()'s error either.
        failure: BaseException | None = None
        try:
            self._close_edf(edf_destination)
        except BaseException as e:
            failure = e
            raise
        finally:
            try:
                # Called whether or not the link is up, as SR Research's own
                # example scripts do at the end of a session: it is what
                # releases pylink's side of the connection.
                self._tracker.close()
            except Exception as e:  # pylink's error types are not all documented
                if failure is None:
                    raise  # nothing else failed: a link that will not close is the fault
                log.error(
                    "EyeLink close() failed as well (%s), after the shutdown had already "
                    "failed (%s)",
                    e,
                    failure,
                )

    def _close_edf(self, edf_destination: Path | None) -> None:
        """_close_and_retrieve(), with this file's own record kept in step:
        cleared once the EDF is retrieved and verified (or none was asked
        for), left saying where the file belongs when it was not. No other
        file's record is touched."""
        try:
            self._close_and_retrieve(edf_destination)
        except TrackerError as e:
            if edf_destination is not None:
                self._mark_host_file(host_files.NOT_RETRIEVED, edf_destination, str(e))
            else:
                self._clear_host_file_record()
            raise
        self._clear_host_file_record()

    def _close_and_retrieve(self, edf_destination: Path | None) -> None:
        """Close the EDF on the Host PC and, given a destination, retrieve it.

        Raises a TrackerError naming the file whenever a destination was
        given and the EDF did not arrive there. Without one, a link found
        down is logged, and one that fails while the EDF closes is still a
        TrackerError (not pylink's RuntimeError), so a check reports it.
        """
        if not self._tracker.isConnected():
            if edf_destination is None:
                # Nothing to retrieve and nothing lost: the file on the Host PC
                # is a check's test recording, not a session's data.
                log.warning(
                    "EyeLink link is down at shutdown; no recording was asked for, so none "
                    "is retrieved ('%s' is left on the Host PC at %s)",
                    self.host_file,
                    self._cfg.host_ip,
                )
                return
            raise TrackerError(
                self._edf_not_retrieved(
                    edf_destination, "the link to the Host PC is down at shutdown"
                )
            )

        try:
            if self._recording:
                # The session can end mid-trial (quit, abort); stop_trial()
                # owns the correct flush-then-stop sequence, so delegate
                # rather than re-deriving it here.
                self.stop_trial()

            self._tracker.setOfflineMode()
            # Draws on the Host PC's screen only: a refusal is logged.
            self._command("clear_screen 0", required=False)
            # Give the Host PC time to finish writing before the handle closes.
            # msecDelay (a plain wait), not pumpDelay: nothing is driving a
            # window here. The EDF is irreplaceable, so this is not optional.
            self._pylink.msecDelay(500)
            close_error = self._tracker.closeDataFile()
        except RuntimeError as e:
            # pylink raises RuntimeError when the link fails. Up when
            # isConnected() was asked and gone a moment later is the same lost
            # retrieval as a link found down, and is said the same way: in
            # words that name the file, not pylink's, which name nothing.
            if edf_destination is None:
                # No run behind it (check-rig, the accuracy measurement), so
                # nothing is lost — but a link that dies here is still a
                # fault, and raised as pylink's bare RuntimeError it went
                # past check-rig's `except AlhazenError` as a traceback
                # instead of a failed check.
                raise TrackerError(
                    f"the EyeLink failed while closing the EDF ({e}); no recording was "
                    f"asked for, so nothing is lost ('{self.host_file}' is left "
                    f"on the Host PC at {self._cfg.host_ip}). Check the link to the Host PC."
                ) from e
            raise TrackerError(
                self._edf_not_retrieved(
                    edf_destination, f"the EyeLink failed while closing the EDF ({e})"
                )
            ) from e

        if close_error:
            # pylink answers 0 for a file it closed. The session is over, so
            # this is said, and the retrieval is still tried: what arrives is
            # verified below.
            log.error(
                "EyeLink closeDataFile() answered code %s for '%s'; retrieving it all the same",
                close_error,
                self.host_file,
            )

        if edf_destination is not None:
            try:
                received = self._tracker.receiveDataFile(self.host_file, str(edf_destination))
            except RuntimeError as e:
                raise EyeLinkDataFileError(
                    f"failed to retrieve EDF '{self.host_file}' from the "
                    f"EyeLink Host PC to {edf_destination}: {e}. The recording should still "
                    f"be on the Host PC's disk — retrieve it manually before wiping anything."
                ) from e
            self._verify_transfer(edf_destination, received)

    def _verify_transfer(self, edf_destination: Path, received: Any) -> None:
        """Check the EDF arrived: receiveDataFile() returning is not that.

        pylink's receiveDataFile() answers the file's size in bytes, 0 for a
        transfer that was cancelled and a negative code for one that failed,
        without raising. The file on disk must exist, hold something, and,
        where pylink gave a size, be that size.
        """
        edf = self.host_file
        what: str | None = None
        size_said = (
            received if isinstance(received, int) and not isinstance(received, bool) else None
        )
        if size_said is not None and size_said > 0:
            self._edf_bytes_said = size_said
        if size_said is not None and size_said <= 0:
            what = f"the transfer answered {size_said} (0 is cancelled, negative is an error)"
        else:
            fault = host_files.edf_fault(edf_destination, size_said)
            what = f"the transfer returned but {fault}" if fault is not None else None
        size = edf_destination.stat().st_size if what is None else 0
        if what is not None:
            raise EyeLinkDataFileError(self._edf_not_retrieved(edf_destination, what))
        log.info(
            "EyeLink EDF '%s' retrieved to %s (%d bytes, verified)", edf, edf_destination, size
        )

    def _edf_not_retrieved(self, edf_destination: Path, what: str) -> str:
        """The message for a run whose EDF never left the Host PC: what
        failed, the name the file has there, and where it belongs.

        The file is safe from later sessions, which each open a name of
        their own; it is still the only copy until someone copies it.
        """
        edf = self.host_file
        return (
            f"EyeLink EDF '{edf}' was not retrieved: {what}. This run's eye data is still on "
            f"the Host PC at {self._cfg.host_ip}, as '{edf}' — copy it from there by hand to "
            f"{edf_destination}. Later sessions record under other names and leave it as it "
            f"is, and each warns of it until it is at that path."
        )
