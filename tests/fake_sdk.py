"""Stand-ins for the two eye-tracker SDKs, shared by every test that drives a
real tracker backend: the backends' own unit tests, check-rig's, and the
sessions that run on one.

``pylink`` and ``pypixxlib`` ship only with the vendors' own installers and
are imported inside each backend's ``connect()`` (invariant 7), so a test
installs one of these into ``sys.modules`` first and the backend imports it
none the wiser. They are simulations written from what alhazen's code assumes
the SDKs do, in one place — not recordings of real devices. The rig
verification checklist in docs/eye-tracker.md is how those assumptions get
checked against the hardware.
"""

from __future__ import annotations

import ctypes
import math
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from alhazen.testing import FakeClock

# ---------------------------------------------------------------------------
# pylink: an EyeLink Host PC that records
# ---------------------------------------------------------------------------

# The pylink constants the EyeLink backend reads, with the values SR
# Research's eyelink.h gives them.
LEFT_EYE, RIGHT_EYE, BINOCULAR = 0, 1, 2
MISSING_DATA = -32768.0
TRIAL_OK = 0
TRIAL_ERROR = -1
REPEAT_TRIAL = 1
SKIP_TRIAL = 2
ABORT_EXPT = 3


# How many arguments each of the Host PC's drawing commands takes, its
# color (the last) included. For draw_cross SR's guide lists the color among
# the arguments and leaves it out of the synopsis: held here as required,
# which is what a rig's "Unexpected EOL" supports.
DRAWING_ARITY = {"clear_screen": 1, "draw_cross": 3, "draw_box": 5}


class FakeLinkSample:
    """One link sample: the eye's gaze and the tracker's own timestamp in ms,
    which — like the real one — stays the same for as long as no newer
    sample has arrived."""

    def __init__(self, gx: float, gy: float, tracker_ms: float, eye: int = LEFT_EYE) -> None:
        self._gaze = (gx, gy)
        self._time = tracker_ms
        self._eye = eye

    def getTime(self) -> float:  # noqa: N802 - pylink's names
        return self._time

    def isLeftSample(self) -> bool:  # noqa: N802
        return self._eye in (LEFT_EYE, BINOCULAR)

    def isRightSample(self) -> bool:  # noqa: N802
        return self._eye in (RIGHT_EYE, BINOCULAR)

    def getLeftEye(self) -> types.SimpleNamespace:  # noqa: N802
        return types.SimpleNamespace(getGaze=lambda: self._gaze)

    def getRightEye(self) -> types.SimpleNamespace:  # noqa: N802
        return types.SimpleNamespace(getGaze=lambda: self._gaze)


class FakeHostDisk:
    """The EDF files on a Host PC's disk, by name.

    As on the Host PC: names that differ only by case are one file, and opening a
    name that exists replaces the file without an error (``open_data_file``
    cannot be told to refuse). ``replaced`` lists every name that happened
    to, which is what a test asserts stays empty; ``received`` lists every
    name a transfer asked for.
    """

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.names: dict[str, str] = {}
        self.opened: list[str] = []
        self.replaced: list[str] = []
        self.received: list[str] = []

    def open(self, name: str) -> None:
        key = name.casefold()
        if key in self.files:
            self.replaced.append(self.names[key])
        self.files[key] = b""
        self.names[key] = name
        self.opened.append(name)

    def write(self, name: str, data: bytes) -> None:
        self.files[name.casefold()] = data

    def holds(self, name: str) -> bytes | None:
        return self.files.get(name.casefold())


class FakeEyeLinkHost:
    """``pylink.EyeLink``, simulating a Host PC that records over the link.

    While it records it takes a sample every ``1 / rate_hz`` of the session
    clock, stamped on its own clock in ms, and ``getNewestSample()`` hands
    back the newest: a new sample once the clock has moved on a tick, the same
    one when it has not — a repeat, as on the real link. A blink is a sample
    like any other, its gaze the MISSING_DATA sentinel (set ``gaze``). Once
    recording stops, for whatever reason, the newest sample freezes.

    The ways a recording stops, as a test chooses:

    - ``host_stop(code)``: the Host PC leaves record mode, and
      ``isRecording()`` answers ``code`` — TRIAL_ERROR, or the code of the
      operator's choice on the Host PC's abort menu;
    - ``pull_cable()``: samples stop arriving, while the Host PC — as far as
      pylink last heard — still records (``isRecording()`` is 0);
    - ``link_down()``: samples stop, and every call that talks to the Host PC
      raises RuntimeError, as pylink does on a dead link;
    - ``stop_at_s``: ``host_stop()`` by itself at that session time.
    """

    def __init__(
        self,
        host_ip: str,
        clock: FakeClock,
        rate_hz: float = 1000.0,
        disk: FakeHostDisk | None = None,
    ) -> None:
        # The Host PC's disk, which outlasts a link: shared by every host an
        # installed pylink makes (install_fake_pylink).
        self.disk = disk if disk is not None else FakeHostDisk()
        self.host_ip = host_ip
        self.clock = clock
        self.rate_hz = rate_hz
        self.recording = False
        self.delivering = False
        self.link_up = True
        # What isRecording() answers once recording has stopped.
        self.ended_with = TRIAL_ERROR
        self.gaze: tuple[float, float] = (960.0, 540.0)
        self.eye = LEFT_EYE
        # What startRecording() returns: 0 is success, anything else a code.
        self.start_error = 0
        self.stop_at_s: float | None = None
        self.newest: FakeLinkSample | None = None
        self.commands: list[str] = []
        self.messages: list[str] = []
        self.data_file: str | None = None
        self.recordings_started = 0
        self.stop_calls = 0
        self.isrecording_calls = 0
        self.closed = False
        # Commands this Host PC does not know, by their first word: the
        # command still goes over the link (sendCommand() answers 0), and
        # commandResult() answers ``refused_code`` for it, as a Host PC does.
        self.refused_commands: set[str] = set()
        # Every call that changed what the Host PC is doing or drew on its
        # screen, in order: "offline", "record", "stop", and each command.
        self.calls: list[str] = []
        # Commands (by first word) the Host PC cannot parse: pylink raises
        # RuntimeError for them, with the link still up.
        self.unparsed_commands: set[str] = set()
        self.refused_code = 1
        self.last_result = 0
        # What openDataFile() answers: 0, or the Host PC's code for a file
        # name it would not open.
        self.open_error = 0
        # How receiveDataFile() goes: "ok" writes the file and answers its
        # size; "cancelled" answers 0 and writes nothing; "partial" writes
        # half and answers the whole size; "nothing" answers the size and
        # writes nothing.
        self.transfer = "ok"
        self.edf_bytes = b"EDF"
        # What the Host PC answers a read of (readRequest / readReply), by
        # variable name, in its own text. A name not here is never answered.
        self.variables: dict[str, str] = {
            "sample_rate": f"{rate_hz:.2f}",
            "elcl_select_configuration": "MTABLER",
            "elcl_tt_power": "2",
            "heuristic_filter": "1 2",
            "pupil_size_diameter": "NO",
            "use_ellipse_fitter": "NO",
            "corneal_mode": "YES",
            "binocular_enabled": "NO",
            "active_eye": "LEFT",
            "recording_parse_type": "GAZE",
            "select_parser_configuration": "0",
            "saccade_velocity_threshold": "30",
            "saccade_acceleration_threshold": "8000",
            "saccade_motion_threshold": "0.1",
            "saccade_pursuit_fixup": "60",
            "fixation_update_interval": "0",
            "file_event_filter": "LEFT,RIGHT,FIXATION,SACCADE,BLINK,MESSAGE,BUTTON,INPUT",
            "file_sample_data": "LEFT,RIGHT,GAZE,HREF,PUPIL,AREA,GAZERES,BUTTON,STATUS,INPUT",
            "link_event_filter": "LEFT,RIGHT,FIXATION,SACCADE,BLINK,BUTTON,FIXUPDATE,INPUT",
            "link_sample_data": "LEFT,RIGHT,GAZE,GAZERES,AREA,STATUS,INPUT",
            "calibration_type": "HV5",
            "enable_automatic_calibration": "NO",
            "screen_pixel_coords": "0 0 1919 1079",
        }
        # As pylink: one reply slot for reads. readRequest() empties it and
        # returns 0 (or ``read_request_code``, a link error, sending
        # nothing); readReply() returns the slot's text, an empty string
        # while there is none, and the same text again until the next
        # request. ``read_delay_s`` holds an answer back by that much
        # simulated time, by variable name: it lands in the slot when it
        # arrives, whatever was asked since.
        self.read_requests: list[str] = []
        self.read_request_code = 0
        self.read_delay_s: dict[str, float] = {}
        self._read_slot = ""
        self._read_pending: list[tuple[float, str]] = []

    # --- the ways a recording stops -------------------------------------

    def host_stop(self, code: int = TRIAL_ERROR) -> None:
        self.recording = False
        self.delivering = False
        self.ended_with = code

    def pull_cable(self) -> None:
        self.delivering = False

    def link_down(self) -> None:
        self.link_up = False
        self.delivering = False

    def _scheduled_stop(self) -> None:
        if self.stop_at_s is not None and self.recording and self.clock.now() >= self.stop_at_s:
            self.stop_at_s = None
            self.host_stop()

    def _talk(self) -> None:
        """Every call that goes to the Host PC: refused on a dead link."""
        self._scheduled_stop()
        if not self.link_up:
            raise RuntimeError("link terminated")

    # --- pylink.EyeLink -------------------------------------------------

    def openDataFile(self, name: str) -> int:  # noqa: N802 - pylink's names
        self._talk()
        if self.open_error:
            return self.open_error
        self.data_file = name
        self.disk.open(name)
        return 0

    def sendCommand(self, text: str) -> int:  # noqa: N802
        self._talk()
        self.commands.append(text)
        self.calls.append(text)
        word = text.split()[0] if text.split() else ""
        # The Host PC's drawing commands as SR documents them: taken while
        # offline, never while recording, and each ending with a color 0-15.
        # One short of its arguments is "Unexpected EOL", raised by pylink.
        arity = DRAWING_ARITY.get(word)
        if arity is not None:
            if self.recording:
                raise RuntimeError(f"{word}: the Host PC is recording, it draws only offline")
            args = text.split()[1:]
            if len(args) < arity:
                raise RuntimeError("Unexpected EOL")
            if len(args) > arity or not all(a.lstrip("-").isdigit() for a in args):
                raise RuntimeError(f"{word}: bad arguments {args}")
            if not 0 <= int(args[-1]) <= 15:
                raise RuntimeError(f"{word}: color {args[-1]} is not 0 to 15")
        if word in self.unparsed_commands:
            raise RuntimeError(f"{word}: Unknown command")
        self.last_result = self.refused_code if word in self.refused_commands else 0
        return 0

    def commandResult(self) -> int:  # noqa: N802
        self._talk()
        return self.last_result

    def readRequest(self, name: str) -> int:  # noqa: N802
        self._talk()
        if self.read_request_code:
            return self.read_request_code
        self.read_requests.append(name)
        self._read_slot = ""
        if name in self.variables:
            arrives = self.clock.now() + self.read_delay_s.get(name, 0.0)
            self._read_pending.append((arrives, self.variables[name]))
        return 0

    def readReply(self) -> str:  # noqa: N802
        self._talk()
        now = self.clock.now()
        for arrives, text in [p for p in self._read_pending if p[0] <= now]:
            self._read_slot = text
            self._read_pending.remove((arrives, text))
        return self._read_slot

    def sendMessage(self, text: str) -> None:  # noqa: N802
        self._talk()
        self.messages.append(text)

    def setOfflineMode(self) -> None:  # noqa: N802
        # Offline is "not recording" on the Host PC.
        self._talk()
        self.calls.append("offline")
        self.recording = False
        self.delivering = False

    def startRecording(self, *flags: int) -> int:  # noqa: N802
        self._talk()
        if self.start_error:
            return self.start_error
        self.recording = True
        self.delivering = True
        self.calls.append("record")
        self.recordings_started += 1
        return 0

    def stopRecording(self) -> None:  # noqa: N802
        self._talk()
        self.stop_calls += 1
        self.calls.append("stop")
        self.recording = False
        self.delivering = False

    def isRecording(self) -> int:  # noqa: N802
        self.isrecording_calls += 1
        self._talk()
        return TRIAL_OK if self.recording else self.ended_with

    def eyeAvailable(self) -> int:  # noqa: N802
        self._talk()
        return self.eye

    def getNewestSample(self) -> FakeLinkSample | None:  # noqa: N802
        # A copy out of pylink's own buffer: never raises, and on a dead
        # link simply keeps handing back the last sample that arrived.
        self._scheduled_stop()
        if self.recording and self.delivering:
            tick_ms = math.floor(self.clock.now() * self.rate_hz) * 1000.0 / self.rate_hz
            if self.newest is None or self.newest.getTime() != tick_ms:
                self.newest = FakeLinkSample(*self.gaze, tick_ms, eye=self.eye)
        return self.newest

    def isConnected(self) -> int:  # noqa: N802
        return 1 if self.link_up else 0

    def closeDataFile(self) -> int:  # noqa: N802
        self._talk()
        if self.data_file is not None:
            self.disk.write(self.data_file, self.edf_bytes)
        return 0

    def receiveDataFile(self, source: str, destination: str) -> int:  # noqa: N802
        self._talk()
        self.disk.received.append(source)
        size = len(self.edf_bytes)
        if self.transfer == "cancelled":
            return 0
        if self.transfer == "partial":
            Path(destination).write_bytes(self.edf_bytes[: size // 2])
        elif self.transfer == "ok":
            Path(destination).write_bytes(self.edf_bytes)
        return size

    def close(self) -> None:
        self.closed = True

    def getTrackerVersionString(self) -> str:  # noqa: N802
        return "EYELINK CL 5.15"


def install_fake_pylink(monkeypatch: Any, clock: FakeClock, rate_hz: float = 1000.0) -> Any:
    """Put a pylink whose ``EyeLink()`` is a FakeEyeLinkHost on ``clock`` into
    ``sys.modules`` for one test; the returned namespace lists the hosts
    made (``hosts``) and holds the module.

    ``pumpDelay`` and ``msecDelay`` wait on the real SDK; here they move the
    simulated clock on, so samples keep arriving while the backend waits, as
    they would on the rig.
    """
    module = types.ModuleType("pylink")
    hosts: list[FakeEyeLinkHost] = []
    disk = FakeHostDisk()

    def make(host_ip: str) -> FakeEyeLinkHost:
        host = FakeEyeLinkHost(host_ip, clock, rate_hz, disk)
        hosts.append(host)
        return host

    module.EyeLink = make  # type: ignore[attr-defined]
    module.EyeLinkCustomDisplay = object  # type: ignore[attr-defined]
    module.openGraphicsEx = lambda graphics: None  # type: ignore[attr-defined]
    module.pumpDelay = lambda ms: clock.advance(ms / 1000.0)  # type: ignore[attr-defined]
    module.msecDelay = lambda ms: clock.advance(ms / 1000.0)  # type: ignore[attr-defined]
    module.currentTime = lambda: clock.now() * 1000.0  # type: ignore[attr-defined]
    for name, value in {
        "LEFT_EYE": LEFT_EYE,
        "RIGHT_EYE": RIGHT_EYE,
        "BINOCULAR": BINOCULAR,
        "MISSING_DATA": MISSING_DATA,
        "TRIAL_OK": TRIAL_OK,
        "TRIAL_ERROR": TRIAL_ERROR,
        "REPEAT_TRIAL": REPEAT_TRIAL,
        "SKIP_TRIAL": SKIP_TRIAL,
        "ABORT_EXPT": ABORT_EXPT,
    }.items():
        setattr(module, name, value)
    monkeypatch.setitem(sys.modules, "pylink", module)
    return types.SimpleNamespace(module=module, hosts=hosts, clock=clock, disk=disk)


# ---------------------------------------------------------------------------
# pypixxlib: a TRACKPixx3 on a DATAPixx3
# ---------------------------------------------------------------------------

# The sticky error a USB transfer to a device that has gone away leaves in
# libdpx (FakeLibdpx.unplug): its free functions do not raise.
USB_GONE = "DPX_ERR_USB_REQ_FAILED"


def per_eye(*, right: tuple[float, float], left: tuple[float, float]) -> list[float]:
    """A four-value per-eye array the way the TRACKPixx3 hands one back: the
    RIGHT eye's pair first, then the LEFT's — gaze, raw eye vectors, pupil
    sizes, calibration raw vectors alike (the evidence is at
    devices/eyetracker/viewpixx.py, NATIVE_EYE_ORDER). Written out here
    rather than taken from that constant, so the tests hold the backend to
    the device's order rather than to itself.
    """
    return [*right, *left]


class FakeDllFunction:
    """A ctypes export: callable, with argtypes/restype the caller sets."""

    def __init__(self, function: Callable[..., Any]) -> None:
        self._function = function
        self.argtypes: Any = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> Any:
        return self._function(*args)


class FakeDll:
    """``ctypes.CDLL`` by name: a missing export raises AttributeError, as ctypes does."""

    def __init__(self, exports: dict[str, Callable[..., Any]]) -> None:
        self.exports = {name: FakeDllFunction(f) for name, f in exports.items()}

    def __getitem__(self, name: str) -> FakeDllFunction:
        try:
            return self.exports[name]
        except KeyError:
            raise AttributeError(f"function '{name}' not found") from None


class FakeLibdpx:
    """Stand-in for pypixxlib's ``_libdpx``: the free functions connect() uses
    to bring the tracker up, and libdpx's sticky error flag.
    """

    def __init__(self) -> None:
        self.selected: str | None = None
        self.overlay_hidden = False
        self.awake = False
        self.cache_updates = 0
        self.calibration_clears = 0
        # Every call that goes through _call(), in order.
        self.call_log: list[str] = []
        # The pupil-size calibration (a correction by pupil size the device
        # keeps across sessions) and how often it was cleared.
        self.pupil_size_calibrated = False
        self.pupil_size_clears = 0
        self.search_limit_clears = 0
        # The camera setup's registers (trackpixx_camera.py). A test sets
        # search_limits_enabled to None for a library that cannot say, turns
        # mode_reads_return off for an older wrapper that discards the reply,
        # and search_limit_writes_ignored on for a device that keeps its own.
        self.search_limits_enabled: bool | None = False
        self.search_limit_writes_ignored = False
        self.tracking_mode = 0
        self.species_mode = 0
        self.mode_reads_return = True
        # Each corneal reflection's centre in the camera image, right eye
        # first like every array kept here; (0, 0) is "no reflection".
        self.reflections: list[float] = per_eye(right=(21.0, 13.0), left=(9.0, 11.0))
        # px per mm at the lens and distance set; None: 12 px/mm is not
        # reported (the call answers 0).
        self.pixel_density = 0.0
        self.error = "DPX_SUCCESS"
        self.error_string = "Function executed successfully"
        # The sample ring: where the device says it is, and whether it runs.
        self.freerun = False
        self.buffer_base = 0
        self.arms = 0
        # Every per-eye array below is in the device's own order, right eye
        # first (per_eye). Pupil ellipse semi-axes (right major/minor, left
        # major/minor); all zero is the device's "no eye in the image".
        self.pupils: list[float] = per_eye(right=(3.0, 2.0), left=(3.0, 2.0))
        # Each pupil's centre in the camera image: camera px from the image's
        # top-left corner, x to the right and y down. Inside the default
        # 32 x 24 image below.
        self.pupil_centres: list[float] = per_eye(right=(20.0, 12.0), left=(8.0, 10.0))
        # The gaze report TPxBestPolyGetEyePosition writes: calibrated
        # positions and raw eye vectors, [x_right, y_right, x_left, y_left].
        # Raw vectors of a tracked eye are plain numbers; the device's own
        # buffers start at zero, which the backend reads as "not measured".
        self.positions: list[float] = per_eye(right=(0.0, 0.0), left=(0.0, 0.0))
        self.raw_positions: list[float] = per_eye(right=(1.5, -0.5), left=(1.4, -0.4))
        self.reads = 0
        # The calibration sampling call that returns raw vectors records into
        # the device's own list (FakeTrackPixx shares it), and answers with
        # [x_right, y_right, x_left, y_left] for a target. With these
        # coefficients the fit maps (raw - 1) x 100 back onto the screen, so
        # raw = target / 100 + 1 is a perfect calibration. Never exactly zero:
        # a zero raw vector is how the device reports an eye it did not measure.
        # The device whose per-target method the raw-returning call goes
        # through (set by FakeTrackPixx).
        self.device: Any = None
        self.raw_at_target: Callable[[float, float], tuple[float, float, float, float]] = (
            lambda x, y: (x / 100.0 + 1.0, y / 100.0 + 1.0, x / 100.0 + 1.0, y / 100.0 + 1.0)
        )
        identity_x = [-100.0, 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        identity_y = [-100.0, 0.0, 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        self.calibration_coefficients = identity_x + identity_y + identity_x + identity_y
        self.coefficient_error: str | None = None
        # The expected iris size register, and the largest value it keeps: a
        # test lowers the cap to mimic a device that clamps what it cannot hold.
        self.iris_size = 90
        self.iris_register_max = 10_000
        # The illuminator register, read and written through the free
        # functions (the live monitor's IR intensity), and its own cap.
        self.led_level = 6
        self.led_register_max = 8
        # The fixed pupil threshold: pypixxlib 1.9 does not wrap it, so the
        # backend reaches it through DPxDll, like the real library's exports.
        # None is automatic; a test empties `exports` to mimic an older DLL.
        self.pupil_threshold: int | None = None
        self.pupil_register_max = 255
        self.DPxDll = FakeDll(
            {
                "TPxSetFixedPupilThreshold": self._set_fixed_pupil_threshold,
                "TPxGetFixedPupilThreshold": lambda: self.pupil_threshold or 0,
                "TPxDisableFixedPupilThreshold": self._disable_fixed_pupil_threshold,
                "TPxEnableSearchLimits": lambda: self._switch_search_limits(True),
                "TPxDisableSearchLimits": lambda: self._switch_search_limits(False),
                "TPxIsSearchLimitsEnabled": lambda: (
                    None if self.search_limits_enabled is None else int(self.search_limits_enabled)
                ),
            }
        )
        # The camera image TPxGetImagePtr hands back: 8-bit grey, row-major.
        # None is the library's NULL pointer (no image available).
        self.image: np.ndarray | None = np.full((24, 32), 200, dtype=np.uint8)
        self.image_reads = 0
        # What reading the image does to the ring, if anything — a hook a
        # test sets to mimic a device call that re-points the buffer.
        self.on_image_read: Callable[[], None] | None = None
        # A device that went away (the USB cable pulled, the DATAPixx3 off):
        # every transfer fails into the sticky error flag, and the free
        # functions carry on without raising — the gaze read leaves its
        # buffers untouched, the register cache keeps its last values.
        self.unplugged = False
        self._init_schedule()
        self._init_dout()
        self._init_dac()

    def unplug(self) -> None:
        """The device goes away (see ``unplugged``)."""
        self.unplugged = True

    def _transfer_failed(self) -> bool:
        if self.unplugged:
            self.error = USB_GONE
            self.error_string = "USB request failed"
        return self.unplugged

    def TPxGetImagePtr(self):  # noqa: N802 - vendor's name
        self.image_reads += 1
        if self.on_image_read is not None:
            self.on_image_read()
        if self.image is None:
            return ctypes.POINTER(ctypes.c_byte)(), 0, 0
        height, width = self.image.shape
        # Kept alive on the fake so the pointer stays valid until the
        # backend has copied out of it, as the device's own buffer would.
        self._image_buffer = (ctypes.c_byte * (height * width))(
            *(int(v) - 256 if v > 127 else int(v) for v in self.image.ravel())
        )
        pointer = ctypes.cast(self._image_buffer, ctypes.POINTER(ctypes.c_byte))
        return pointer, height, width

    def TPxGetEyePositionDuringCalib_returnsRaw(self, x, y, eye):  # noqa: N802 - vendor's
        # The same device call as pypixxlib's wrapper, with the raw vectors
        # handed back. Routed through the device's own method, so a test
        # that patches that method (to mimic the device un-arming the
        # sample ring) sees this call too, and every target is recorded once.
        self.device.getEyePositionDuringCalib(x, y, eye)
        return list(self.raw_at_target(x, y))

    def TPxGetCalibCoeffs(self):  # noqa: N802 - vendor's name
        if self.coefficient_error is not None:
            self.error = self.coefficient_error
        return list(self.calibration_coefficients)

    def TPxGetIrisExpectedSize(self) -> int:  # noqa: N802 - vendor's name
        return self.iris_size

    def TPxSetIrisExpectedSize(self, size: int) -> None:  # noqa: N802 - vendor's name
        self.iris_size = min(int(size), self.iris_register_max)

    def TPxGetLEDIntensity(self) -> int:  # noqa: N802 - vendor's name
        return self.led_level

    # What the device reports of its camera setup (the run's settings record).
    median_filter = 1
    hdr = 0
    distance_mm = 600  # TPxGetDistance answers in mm
    lens = 1
    search_limits = ([0, 0, 0, 0], [0, 0, 0, 0])
    part_number = 3410

    def TPxIsMedianFilterEnabled(self) -> int:  # noqa: N802 - vendor's name
        return self.median_filter

    def TPxIsHDREnabledCall(self) -> int:  # noqa: N802 - pypixxlib's name for it
        return self.hdr

    def TPxGetDistance(self) -> int:  # noqa: N802 - vendor's name
        return self.distance_mm

    def TPxGetLens(self) -> int:  # noqa: N802 - vendor's name
        return self.lens

    def _switch_search_limits(self, on: bool) -> None:
        self._call("TPxEnableSearchLimits" if on else "TPxDisableSearchLimits")
        if self.search_limits_enabled is not None:
            self.search_limits_enabled = on

    def TPxGetSearchLimits(self) -> tuple[list[int], list[int]]:  # noqa: N802 - vendor's name
        return self.search_limits

    def DPxGetPartNumber(self) -> int:  # noqa: N802 - vendor's name
        return self.part_number

    def TPxSetLEDIntensity(self, level: int) -> None:  # noqa: N802 - vendor's name
        # Every level the library was asked to write, clamped or not.
        self.__dict__.setdefault("led_calls", []).append(int(level))
        self.led_level = min(int(level), self.led_register_max)

    def _set_fixed_pupil_threshold(self, value: int) -> None:
        self.pupil_threshold = min(int(value), self.pupil_register_max)

    def _disable_fixed_pupil_threshold(self) -> None:
        self.pupil_threshold = None

    def TPxSetBuff(self, base: int, size: int) -> None:  # noqa: N802 - vendor's name
        self.buffer_base = base
        self.buffer_size = size
        self.arms += 1

    def TPxEnableFreeRun(self) -> None:  # noqa: N802 - vendor's name
        self.freerun = True

    def TPxDisableFreeRun(self) -> None:  # noqa: N802 - vendor's name
        self.freerun = False

    def TPxIsFreeRun(self) -> int:  # noqa: N802 - vendor's name
        return 1048576 if self.freerun else 0

    def TPxGetBuffBaseAddr(self) -> int:  # noqa: N802 - vendor's name
        return self.buffer_base

    # -----------------------------------------------------------------------
    # The schedule recording (devices/eyetracker/trackpixx_recording.py),
    # modelled from pypixxlib's source: a ring of ``buffer_size`` bytes at
    # ``buffer_base`` that the device fills with frames while free-run is on,
    # one frame per ``frame_period`` of device time, each 22 numbers led by
    # its timestamp. The device's clock here moves 1 ms per answered register
    # refresh (DPxGetTime), so each refresh brings two frames at 2 kHz.
    # -----------------------------------------------------------------------

    frame_bytes = 64
    frame_period = 0.0005

    def _init_schedule(self) -> None:
        # Every frame written since the ring was last set up, oldest first;
        # frame k sits in ring slot k % capacity.
        self.frames: list[list[float]] = []
        self.next_frame_t: float | None = None
        self.ram_reads: list[tuple[int, int]] = []
        self.device_clock: Callable[[], float] | None = None
        self.latched_time = 0.0
        self.before_latch: Callable[[], None] | None = None
        self.after_latch: Callable[[], None] | None = None
        self.sample_lag: float | None = None

    def skip_frames(self, count: int) -> None:
        """The device fails to record ``count`` samples: time passes, no
        frame is written."""
        if self.next_frame_t is None:
            self.next_frame_t = self.DPxGetTime()
        self.next_frame_t += count * self.frame_period

    def run_for(self, seconds: float) -> None:
        """Let the device's clock run without anyone reading it."""
        self.answered_refreshes = getattr(self, "answered_refreshes", 0) + int(
            round(seconds / 0.001)
        )
        if self.device_clock is not None:
            self.latched_time = self.device_clock()
        self._sample_frames()

    def _sample_frames(self) -> None:
        if not self.freerun:
            self.next_frame_t = None
            return
        now = self.DPxGetTime()
        if self.next_frame_t is None:
            self.next_frame_t = now
        while self.next_frame_t <= now + 1e-9:
            xr, yr, xl, yl = self.positions
            rxr, ryr, rxl, ryl = self.raw_positions
            self.frames.append(
                [self.next_frame_t, xl, yl, 3.0, xr, yr, 4.0, 16777215.0]
                + [0.0] * 8
                + [rxl, ryl, rxr, ryr, 0.0, 0.0]
            )
            self.next_frame_t += self.frame_period

    def TPxSetupSchedule(self, base: int, frames: int) -> dict[str, int]:  # noqa: N802 - vendor's
        self._call("TPxSetupSchedule")
        self.TPxSetBuff(base, frames * self.frame_bytes)
        self.frames = []
        self.next_frame_t = None
        return {"currentReadAddr": base}

    def TPxStartSchedule(self) -> None:  # noqa: N802 - vendor's name
        self.TPxEnableFreeRun()

    def TPxStopSchedule(self) -> None:  # noqa: N802 - vendor's name
        self.TPxDisableFreeRun()

    def TPxGetTrackerScheduleFrameLength(self, firmware: int) -> int:  # noqa: N802 - vendor's
        return self.frame_bytes

    def TPxGetBuffWriteAddr(self) -> int:  # noqa: N802 - vendor's name
        capacity = max(self.buffer_size // self.frame_bytes, 1)
        return self.buffer_base + (len(self.frames) % capacity) * self.frame_bytes

    def TPxReadTPxData(self, addr: int, read_frames: int = -1) -> list[Any]:  # noqa: N802
        """As pypixxlib: [numbers, next address, underflow, overflow, frames].
        Its "overflow" is set whenever the read address is past the write
        address, which a ring that merely wrapped also is."""
        self._call("TPxReadTPxData")
        self.ram_reads.append((addr, read_frames))
        if self._transfer_failed():
            return [[0.0] * (max(read_frames, 0) * 22), addr, 0, 0, max(read_frames, 0)]
        capacity = max(self.buffer_size // self.frame_bytes, 1)
        write = self.TPxGetBuffWriteAddr()
        wrapped = addr > write
        available = ((write - addr) % (capacity * self.frame_bytes)) // self.frame_bytes
        underflow = 0
        if read_frames == -1:
            read_frames = available
        elif available < read_frames:
            underflow, read_frames = 1, available
        slot = (addr - self.buffer_base) // self.frame_bytes
        written = len(self.frames)
        numbers: list[float] = []
        for offset in range(read_frames):
            s = (slot + offset) % capacity
            # The newest frame written into this slot.
            k = written - 1 - ((written - 1 - s) % capacity)
            numbers.extend(self.frames[k] if 0 <= k < written else [0.0] * 22)
        return [
            numbers,
            addr + read_frames * self.frame_bytes,
            underflow,
            int(wrapped),
            read_frames,
        ]

    def TPxClearDeviceCalibration(self) -> None:  # noqa: N802 - vendor's name
        self._call("TPxClearDeviceCalibration")
        self.calibration_clears += 1
        if self.device is not None:
            self.device.holds_calibration = False
            self.device.finished_calibration = False
            self.device.calibration_points_at_clear = len(self.device.calibration_points)

    def DPxWriteRegCache(self) -> None:  # noqa: N802 - vendor's name
        self._call("DPxWriteRegCache")

    def TPxPpSizeCalibrationClear(self) -> None:  # noqa: N802 - vendor's name
        self._call("TPxPpSizeCalibrationClear")
        self.pupil_size_clears += 1
        self.pupil_size_calibrated = False

    def TPxIsPpSizeCalibrated(self) -> bool:  # noqa: N802 - vendor's name
        return self.pupil_size_calibrated

    def TPxSetSearchLimits(  # noqa: N802 - vendor's name
        self, left: list[int], right: list[int]
    ) -> None:
        self._call("TPxSetSearchLimits")
        if self.search_limit_writes_ignored:
            return
        self.search_limits = (list(left), list(right))

    def wrap_mode_registers(self) -> None:
        """Give this library the TPxTrackingMode and TPxSpecies wrappers, as
        pypixxlib has them; left out by default, like the oldest wrappers."""
        self.TPxTrackingMode = self._tracking_mode
        self.TPxSpecies = self._species

    def _tracking_mode(self, setter: int, mode: int) -> int | None:
        self._call(f"TPxTrackingMode({setter}, {mode})")
        if setter:
            self.tracking_mode = mode
        return self.tracking_mode if self.mode_reads_return else None

    def _species(self, setter: int, mode: int) -> int | None:
        self._call(f"TPxSpecies({setter}, {mode})")
        if setter:
            self.species_mode = mode
        return self.species_mode if self.mode_reads_return else None

    def TPxClearSearchLimits(self) -> int:  # noqa: N802 - vendor's name
        self._call("TPxClearSearchLimits")
        self.search_limit_clears += 1
        self.search_limits = ([0, 0, 0, 0], [0, 0, 0, 0])
        return 0

    def TPxGetCRCoordinatesInPixels(self) -> list[float]:  # noqa: N802 - vendor's name
        # pypixxlib documents it like the pupil centres: [leftX, leftY,
        # rightX, rightY].
        return [*self.reflections[2:4], *self.reflections[0:2]]

    def TPxGetPixelDensity(self) -> float:  # noqa: N802 - vendor's name
        return self.pixel_density

    def TPxGetPupilSize(self) -> list[float]:  # noqa: N802 - vendor's name
        # pypixxlib documents this call, and the pupil centres below, LEFT eye
        # first: (leftMajor, leftMinor, rightMajor, rightMinor). ``pupils`` and
        # ``pupil_centres`` are kept right first like every other array here
        # (per_eye), so the answer is turned round on the way out.
        return [*self.pupils[2:4], *self.pupils[0:2]]

    def TPxGetPupilCoordinatesInPixels(self) -> list[float]:  # noqa: N802 - vendor's name
        return [*self.pupil_centres[2:4], *self.pupil_centres[0:2]]

    def TPxBestPolyGetEyePosition(self, packed, raw) -> float:  # noqa: N802 - vendor's name
        """The gaze report, both forms, written into the caller's buffers
        the way the C call does: the calibrated positions the test queued in
        ``positions``, the raw eye vectors in ``raw_positions``. On a device
        that went away, nothing is written and nothing raised."""
        self.reads += 1
        if self._transfer_failed():
            return 0.0
        for index, value in enumerate(self.positions):
            packed[index] = value
        for index, value in enumerate(self.raw_positions):
            raw[index] = value
        # The timestamp the call returns with the position: the device's
        # clock less ``sample_lag`` when a test sets that (a sample that old
        # at the refresh), else ``sample_time`` when a test gives one; 0.0,
        # no timestamp, otherwise.
        if self.sample_lag is not None:
            return self.DPxGetTime() - self.sample_lag
        return getattr(self, "sample_time", 0.0)

    def DPxSelectDevice(self, name: str) -> int:  # noqa: N802 - vendor's name
        # As pypixxlib's _libdpx.DPxSelectDevice: it calls DPxClearError()
        # first ("work around where a selectdevice breaks the table"), so a
        # sticky error nobody read is gone after it; then libdpx answers
        # non-zero when the device exists.
        self.DPxClearError()
        self.selected = name
        return 1 if name in self.present else 0

    def TPxHideOverlay(self) -> None:  # noqa: N802 - vendor's name
        self.overlay_hidden = True

    def DPxSetTPxAwake(self) -> None:  # noqa: N802 - vendor's name
        self.awake = True

    def DPxGetTime(self) -> float:  # noqa: N802 - vendor's name
        """The device time in the register cache: that of the last refresh
        the device answered. A refresh that failed leaves it where it was.
        One millisecond per answered refresh, unless a test gives the device
        a clock of its own (``device_clock``), latched at each refresh."""
        if self.device_clock is not None:
            return self.latched_time
        return 100.0 + 0.001 * getattr(self, "answered_refreshes", 0)

    def DPxUpdateRegCache(self) -> None:  # noqa: N802 - vendor's name
        self.cache_updates += 1
        if self._transfer_failed():
            return
        self.answered_refreshes = getattr(self, "answered_refreshes", 0) + 1
        # The USB round trip, for a test that wants one: time passes on the
        # way to the device, the device latches its clock, time passes on
        # the way back.
        if self.before_latch is not None:
            self.before_latch()
        if self.device_clock is not None:
            self.latched_time = self.device_clock()
        if self.after_latch is not None:
            self.after_latch()
        self._sample_frames()
        if "DPxUpdateRegCache" in self.fault_on or "DPxUpdateRegCache" in self.raise_on:
            self._call("DPxUpdateRegCache")
        self._advance_dout()
        self._advance_dac()
        if not self.dout_running:
            last = self.port_history[-1] if self.port_history else None
            if last != ("register", self.dout_register):
                self.port_history.append(("register", self.dout_register))

    def DPxWriteRegCacheAfterVideoSync(self) -> None:  # noqa: N802 - vendor's name
        """The register cache goes to the device, to be applied on the next
        vertical sync. Recorded with the DOUT register it carried; the fake
        has no video signal, so nothing here says when that sync fell."""
        self._call("DPxWriteRegCacheAfterVideoSync")
        if not hasattr(self, "video_sync_writes"):
            self.video_sync_writes = []
        self.video_sync_writes.append(self.dout_register)

    def DPxGetError(self) -> str:  # noqa: N802 - vendor's name
        return self.error

    def DPxGetErrorString(self) -> str:  # noqa: N802 - vendor's name
        return self.error_string

    def DPxClearError(self) -> None:  # noqa: N802 - vendor's name
        self.error = "DPX_SUCCESS"

    # -----------------------------------------------------------------------
    # The DATAPixx3's digital outputs (reward gate, sync lines) and the rest
    # of libdpx's open/close. A model of what alhazen's DOUT code assumes,
    # written from VPixx's documentation (devices/reward.py cites it), not a
    # recording: a schedule plays 16-bit words onto DOUT 0-15 and the port
    # returns to the register value when it ends; DPxGetDoutValue reads the
    # register; a started schedule begins at the next register write.
    # -----------------------------------------------------------------------

    def _init_dout(self) -> None:
        self.present = {"DATAPIXX3", "TRACKPIXX"}
        self.opens = 0
        self.closes = 0
        self.buffer_size = 0
        self.ram_size = 1 << 31
        # What DPxSetDoutValue latched (24 bits), every write as (value, mask),
        # and the port's story in order: ("register", value) whenever the
        # register is written or a schedule ends, ("train", words) when one
        # starts playing.
        self.dout_register = 0
        self.dout_writes: list[tuple[int, int]] = []
        self.port_history: list[tuple[str, Any]] = []
        # DATAPixx3 RAM, one 16-bit word per even byte address; what was never
        # written reads back as 0 (a real device's RAM holds whatever was
        # there before, which is no better).
        self.ram: dict[int, int] = {}
        self.ram_write_calls: list[int] = []  # words handed to each DPxWriteRam
        self.firmware_rev = 27
        self.dout_buff: tuple[int, int] = (0, 0)
        self.dout_sched: tuple[int, int, str, int] | None = None
        self.dout_running = False
        self.dout_start_pending = False
        self.dout_stops = 0
        self.trains: list[list[int]] = []
        # How many register round trips a started schedule reports running
        # for before it ends; None: it never ends by itself (a stuck one).
        self.polls_until_done: int | None = 1
        # None until a schedule is started here: a schedule some other program
        # left running (dout_running set by a test) never ends by itself.
        self._polls_left: int | None = None
        self.pixel_mode = False
        self.pixel_mode_gb = False
        self.pixel_mode_b = False
        self.button_schedules = False
        self.backlight_pulse = False
        # function name -> sticky error code that call leaves (fault injection)
        self.fault_on: dict[str, str] = {}
        # function name -> exception that call raises (a wrapper that throws)
        self.raise_on: dict[str, BaseException] = {}
        self.tracker_close_steps: list[str] = []

    def _call(self, name: str) -> None:
        self.call_log.append(name)
        if name in self.raise_on:
            raise self.raise_on[name]
        if name in self.fault_on:
            self.error = self.fault_on[name]
            self.error_string = f"{name} failed"
        self._transfer_failed()

    def port(self) -> int:
        """What DOUT 0-23 show now: the register, unless a schedule is
        playing (then its last-loaded train's words own DOUT 0-15)."""
        return self.dout_register

    def gate_trains(self, bit: int) -> list[list[int]]:
        """Each played train as the levels of one bit, sample by sample."""
        return [[(word >> bit) & 1 for word in train] for train in self.trains]

    def DPxOpen(self) -> None:  # noqa: N802 - vendor's name
        self.opens += 1
        self._call("DPxOpen")

    def DPxClose(self) -> None:  # noqa: N802 - vendor's name
        self.closes += 1
        self._call("DPxClose")

    def DPxIsDoutPixelMode(self) -> int:  # noqa: N802 - vendor's name
        self._call("DPxIsDoutPixelMode")
        return int(self.pixel_mode)

    def DPxIsDoutPixelModeGB(self) -> int:  # noqa: N802 - vendor's name
        return int(self.pixel_mode_gb)

    def DPxIsDoutPixelModeB(self) -> int:  # noqa: N802 - vendor's name
        return int(self.pixel_mode_b)

    def DPxIsDoutButtonSchedules(self) -> int:  # noqa: N802 - vendor's name
        return int(self.button_schedules)

    def DPxDetectDevice(self, name: str, offset: int = 0) -> int:  # noqa: N802 - vendor's name
        self._call("DPxDetectDevice")
        return 1 if name.upper().replace(" ", "") in self.present else 0

    def DPxIsDoutBacklightPulse(self) -> int:  # noqa: N802 - vendor's name
        """The backlight is a VIEWPixx's. With none in the system libdpx
        answers 0 and leaves DPX_ERR_USB_SYSDEVSEL_INDEX, whatever device is
        selected: read on a rig with a DATAPixx3 (firmware 27, pypixxlib
        1.9.2), a TRACKPixx3 and no VIEWPixx."""
        self._call("DPxIsDoutBacklightPulse")
        if "VIEWPIXX" not in self.present:
            self.error = "DPX_ERR_USB_SYSDEVSEL_INDEX"
            self.error_string = "Illegal system device index"
            return 0
        return int(self.backlight_pulse)

    def DPxIsDoutSchedRunning(self) -> int:  # noqa: N802 - vendor's name
        self._call("DPxIsDoutSchedRunning")
        return int(self.dout_running)

    def DPxGetDoutValue(self) -> int:  # noqa: N802 - vendor's name
        self._call("DPxGetDoutValue")
        return self.dout_register

    def DPxSetDoutValue(self, value: int, mask: int) -> None:  # noqa: N802 - vendor's name
        self._call("DPxSetDoutValue")
        self.dout_writes.append((value, mask))
        self.dout_register = (self.dout_register & ~mask) | (value & mask)

    def DPxGetRamSize(self) -> int:  # noqa: N802 - vendor's name
        return self.ram_size

    def TPxGetBuffSize(self) -> int:  # noqa: N802 - vendor's name
        return self.buffer_size

    def DPxWriteRam(self, address: int, words: Any) -> None:  # noqa: N802 - vendor's name
        """As pypixxlib's _libdpx.DPxWriteRam: the byte count goes to the C
        call as ``ctypes.c_ushort(2 * len(words))``, so only that many bytes
        reach the device — 32,768 words become 0 bytes, 40,002 become 7,234
        words — with no error. VPixx's own DPxWriteDoutBuffer never hands it
        more than 0xFFF0 // 4 = 16,380 words at a time."""
        self._call("DPxWriteRam")
        words = [int(word) for word in words]
        self.ram_write_calls.append(len(words))
        assert address % 2 == 0, "VPixx RAM addresses are even"
        assert all(0 <= word <= 0xFFFF for word in words), "DOUT words are 16-bit"
        transferred = ctypes.c_ushort(2 * len(words)).value // 2
        for index, word in enumerate(words[:transferred]):
            self.ram[address + 2 * index] = word

    def DPxReadRam(self, address: int, length: int) -> np.ndarray:  # noqa: N802 - vendor's name
        """As pypixxlib's _libdpx.DPxReadRam: ``length`` is in WORDS (its
        byte count is a c_uint, so no 16-bit wrap), and it returns a numpy
        array of unsigned 16-bit words."""
        self._call("DPxReadRam")
        assert address % 2 == 0, "VPixx RAM addresses are even"
        return np.array(
            [self.ram.get(address + 2 * index, 0) for index in range(int(length))],
            dtype=np.uint16,
        )

    def DPxGetFirmwareRev(self) -> int:  # noqa: N802 - vendor's name
        return self.firmware_rev

    def DPxSetDoutBuff(self, address: int, size: int) -> None:  # noqa: N802 - vendor's name
        self._call("DPxSetDoutBuff")
        self.dout_buff = (address, size)

    def DPxSetDoutSched(self, onset: int, rate: int, units: str, count: int) -> None:  # noqa: N802
        self._call("DPxSetDoutSched")
        self.dout_sched = (onset, rate, units, count)

    def DPxStartDoutSched(self) -> None:  # noqa: N802 - vendor's name
        self._call("DPxStartDoutSched")
        self.dout_start_pending = True

    def DPxStopDoutSched(self) -> None:  # noqa: N802 - vendor's name
        self._call("DPxStopDoutSched")
        self.dout_stops += 1
        self.dout_start_pending = False
        if self.dout_running:
            self.dout_running = False
            self.port_history.append(("register", self.dout_register))

    def _advance_dout(self) -> None:
        """One register round trip: a pending start begins playing, a
        playing schedule counts down towards its end."""
        if self.dout_start_pending:
            self.dout_start_pending = False
            address, size = self.dout_buff
            count = self.dout_sched[3] if self.dout_sched is not None else 0
            length = min(size // 2, count)
            words = [self.ram.get(address + 2 * index, 0) for index in range(length)]
            self.trains.append(words)
            self.port_history.append(("train", words))
            self.dout_running = True
            self._polls_left = self.polls_until_done
            return
        if self.dout_running and self._polls_left is not None:
            self._polls_left -= 1
            if self._polls_left <= 0:
                self.dout_running = False
                self.port_history.append(("register", self.dout_register))

    # -----------------------------------------------------------------------
    # The DATAPixx3's analog outputs (DAC0-3 on the Analog I/O port), as
    # pypixxlib's _libdpx publishes them:
    # - DPxSetDacValue(value, channel) / DPxGetDacValue(channel): the static
    #   16-bit two's-complement code (c_int, c_int; returns a signed int);
    # - DPxSetDacVoltage(voltage, channel) converts with the channel's range;
    # - DPxGetDacRange(channel) -> (min, max) volts (DATAPixx docs: ±10 V on
    #   ch0/1, ±5 V on ch2/3; the DATAPixx3 page: ±10 V on all four);
    # - DPxSetDacSched(onset, rate, units, count): argtypes c_uint, c_uint,
    #   c_int, c_uint, so a float onset raises ctypes.ArgumentError (what
    #   DPxSetDacSchedule does with its seconds onset); count > 0 counts down;
    # - DPxSetDacBuff(address, bytes); one frame = one word per buffered
    #   channel, interleaved;
    # - TPxGetAllDACOutput(): the TRACKPixx3 analog-output mode word (0 = no
    #   DAC driven by the tracker; per-channel layout undocumented, so the
    #   gate refuses any non-zero word). As VPixx publishes it, the wrapper
    #   declares an argument the C call does not take and raises TypeError
    #   (dac_tpx_getter_broken models that).
    # Not documented, modelled conservatively: a schedule that ends or is
    # stopped leaves the pin at the sample it was on (no return to the
    # static value); a start begins at the next register write.
    # -----------------------------------------------------------------------

    def _init_dac(self) -> None:
        self.dac_range: dict[int, tuple[float, float]] = dict.fromkeys(range(4), (-10.0, 10.0))
        self.dac_static = [0, 0, 0, 0]  # unsigned 16-bit codes
        self.dac_pin = [0, 0, 0, 0]  # what each pin is driven to, as a code
        self.dac_static_writes: list[tuple[int, int]] = []  # (code, channel)
        self.dac_buffered: set[int] = set()
        self.dac_buff: tuple[int, int] = (0, 0)
        self.dac_sched: tuple[int, int, str, int] | None = None
        self.dac_running = False
        self.dac_start_pending = False
        self.dac_stops = 0
        self.dac_trains: list[tuple[tuple[int, ...], list[int]]] = []
        self.dac_loopback = False
        self.dac_calib_raw = False
        self.tpx_dac_mode = 0
        self.dac_tpx_getter_broken = False
        self._dac_train: list[int] = []
        self._dac_polls_left: int | None = None

    def DPxGetDacNumChans(self) -> int:  # noqa: N802 - vendor's name
        return 4

    def DPxGetDacRange(self, channel: int) -> tuple[float, float]:  # noqa: N802
        return self.dac_range[int(channel)]

    def DPxSetDacValue(self, value: int, channel: int) -> None:  # noqa: N802 - vendor's name
        self._call("DPxSetDacValue")
        assert isinstance(value, int) and isinstance(channel, int), "(value, channel) ints"
        assert -32768 <= value <= 65535, "a 16-bit DAC value"
        assert 0 <= channel < 4, f"no DAC channel {channel}"
        code = value & 0xFFFF
        self.dac_static[channel] = code
        self.dac_pin[channel] = code
        self.dac_static_writes.append((code, channel))

    def DPxGetDacValue(self, channel: int) -> int:  # noqa: N802 - vendor's name
        code = self.dac_static[int(channel)]
        return code - 0x10000 if code >= 0x8000 else code  # c_int: signed

    def DPxSetDacVoltage(self, voltage: float, channel: int) -> None:  # noqa: N802
        low, high = self.dac_range[int(channel)]
        code = math.floor((voltage - low) / (high - low) * 65536 - 32768 + 0.5)
        self.DPxSetDacValue(max(-32768, min(32767, code)), int(channel))

    def DPxGetDacVoltage(self, channel: int) -> float:  # noqa: N802 - vendor's name
        low, high = self.dac_range[int(channel)]
        signed = self.DPxGetDacValue(channel)
        return (signed + 32768) / 65536 * (high - low) + low

    def DPxIsDacBuffChan(self, channel: int) -> int:  # noqa: N802 - vendor's name
        return int(int(channel) in self.dac_buffered)

    def DPxEnableDacBuffChan(self, channel: int) -> None:  # noqa: N802 - vendor's name
        self._call("DPxEnableDacBuffChan")
        self.dac_buffered.add(int(channel))

    def DPxDisableDacBuffChan(self, channel: int) -> None:  # noqa: N802 - vendor's name
        self.dac_buffered.discard(int(channel))

    def DPxDisableDacBuffAllChans(self) -> None:  # noqa: N802 - vendor's name
        self.dac_buffered.clear()

    def DPxSetDacBuff(self, address: int, size: int) -> None:  # noqa: N802 - vendor's name
        self._call("DPxSetDacBuff")
        self.dac_buff = (int(address), size)

    def DPxSetDacSched(self, onset: int, rate: int, units: str, count: int) -> None:  # noqa: N802
        self._call("DPxSetDacSched")
        for name, value in (("onset", onset), ("rate", rate), ("count", count)):
            if not isinstance(value, int):
                # argtypes c_uint: a float (DPxSetDacSchedule's seconds onset)
                raise ctypes.ArgumentError(f"argument {name}: wrong type")
        self.dac_sched = (onset, rate, units, count)

    def DPxStartDacSched(self) -> None:  # noqa: N802 - vendor's name
        self._call("DPxStartDacSched")
        self.dac_start_pending = True

    def DPxStopDacSched(self) -> None:  # noqa: N802 - vendor's name
        self._call("DPxStopDacSched")
        self.dac_stops += 1
        self.dac_start_pending = False
        if self.dac_running:
            # Stopped mid-train: the pin stays where the train was (here,
            # half way through it).
            self.dac_running = False
            channel = next(iter(sorted(self.dac_buffered)), 0)
            if self._dac_train:
                self.dac_pin[channel] = self._dac_train[len(self._dac_train) // 2]

    def DPxIsDacSchedRunning(self) -> int:  # noqa: N802 - vendor's name
        return int(self.dac_running)

    def DPxIsDacAdcLoopback(self) -> int:  # noqa: N802 - vendor's name
        return int(self.dac_loopback)

    def DPxIsDacCalibRaw(self) -> int:  # noqa: N802 - vendor's name
        return int(self.dac_calib_raw)

    def TPxGetAllDACOutput(self) -> int:  # noqa: N802 - vendor's name
        if self.dac_tpx_getter_broken:
            raise TypeError("this function takes at least 1 argument (0 given)")
        return self.tpx_dac_mode

    def _advance_dac(self) -> None:
        if self.dac_start_pending:
            self.dac_start_pending = False
            address, size = self.dac_buff
            count = self.dac_sched[3] if self.dac_sched is not None else 0
            channels = tuple(sorted(self.dac_buffered))
            frames = min(size // (2 * max(len(channels), 1)), count)
            words = [
                self.ram.get(address + 2 * index, 0)
                for index in range(frames * max(len(channels), 1))
            ]
            self.dac_trains.append((channels, words))
            self._dac_train = words
            self.dac_running = True
            self._dac_polls_left = self.polls_until_done
            return
        if self.dac_running and self._dac_polls_left is not None:
            self._dac_polls_left -= 1
            if self._dac_polls_left <= 0:
                self.dac_running = False
                # Finished: the pin holds the last sample played.
                channels = sorted(self.dac_buffered)
                if channels and self._dac_train:
                    self.dac_pin[channels[0]] = self._dac_train[-1]

    def TPxUninitialize(self) -> None:  # noqa: N802 - vendor's name
        self.tracker_close_steps.append("TPxUninitialize")

    def TPxSetSleepPictureRequest(self) -> None:  # noqa: N802 - vendor's name
        self.tracker_close_steps.append("TPxSetSleepPictureRequest")


class FakeTrackPixx:
    """Stand-in for pypixxlib's TRACKPixx3, recording what it was asked to do.

    The gaze report lives on the fake libdpx (the backend reads it through
    ``TPxBestPolyGetEyePosition``, not through this class, to get the raw
    vectors pypixxlib's wrapper discards); ``positions`` and ``reads`` here
    forward to it so a test reaches everything through the one fixture.
    """

    def __init__(self) -> None:
        # The free functions the backend calls around this object. Owned by
        # the device so a test reaches both through the one fixture value.
        self.libdpx = FakeLibdpx()
        self.opened = False
        self.closed = False
        self.led_intensity: int | None = None
        self.eye_to_verify = 3  # pypixxlib's own default
        self.recording_folder: str | None = None
        self.samples_file: Path | None = None
        self.device_time = 100.0
        self.drains = 0
        self.calibration_points: list[tuple[float, float, int]] = []
        # How many points the device had been handed when its calibration was
        # last cleared: the fit is over the points after that.
        self.calibration_points_at_clear = 0
        self.libdpx.device = self
        self.finished_calibration = False
        # What the device answers after finishCalibration(); False is the
        # calibration-with-no-eye case seen on the rig.
        self.calibrated_after_finish = True
        # What it answers BEFORE any calibration this session: the device
        # keeps one across runs, and the rig had one. False is a fresh
        # device, which is what the failed pilot ran on.
        self.holds_calibration = True
        # Printed by the real setUpDataRecording() and saveBufferedData().
        self.chatter = (
            "Recording data is not yet directly implemented in the TRACKPixx3 -- "
            "Please use the schedule method"
        )
        # pypixxlib's own ring layout, which the backend reads back.
        self.buffer_base_addr = 0x12000000
        self.buffer_size = 0x18000000
        self.last_read_addr = 0x12000000

    @property
    def positions(self) -> list[float]:
        return self.libdpx.positions

    @positions.setter
    def positions(self, value: list[float]) -> None:
        self.libdpx.positions = list(value)

    @property
    def reads(self) -> int:
        return self.libdpx.reads

    def _answer(self) -> None:
        """pypixxlib's device-class methods raise on a failed transfer (their
        DpxException, which only exists on the rig: an OSError stands in)."""
        if self.libdpx.unplugged:
            raise OSError(f"{USB_GONE}: the DATAPixx3 did not answer")

    def open(self) -> None:
        self.opened = True

    def close(self) -> None:
        # As pypixxlib's TRACKPixx3.close(): TPxUninitialize,
        # TPxSetSleepPictureRequest, DPxUpdateRegCache, then DpxDevice.close
        # -> DPxClose for the whole process, then DPxClearError.
        try:
            self.libdpx.TPxUninitialize()
            self.libdpx.TPxSetSleepPictureRequest()
            self.libdpx.DPxUpdateRegCache()
            self.libdpx.DPxClose()
            self.closed = True
        finally:
            self.libdpx.DPxClearError()

    def setLEDintensity(self, value: int) -> None:  # noqa: N802 - vendor's name
        self.libdpx.__dict__.setdefault("led_calls", []).append(int(value))
        self.led_intensity = value

    def setUpDataRecording(self, folder: str) -> str:  # noqa: N802 - vendor's name
        # Mirrors pypixxlib: it prints its note, then picks the name itself,
        # inside a data/ subdirectory of the folder it was given.
        print(self.chatter)
        self.recording_folder = folder
        data_dir = Path(folder) / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        self.samples_file = data_dir / "TPx_2026-08-27_09-00-00.csv"
        # Mirrors the real one's TPxSetBuff + TPxEnableFreeRun.
        self.libdpx.buffer_base = self.buffer_base_addr
        self.libdpx.buffer_size = self.buffer_size
        self.libdpx.freerun = True
        self.last_read_addr = self.buffer_base_addr
        return str(self.samples_file)

    def saveBufferedData(self) -> None:  # noqa: N802 - vendor's name
        # The real one prints its note and appends the device's newly-
        # buffered samples; this one appends a line per drain so a test can
        # count them in the file.
        self._answer()
        print(self.chatter)
        self.drains += 1
        assert self.samples_file is not None
        with self.samples_file.open("a") as f:
            f.write(f"drain {self.drains}\n")

    def isDeviceCalibrated(self) -> bool:  # noqa: N802 - vendor's name
        if self.finished_calibration:
            return self.calibrated_after_finish
        return self.holds_calibration

    def getTime(self) -> float:  # noqa: N802 - vendor's name
        self._answer()
        return self.device_time

    def getEyePositionDuringCalib(self, x, y, eye):  # noqa: N802 - vendor's name
        self.calibration_points.append((x, y, eye))

    def finishCalibration(self) -> None:  # noqa: N802 - vendor's name
        self.finished_calibration = True


def install_fake_pypixxlib(monkeypatch: Any) -> FakeTrackPixx:
    """Put a pypixxlib whose TRACKPixx3 is one FakeTrackPixx into
    ``sys.modules`` for one test, and return that device.

    The backend imports it inside connect(), so patching sys.modules is
    enough — and monkeypatch removes the entries again, so no other test
    inherits a fake SDK.
    """
    device = FakeTrackPixx()
    tracker_module = types.ModuleType("pypixxlib.tracker")

    def construct() -> FakeTrackPixx:
        # As pypixxlib: TRACKPixx3() runs DpxDevice.__init__, which calls
        # DPxOpen and then DPxSelectDevice('TRACKPixx').
        device.libdpx.DPxOpen()
        device.libdpx.DPxSelectDevice("TRACKPIXX")
        return device

    tracker_module.TRACKPixx3 = construct  # type: ignore[attr-defined]
    package = types.ModuleType("pypixxlib")
    package.tracker = tracker_module  # type: ignore[attr-defined]
    package._libdpx = device.libdpx  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pypixxlib", package)
    monkeypatch.setitem(sys.modules, "pypixxlib.tracker", tracker_module)
    return device


def install_fake_libdpx(monkeypatch: Any) -> FakeLibdpx:
    """A pypixxlib with only its libdpx wrapper, for a DATAPixx3 reward gate
    or sync line with no tracker; returns that libdpx. With a tracker too,
    use install_fake_pypixxlib and its ``device.libdpx``: one library, one
    link (devices/vpixx.py)."""
    libdpx = FakeLibdpx()
    package = types.ModuleType("pypixxlib")
    package._libdpx = libdpx  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pypixxlib", package)
    return libdpx
