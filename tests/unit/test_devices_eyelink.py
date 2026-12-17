"""The EyeLink backend's calibration, with pylink and psychopy stood in for.

The device-touching methods are documented as rig-only, but what alhazen
adds around ``doTrackerSetup()`` — the guide, the advance-mode command, the
result read back from the Host PC — is alhazen's own logic and is tested
here the same way the viewpixx walk is: the SDK modules are replaced in
``sys.modules`` before ``connect()`` imports them.
"""

from __future__ import annotations

import logging
import sys
import types
from collections.abc import Callable
from typing import Any

import pytest

from alhazen.config.models import EYELINK_CALIBRATION_TYPES, EyeTrackerConfig
from alhazen.devices.eyetracker import eyelink
from alhazen.devices.eyetracker.camera_setup import CameraRequest
from alhazen.devices.eyetracker.eyelink import EyeLinkTracker, _eye_code
from alhazen.devices.eyetracker.eyelink_result import ABORT_RESULT, NO_REPLY, OK_RESULT
from alhazen.devices.eyetracker.guide import TARGET_COUNTS, target_count
from alhazen.errors import TrackerError
from alhazen.testing import FakeClock
from fake_sdk import (
    ABORT_EXPT,
    BINOCULAR,
    LEFT_EYE,
    MISSING_DATA,
    RIGHT_EYE,
    FakeEyeLinkHost,
    install_fake_pylink,
)
from support import SCREEN

# The tracker's modes (eyelink.h): its setup menu and its calibration.
MENU, CALIBRATE = 3, 11
ENTER, ESC, SPACE, BACKSPACE = 0x0D, 27, 32, 8


class FakeEyeLink:
    """The pylink.EyeLink connection object, with a tracker behind it that
    does what an EyeLink does with the keys ``doTrackerSetup()`` passes it:
    C starts its calibration, SPACE takes a target, BACKSPACE goes back one,
    ENTER accepts the fit once every target is taken, ESC leaves the
    calibration and then the setup. What a real one does with them is for
    the rig; what alhazen sends, when, and what it makes of the answers is
    tested against this one."""

    def __init__(self, host_ip: str) -> None:
        self.host_ip = host_ip
        self.commands: list[str] = []
        self.messages: list[str] = []
        self.setups = 0
        self.exits = 0
        self.offline = 0
        # The tracker's result for a finished calibration, and what it holds
        # before one: ``text_only`` is the tracker that never gives a code.
        self.result_code = OK_RESULT
        self.result_message = "calibration_result: 0"
        self.text_only = False
        self.held: tuple[int, str] = (NO_REPLY, "")
        self.result_error: Exception | None = None
        self.message_error: Exception | None = None
        # Faults, each set by the test that wants it.
        self.refuses_calibration = False
        # No steady eye in front of the camera: SPACE takes no target, and
        # the tracker says nothing of it.
        self.no_eye = False
        self.leaves_after: int | None = None  # targets taken, then its menu
        self.link_dies_after: int | None = None
        self.ignores_enter = False
        self.setup_error: RuntimeError | None = None
        self.repeats_first_target = False
        self.connected = True
        # What happens at each turn of pylink's loop: ``on_turn(self, turn)``.
        self.on_turn: Callable[[FakeEyeLink, int], None] | None = None
        self.mode = MENU
        self.auto = False
        self.n_targets = 9
        self.taken = 0
        self.up: int | None = None
        self.camera = False
        self.keys_received: list[tuple[str, int]] = []
        self.graphics: Any = None
        self.clock: FakeClock | None = None
        self.eye = -1  # eyeAvailable(): no sample to answer from until recording
        self.newest: FakeSample | None = None  # what getNewestSample() hands back

    # The tracker ------------------------------------------------------

    def _show(self, index: int) -> None:
        self.up = index
        self.graphics.draw_cal_target(100.0 + 50 * (index % self.n_targets), 100.0)

    def _take(self) -> None:
        self.graphics.erase_cal_target()
        self.taken += 1
        self.up = None
        if self.link_dies_after == self.taken:
            self.connected = False
            raise RuntimeError("Link terminated")
        if self.leaves_after == self.taken:
            self.mode = MENU
            self.graphics.exit_cal_display()
        elif self.taken < self.n_targets:
            self._show(self.taken)
        elif self.repeats_first_target and self.taken == self.n_targets:
            self._show(0)
        else:
            self.held = (
                (NO_REPLY, self.result_message)
                if self.text_only
                else (self.result_code, self.result_message)
            )

    def _key(self, key: int) -> bool:
        """One key; True when it closed the setup."""
        where = {MENU: "menu", CALIBRATE: "calibration"}[self.mode]
        self.keys_received.append((where, key))
        if self.mode == MENU:
            if key == ESC:
                return True
            if key == ENTER:
                self.camera = not self.camera
            if key == ord("c") and not self.refuses_calibration:
                self.held = (NO_REPLY, self.held[1] if self.text_only else "")
                self.mode, self.taken = CALIBRATE, 0
                self.graphics.setup_cal_display()
                self._show(0)
            return False
        done = self.up is None
        if key == SPACE and not done:
            if not self.no_eye:
                self._take()
        elif key == BACKSPACE and not done and self.taken:
            self.taken -= 1
            self._show(self.taken)
        elif key == ENTER and done and not self.ignores_enter:
            self.mode = MENU
            self.graphics.exit_cal_display()
        elif key == ESC:
            if not self.text_only:
                self.held = (ABORT_RESULT, "Abort")
            self.mode, self.up = MENU, None
            self.graphics.exit_cal_display()
        return False

    def doTrackerSetup(self) -> None:  # noqa: N802 - pylink's names
        self.setups += 1
        if self.setup_error is not None:
            raise self.setup_error
        self.mode, self.left = MENU, False
        was_up: int | None = None
        for turn in range(4000):
            if self.on_turn is not None:
                self.on_turn(self, turn)
            for key in self.graphics.get_input_key() or ():
                if self._key(key.code):
                    return
            if self.left:
                return
            # Its automatic acceptance: a target is up for a turn, then taken.
            dwelt = self.mode == CALIBRATE and self.up is not None and self.up == was_up
            was_up = self.up if self.mode == CALIBRATE else None
            if self.auto and dwelt:
                self._take()
                was_up = None
            if self.clock is not None:
                self.clock.advance(0.05)
        raise AssertionError(
            f"the tracker's setup was never left: {self.keys_received} "
            f"mode {self.mode} up {self.up} taken {self.taken}"
        )

    def exitCalibration(self) -> None:  # noqa: N802
        self.exits += 1
        self.mode, self.left = MENU, True

    def getTrackerMode(self) -> int:  # noqa: N802
        return self.mode

    def isConnected(self) -> int:  # noqa: N802
        return int(self.connected)

    def openDataFile(self, name: str) -> None:  # noqa: N802
        self.data_file = name

    def sendCommand(self, text: str) -> None:  # noqa: N802
        self.commands.append(text)
        if text.startswith("enable_automatic_calibration"):
            self.auto = text.endswith("YES")
        if text.startswith("calibration_type"):
            self.n_targets = target_count(text.split("=")[1].strip())

    def sendMessage(self, text: str) -> None:  # noqa: N802
        self.messages.append(text)

    def setOfflineMode(self) -> None:  # noqa: N802
        self.offline += 1

    def getTrackerVersionString(self) -> str:  # noqa: N802
        return "EYELINK CL 5.15"

    def getCalibrationResult(self) -> int:  # noqa: N802
        if self.result_error is not None:
            raise self.result_error
        return self.held[0]

    def getCalibrationMessage(self) -> str:  # noqa: N802
        if self.message_error is not None:
            raise self.message_error
        return self.held[1]

    def eyeAvailable(self) -> int:  # noqa: N802
        return self.eye

    def getNewestSample(self) -> FakeSample | None:  # noqa: N802
        return self.newest


class FakeSample:
    """A pylink link sample: the left eye's gaze, and the tracker's own
    timestamp in ms — which, like the real one, repeats for as long as no
    newer sample has arrived."""

    def __init__(self, gx: float, gy: float, tracker_ms: float) -> None:
        self._gaze = (gx, gy)
        self._time = tracker_ms

    def getTime(self) -> float:  # noqa: N802
        return self._time

    def isLeftSample(self) -> bool:  # noqa: N802
        return True

    def isRightSample(self) -> bool:  # noqa: N802
        return False

    def getLeftEye(self) -> types.SimpleNamespace:  # noqa: N802
        return types.SimpleNamespace(getGaze=lambda: self._gaze)


class FakeWindow:
    color = (0.0, 0.0, 0.0)

    def flip(self) -> None:
        pass


class FakeDisplay:
    """A display that records what reaches the subject's screen: any text
    panel (which a calibration must never draw) and every flip."""

    kind = "fake"

    def __init__(self) -> None:
        self.window = FakeWindow()
        self.texts: list[str] = []
        self.flips = 0

    def show_menu(self, title: str, body: str, *, color: tuple[float, float, float]) -> None:
        self.texts.append(f"{title}\n{body}")

    def show_message(self, text: str, *, reflow: bool = True) -> None:
        self.texts.append(text)

    def flip(self, clear: bool = True) -> None:
        self.flips += 1


@pytest.fixture
def fake_pylink(monkeypatch):
    """A pylink whose EyeLink() hands back one recording FakeEyeLink."""
    module = types.ModuleType("pylink")
    connections: list[FakeEyeLink] = []

    def make(host_ip: str) -> FakeEyeLink:
        connection = FakeEyeLink(host_ip)
        connections.append(connection)
        return connection

    module.EyeLink = make  # type: ignore[attr-defined]
    module.EyeLinkCustomDisplay = object  # type: ignore[attr-defined]

    def open_graphics(graphics: Any) -> None:
        connections[-1].graphics = graphics

    module.openGraphicsEx = open_graphics  # type: ignore[attr-defined]
    module.KeyInput = lambda code, modifier=0: types.SimpleNamespace(  # type: ignore[attr-defined]
        code=code, modifier=modifier
    )
    module.OK_RESULT = OK_RESULT  # type: ignore[attr-defined]
    module.ABORT_RESULT = ABORT_RESULT  # type: ignore[attr-defined]
    module.NO_REPLY = NO_REPLY  # type: ignore[attr-defined]
    module.LEFT_EYE = 0  # type: ignore[attr-defined]
    module.RIGHT_EYE = 1  # type: ignore[attr-defined]
    module.BINOCULAR = 2  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pylink", module)
    return types.SimpleNamespace(module=module, connections=connections)


@pytest.fixture
def fake_psychopy(monkeypatch):
    """A psychopy whose waitKeys replays queued experimenter keys, and whose
    visual classes are enough for the calibration graphics to construct."""
    keys: list[str] = []

    def wait_keys(maxWait=None, keyList=None):  # noqa: N803 - psychopy's own parameter names
        assert keys, "calibrate() waited for a key nobody queued"
        return [keys.pop(0)]

    class Stim:
        """Any psychopy visual/event object the calibration graphics build."""

        def __init__(self, *args, **kwargs) -> None:
            self.pos = (0.0, 0.0)

        def draw(self) -> None:
            pass

    event_module = types.ModuleType("psychopy.event")
    event_module.waitKeys = wait_keys  # type: ignore[attr-defined]
    event_module.Mouse = Stim  # type: ignore[attr-defined]
    pressed: list[str] = []

    def get_keys(modifiers=False):
        taken = [(name, {}) for name in pressed]
        pressed.clear()
        return taken

    event_module.getKeys = get_keys  # type: ignore[attr-defined]
    visual_module = types.ModuleType("psychopy.visual")
    visual_module.Circle = Stim  # type: ignore[attr-defined]
    visual_module.TextStim = Stim  # type: ignore[attr-defined]
    package = types.ModuleType("psychopy")
    package.event = event_module  # type: ignore[attr-defined]
    package.visual = visual_module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psychopy", package)
    monkeypatch.setitem(sys.modules, "psychopy.event", event_module)
    monkeypatch.setitem(sys.modules, "psychopy.visual", visual_module)
    return types.SimpleNamespace(keys=keys, pressed=pressed)


def configured(fake_pylink, **cfg_kwargs) -> tuple[EyeLinkTracker, FakeEyeLink, FakeDisplay]:
    """A connected and configured tracker with a display, ready to calibrate;
    the tracker behind it runs on the same clock."""
    cfg = EyeTrackerConfig(
        backend="eyelink",
        **{"calibration_type": "HV9", "calibration_opens_camera": False, **cfg_kwargs},
    )
    display = FakeDisplay()
    clock = FakeClock()
    tracker = EyeLinkTracker(cfg, display, SCREEN, clock)
    tracker.connect()
    tracker.configure(SCREEN, clock)
    (connection,) = fake_pylink.connections
    connection.clock = clock
    return tracker, connection, display


class TestConfigure:
    def test_file_samples_ask_for_pupil_the_documented_token_not_raw(
        self, fake_pylink, fake_psychopy
    ):
        # Review 2.3 (B1-13): "RAW" is not a file_sample_data token.
        _, connection, _ = configured(fake_pylink)
        (file_samples,) = [c for c in connection.commands if c.startswith("file_sample_data")]
        fields = file_samples.split("=")[1].strip().split(",")
        assert "PUPIL" in fields
        assert "RAW" not in fields

    def test_a_setup_command_the_host_refuses_stops_configure_and_is_named(
        self, fake_pylink, fake_psychopy
    ):
        cfg = EyeTrackerConfig(backend="eyelink")
        tracker = EyeLinkTracker(cfg, FakeDisplay(), SCREEN, FakeClock())
        tracker.connect()
        (connection,) = fake_pylink.connections
        connection.commandResult = lambda: 1  # the Host PC's "unknown command"
        with pytest.raises(TrackerError, match="did not take the command 'file_event_filter"):
            tracker.configure(SCREEN, FakeClock())

    def test_manual_advance_turns_automatic_calibration_off(self, fake_pylink, fake_psychopy):
        _, connection, _ = configured(fake_pylink)
        assert "enable_automatic_calibration = NO" in connection.commands

    def test_auto_advance_turns_it_on(self, fake_pylink, fake_psychopy):
        _, connection, _ = configured(fake_pylink, calibration_advance="auto")
        assert "enable_automatic_calibration = YES" in connection.commands

    def test_the_layout_and_area_still_reach_the_host(self, fake_pylink, fake_psychopy):
        _, connection, _ = configured(fake_pylink, calibration_type="HV13", calibration_area=0.5)
        assert "calibration_type = HV13" in connection.commands
        assert "calibration_area_proportion 0.5 0.5" in connection.commands


class TestLayouts:
    def test_the_guide_counts_every_layout_the_config_accepts(self):
        # The config validates the names, the guide knows the counts; the two
        # lists must agree or a valid config would fail at calibrate time.
        assert set(TARGET_COUNTS) == set(EYELINK_CALIBRATION_TYPES)
        assert target_count("H3") == 3
        assert target_count("HV13") == 13

    def test_an_unknown_layout_is_refused_by_name(self):
        with pytest.raises(ValueError, match="unknown calibration layout 'HV7'"):
            target_count("HV7")

    def test_the_config_rejects_a_layout_the_host_would_not(self):
        with pytest.raises(ValueError, match="not one the EyeLink accepts"):
            EyeTrackerConfig(backend="eyelink", calibration_type="HV7")


def take_each_target(press: list[str], key: str = "space") -> Callable[[FakeEyeLink, int], None]:
    """The experimenter at the keyboard: ``key`` once for every target that
    comes up."""
    seen: list[int | None] = [None]

    def on_turn(host: FakeEyeLink, turn: int) -> None:
        if host.mode == CALIBRATE and host.up is not None and host.up != seen[0]:
            press.append(key)
        seen[0] = host.up if host.mode == CALIBRATE else None

    return on_turn


class TestOneCalibration:
    """Calibrate is one call: alhazen puts the tracker into its calibration,
    the targets come up, and when the last is taken alhazen accepts the fit
    and leaves. Nobody presses a key to start it, to accept the result or to
    finish."""

    def test_auto_advance_runs_from_start_to_an_accepted_fit(self, fake_pylink, fake_psychopy):
        tracker, connection, display = configured(fake_pylink, calibration_advance="auto")
        result = tracker.calibrate()
        # What alhazen sent, and nothing else: start, accept the fit, leave.
        assert connection.keys_received == [
            ("menu", ord("c")),
            ("calibration", ENTER),
            ("menu", ESC),
        ]
        assert result.ok is True and not result.aborted
        assert result.verdict == "calibrated"
        assert result.note.startswith("9 of 9 targets taken, fit accepted")
        assert (result.layout, result.n_targets, result.advance) == ("HV9", 9, "auto")
        assert len(result.shown) == 9
        # Nothing was written on the subject's screen, and no key waited for.
        assert display.texts == []
        assert connection.setups == 1 and connection.exits == 0

    def test_manual_advance_takes_each_target_on_space(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_type="HV5")
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        result = tracker.calibrate()
        assert connection.keys_received == [
            ("menu", ord("c")),
            *[("calibration", SPACE)] * 5,
            ("calibration", ENTER),
            ("menu", ESC),
        ]
        assert result.ok is True and result.n_targets == 5

    def test_manual_advance_waits_for_the_experimenter(self, fake_pylink, fake_psychopy):
        # No key: the first target stays up, however long; ESC ends it.
        tracker, connection, _ = configured(fake_pylink)

        def later(host: FakeEyeLink, turn: int) -> None:
            if turn == 600:  # 30 s on the fake clock
                assert host.up == 0 and host.taken == 0
                fake_psychopy.pressed.append("escape")

        connection.on_turn = later
        result = tracker.calibrate()
        assert result.aborted

    def test_back_goes_back_one_target(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_type="HV3")
        script = iter(["space", "backspace", "space", "space", "space"])
        state = {"up": None, "taken": None}

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            now = (host.up, host.taken) if host.mode == CALIBRATE else None
            if now is not None and host.up is not None and now != state["up"]:
                fake_psychopy.pressed.append(next(script))
            state["up"] = now

        connection.on_turn = on_turn
        result = tracker.calibrate()
        assert [key for _, key in connection.keys_received[1:-2]] == [
            SPACE,
            BACKSPACE,
            SPACE,
            SPACE,
            SPACE,
        ]
        assert result.ok is True
        assert result.note.startswith("3 of 3 targets taken")

    def test_a_key_that_is_not_the_walks_never_reaches_the_tracker(
        self, fake_pylink, fake_psychopy
    ):
        # V at the keyboard would start the tracker's own validation, C a
        # second calibration: neither is passed on.
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        fake_psychopy.pressed += ["v", "c", "return", "a"]
        tracker.calibrate()
        assert [key for _, key in connection.keys_received] == [ord("c"), ENTER, ESC]

    def test_a_target_the_tracker_shows_again_is_waited_for(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_type="HV3")
        connection.repeats_first_target = True
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        connection.n_targets = 3
        result = tracker.calibrate()
        assert result.ok is True
        assert [key for _, key in connection.keys_received].count(SPACE) == 4

    def test_the_tracker_is_offline_and_on_the_rigs_eye_first(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(
            fake_pylink, monocular=True, eye="left", calibration_advance="auto"
        )
        tracker.calibrate()
        assert connection.offline >= 1
        assert connection.commands.count("active_eye = LEFT") == 2  # configure, then this

    def test_progress_is_the_walks_own(self, fake_pylink, fake_psychopy):
        tracker, _, _ = configured(fake_pylink, calibration_advance="auto")
        stages: list[tuple[str, str]] = []
        tracker.set_progress_hook(lambda stage, detail: stages.append((stage, detail)))
        tracker.calibrate()
        assert {stage for stage, _ in stages} == {
            "calibrating",
            "accepting the fit",
            "finishing the calibration",
        }
        details = [detail for stage, detail in stages if stage == "calibrating"]
        assert details[0] == "starting"
        for i in range(1, 10):
            assert any(d.startswith(f"target {i} of 9") for d in details)
        # No word of the tracker's own computer, its menu or its keys.
        assert not [d for d in details if "Host" in d or "setup" in d]

    def test_the_targets_shown_are_told_as_they_come(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_type="HV3")
        seen: list[int] = []
        connection.on_turn = lambda host, turn: seen.append(
            len(tracker.calibration_targets_shown())
        )
        connection.auto = True
        tracker.calibrate()
        assert seen[0] == 0 and max(seen) == 3

    def test_without_a_display_there_is_nowhere_to_show_targets(self, fake_pylink):
        tracker = EyeLinkTracker(EyeTrackerConfig(backend="eyelink"), None, SCREEN, FakeClock())
        tracker.connect()
        with pytest.raises(TrackerError, match="needs an open display"):
            tracker.calibrate()

    def test_the_result_is_stamped_from_the_session_clock(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.clock.advance(12.5)
        assert tracker.calibrate().t >= 12.5

    def test_the_eye_is_reported_as_the_tracker_names_it(self, fake_pylink, fake_psychopy):
        module = fake_pylink.module
        for eye, words in [
            (module.LEFT_EYE, "left (reported by the tracker)"),
            (module.BINOCULAR, "both (reported by the tracker; the session reads the left)"),
            (-1, "not known yet (the tracker reports it when recording starts)"),
        ]:
            tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
            fake_pylink.connections.clear()
            connection.eye = eye
            assert tracker.calibrate().eye == words


class TestTheTrackersResult:
    """The fit stands on what alhazen saw: every target taken, the fit
    accepted, the calibration left. The tracker's code decides when it gives
    one; its text is evidence."""

    def test_a_result_code_of_zero_confirms_the_fit(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        result = tracker.calibrate()
        fit = result.host_calibration
        assert result.ok is True
        assert (fit.ok, fit.code, fit.message) == (True, OK_RESULT, "calibration_result: 0")
        assert "the tracker confirms it (result code 0)" in result.note

    def test_no_result_code_and_a_text_is_still_a_fit(self, fake_pylink, fake_psychopy):
        # The rig's tracker: NO_REPLY throughout, 'calibration_result: 0'.
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.text_only = True
        result = tracker.calibrate()
        assert result.ok is True and not result.aborted
        assert result.verdict == "calibrated"
        fit = result.host_calibration
        assert (fit.ok, fit.code, fit.no_reply, fit.text_only) == (None, NO_REPLY, True, True)
        assert fit.message == "calibration_result: 0"
        assert result.note == (
            "9 of 9 targets taken, fit accepted; the tracker gives no result code "
            "(NO_REPLY, 1000), its text is 'calibration_result: 0'"
        )
        # It was not asked again and again: one bounded wait, then ENTER.
        assert connection.keys_received[-2:] == [("calibration", ENTER), ("menu", ESC)]

    def test_no_result_code_and_no_text_is_still_a_fit(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, ""
        result = tracker.calibrate()
        assert result.ok is True
        assert result.host_calibration.message == ""

    @pytest.mark.parametrize("text", ["CAL GOOD", "GOOD", "calibration_result: 0", "POOR"])
    def test_a_text_is_never_read_as_success_or_as_a_code(self, fake_pylink, fake_psychopy, text):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, text
        fit = tracker.calibrate().host_calibration
        assert (fit.ok, fit.code, fit.message) == (None, NO_REPLY, text)

    @pytest.mark.parametrize("text", ["calibration_result: -1", "calibration_result: 1"])
    def test_a_text_that_reports_a_failure_is_a_failure(self, fake_pylink, fake_psychopy, text):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, text
        result = tracker.calibrate()
        assert result.ok is False and not result.aborted
        assert f"the tracker reports the calibration failed (its text is {text!r})" in result.note
        assert result.host_calibration.message == text

    def test_a_text_held_from_before_reports_nothing(self, fake_pylink, fake_psychopy):
        # A failure's text from an earlier calibration, never replaced.
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, "calibration_result: -1"
        connection.held = (NO_REPLY, "calibration_result: -1")
        result = tracker.calibrate()
        assert result.ok is True

    def test_a_failure_code_is_a_failed_calibration(self, fake_pylink, fake_psychopy, caplog):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.result_code, connection.result_message = -1, "calibration_result: -1"
        with caplog.at_level(logging.ERROR):
            result = tracker.calibrate()
        assert result.ok is False and result.verdict == "NOT calibrated"
        assert "the tracker reports the calibration failed (result code -1)" in result.note
        assert result.host_calibration.code == -1
        # The failed fit was discarded, never accepted.
        assert ("calibration", ENTER) not in connection.keys_received
        assert "EyeLink calibration" in caplog.text

    def test_a_code_held_from_before_is_not_this_calibrations(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.held = (-1, "calibration_result: -1")  # yesterday's failure
        connection.text_only, connection.result_message = True, "calibration_result: 0"
        result = tracker.calibrate()
        assert result.ok is True

    def test_a_code_that_cannot_be_read_does_not_lose_the_text(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.result_error = AttributeError("getCalibrationResult")
        result = tracker.calibrate()
        fit = result.host_calibration
        assert result.ok is True
        assert fit.code is None and "AttributeError" in fit.code_error
        assert fit.message == "calibration_result: 0"

    def test_a_text_that_cannot_be_read_does_not_lose_the_code(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.message_error = RuntimeError("no message")
        result = tracker.calibrate()
        fit = result.host_calibration
        assert result.ok is True
        assert fit.code == OK_RESULT and fit.message == ""
        assert fit.as_dict()["message_error"] == "RuntimeError: no message"


class TestWhatIsNotAFit:
    """Each in its own words, none of them calibrated, none validated."""

    def test_abandoned_mid_walk(self, fake_pylink, fake_psychopy, caplog):
        tracker, connection, _ = configured(fake_pylink)
        script = iter(["space", "space", "escape"])
        connection.on_turn = lambda host, turn: (
            fake_psychopy.pressed.append(next(script))
            if host.mode == CALIBRATE and turn % 5 == 4 and host.taken < 3
            else None
        )
        with caplog.at_level(logging.WARNING):
            result = tracker.calibrate()
        assert result.aborted and result.ok is None
        assert result.verdict == "aborted"
        assert result.note.startswith("abandoned at target 3 of 9; no fit was made")
        # Left the calibration, then the setup: never ENTER.
        assert [key for _, key in connection.keys_received[-2:]] == [ESC, ESC]
        assert ("calibration", ENTER) not in connection.keys_received

    def test_abandoned_before_the_fit_is_accepted(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.text_only = True  # so the fit waits a moment for a code
        connection.on_turn = lambda host, turn: (
            fake_psychopy.pressed.append("escape")
            if host.taken == 9 and not fake_psychopy.pressed and host.mode == CALIBRATE
            else None
        )
        result = tracker.calibrate()
        assert result.aborted
        assert ("calibration", ENTER) not in connection.keys_received

    def test_the_tracker_does_not_enter_its_calibration(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink)
        connection.refuses_calibration = True
        result = tracker.calibrate()
        assert result.ok is False and not result.aborted
        assert "the tracker did not enter its calibration (9 s, 3 tries)" in result.note
        assert "calibrate again" in result.note
        # Asked three times, then the API ends the setup: no endless wait.
        assert [key for _, key in connection.keys_received].count(ord("c")) == 3
        assert connection.exits == 1

    def test_the_tracker_leaves_its_calibration_early(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.leaves_after = 4
        result = tracker.calibrate()
        assert result.ok is False and not result.aborted
        assert "the tracker left its calibration after 4 of 9 targets" in result.note
        assert ("calibration", ENTER) not in connection.keys_received

    def test_the_tracker_does_not_take_the_accepted_fit(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.ignores_enter = True
        result = tracker.calibrate()
        assert result.ok is False
        assert "did not leave its calibration when the fit was accepted" in result.note

    def test_the_link_is_lost(self, fake_pylink, fake_psychopy, caplog):
        tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
        connection.link_dies_after = 5
        with caplog.at_level(logging.ERROR):
            result = tracker.calibrate()
        assert result.ok is False and not result.aborted
        assert result.note.startswith("the link to the tracker was lost after 5 of 9 targets")
        assert "Link terminated" in result.note
        # Nothing more is asked of a tracker that is gone.
        assert connection.exits == 0

    def test_a_setup_that_ends_with_an_error_is_not_a_fit(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = configured(fake_pylink)
        connection.setup_error = RuntimeError("could not enter setup")
        result = tracker.calibrate()
        assert result.ok is False and not result.aborted
        assert "could not enter setup" in result.note
        assert connection.exits == 1


class TestTheCameraSection:
    """Optional: the eye image and its thresholds, asked for from the live
    monitor's camera setup (``camera_action``), the one way in. Opening it
    puts the walk aside; Resume calibrates."""

    def run(self, fake_pylink, fake_psychopy, script, **cfg):
        tracker, connection, _ = configured(fake_pylink, **cfg)
        asked: list[tuple[str, ...]] = []
        queue = list(script)
        self.outcomes: list[tuple[str, str]] = []

        def source(accepted):
            asked.append(tuple(accepted))
            # MENU: once the camera section is open, as the page offers it.
            where = MENU if tracker._drive.state == "camera" else connection.mode
            if queue and where == queue[0][0] and tracker._drive.state in ("camera", "walk"):
                name = queue.pop(0)[1]
                if name in ("resume", "back", "pause"):
                    return [name]
                outcome = tracker.camera_action(
                    CameraRequest(name, f"r{len(self.outcomes)}", generation=0)
                )
                self.outcomes.append((name, outcome.status))
            return []

        tracker.set_command_source(source)
        return tracker, connection, asked

    def test_the_image_then_thresholds_then_a_calibration(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = self.run(
            fake_pylink,
            fake_psychopy,
            [
                (CALIBRATE, "image_request"),
                (MENU, "pupil_threshold_auto"),
                (MENU, "pupil_threshold_up"),
                (MENU, "cr_threshold_down"),
                (MENU, "resume"),
            ],
            calibration_type="HV3",
        )
        connection.on_turn = lambda host, turn: setattr(host, "auto", host.camera)
        result = tracker.calibrate()
        keys = [key for _, key in connection.keys_received]
        up, minus = 0x4800, ord("-")
        assert keys[:7] == [ord("c"), ESC, ENTER, ord("a"), up, minus, ord("c")]
        assert connection.camera
        assert result.ok is True and result.note.startswith("3 of 3 targets taken")

    def test_closing_it_without_calibrating_is_no_fit(self, fake_pylink, fake_psychopy):
        tracker, connection, _ = self.run(
            fake_pylink, fake_psychopy, [(CALIBRATE, "image_request"), (MENU, "pause")]
        )
        result = tracker.calibrate()
        assert result.aborted and result.ok is None
        assert "the camera section was closed without calibrating" in result.note

    def test_a_threshold_action_outside_the_section_is_refused(self, fake_pylink, fake_psychopy):
        # Sent while a target is up: refused, not kept for a later screen,
        # and the walk is not put aside for it.
        tracker, connection, _ = self.run(
            fake_pylink,
            fake_psychopy,
            [(CALIBRATE, "pupil_threshold_auto"), (CALIBRATE, "pause")],
            calibration_type="HV3",
        )
        result = tracker.calibrate()
        assert self.outcomes == [("pupil_threshold_auto", "rejected")]
        keys = [key for _, key in connection.keys_received]
        assert ord("a") not in keys and ENTER not in keys
        assert result.aborted and "abandoned at target" in result.note

    def test_the_command_source_cannot_work_the_camera(self, fake_pylink, fake_psychopy):
        # One way in: a camera command from the walk's command source (a
        # page of an older build) is never offered and never acted on.
        tracker, connection, _ = configured(fake_pylink, calibration_type="HV3")
        queue = ["camera_image", "camera_auto_threshold", "pause"]
        offered: set[str] = set()

        def source(accepted):
            offered.update(accepted)
            if tracker._drive.state == "walk" and queue:
                return [queue.pop(0)]
            return []

        tracker.set_command_source(source)
        result = tracker.calibrate()
        keys = [key for _, key in connection.keys_received]
        assert not [name for name in offered if name.startswith("camera")]
        assert ord("a") not in keys and ENTER not in keys and not connection.camera
        assert result.aborted

    def test_the_tracker_offers_no_host_command(self, fake_pylink, fake_psychopy):
        tracker, _, asked = self.run(fake_pylink, fake_psychopy, [], calibration_advance="auto")
        tracker.calibrate()
        names = {name for accepted in asked for name in accepted}
        # New picture is drawn here and sends the Host nothing; there is no
        # skip, which the Host's calibration has no key for.
        assert names == {"resume", "back", "pause", "new_picture"}
        assert not [name for name in names if "host" in name]


class TestGazeSampleTimes:
    """``GazeSample.t`` must say which sample this is (protocol.py): stamped
    when the sample is first read, and kept for as long as the link hands the
    same sample back. Restamped on every frame, a repeat would look like an
    eye that had stopped dead, and a velocity-ended landing would end
    mid-saccade."""

    def connected(self, fake_pylink, clock: FakeClock) -> tuple[EyeLinkTracker, FakeEyeLink]:
        tracker = EyeLinkTracker(EyeTrackerConfig(backend="eyelink"), None, SCREEN, clock)
        tracker.connect()
        (connection,) = fake_pylink.connections
        return tracker, connection

    def test_a_repeated_sample_keeps_the_time_it_was_first_read(self, fake_pylink):
        clock = FakeClock(start=1.0)
        tracker, connection = self.connected(fake_pylink, clock)
        connection.newest = FakeSample(100.0, 200.0, tracker_ms=5000.0)
        first = tracker.get_gaze()
        clock.advance(0.008)  # the next frame, and the link has nothing newer
        again = tracker.get_gaze()
        assert first is not None and again is not None
        assert first.t == again.t == 1.0

    def test_a_new_sample_is_stamped_on_the_session_clock(self, fake_pylink):
        clock = FakeClock(start=1.0)
        tracker, connection = self.connected(fake_pylink, clock)
        connection.newest = FakeSample(100.0, 200.0, tracker_ms=5000.0)
        tracker.get_gaze()
        clock.advance(0.008)
        connection.newest = FakeSample(110.0, 200.0, tracker_ms=5008.0)
        sample = tracker.get_gaze()
        # The session clock's time, never the tracker's 5008 ms: the two
        # clocks are aligned offline, not mixed online (invariant 2).
        assert sample is not None
        assert (sample.gx, sample.t) == (110.0, pytest.approx(1.008))

    def test_a_blink_is_still_none(self, fake_pylink):
        clock = FakeClock()
        tracker, connection = self.connected(fake_pylink, clock)
        connection.newest = FakeSample(-32768.0, -32768.0, tracker_ms=1.0)
        assert tracker.get_gaze() is None


# ---------------------------------------------------------------------------
# Dropout detection: a recording that dies mid-trial, against a simulated
# Host PC (fake_sdk.FakeEyeLinkHost) on the session's fake clock
# ---------------------------------------------------------------------------

# One display frame at 120 Hz: how often a session asks.
FRAME = 1 / 120


@pytest.fixture
def host_pylink(monkeypatch):
    """A pylink whose EyeLink() is a simulated Host PC recording at 1000 Hz
    on a fake clock that starts at 10 s."""
    return install_fake_pylink(monkeypatch, FakeClock(start=10.0))


def recording(host_pylink, **cfg_kwargs) -> tuple[EyeLinkTracker, FakeEyeLinkHost, FakeClock]:
    """A connected tracker with trial 1's recording segment open, as the
    runner opens it — and the Host PC behind it, and the clock."""
    clock = host_pylink.clock
    tracker = EyeLinkTracker(EyeTrackerConfig(backend="eyelink", **cfg_kwargs), None, SCREEN, clock)
    tracker.connect()
    (host,) = host_pylink.hosts
    tracker.start_trial(1, "attempt 1")
    return tracker, host, clock


def frames(tracker: EyeLinkTracker, clock: FakeClock, seconds: float) -> list[str | None]:
    """Ask the dropout check once a frame for ``seconds``, as the engine
    does, and return every answer."""
    answers = []
    for _ in range(round(seconds / FRAME)):
        clock.advance(FRAME)
        answers.append(tracker.recording_fault())
    return answers


class TestDropoutDetection:
    """recording_fault(): the stale-sample signal, and the Host PC asked why
    only once the samples have stopped."""

    def test_a_healthy_recording_reports_nothing_and_asks_the_host_nothing(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        assert frames(tracker, clock, 2.0) == [None] * 240
        # The healthy path reads the newest link sample and nothing else: no
        # isRecording() round trip in the frame loop.
        assert host.isrecording_calls == 0

    def test_a_host_pc_stop_is_reported_with_its_code(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        frames(tracker, clock, 0.1)
        host.host_stop(ABORT_EXPT)  # the operator aborted on the Host PC
        detail = tracker.recording_fault()
        assert detail is None  # the samples have not been missing long yet
        answers = frames(tracker, clock, 0.1)
        detail = next(answer for answer in answers if answer is not None)
        assert detail.startswith("no new sample from the EyeLink for ")
        assert "(limit 50 ms)" in detail
        assert "isRecording 3, ABORT_EXPT" in detail
        assert "its operator aborted the experiment" in detail
        # Asked once, at the dropout.
        assert host.isrecording_calls == 1

    def test_stale_samples_are_reported_after_the_limit_and_not_before(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        clock.advance(0.010)
        assert tracker.recording_fault() is None  # the newest sample, first seen now
        host.pull_cable()
        clock.advance(0.049)
        assert tracker.recording_fault() is None  # 49 ms: inside the 50 ms limit
        clock.advance(0.002)
        detail = tracker.recording_fault()
        assert detail is not None
        assert detail.startswith("no new sample from the EyeLink for 51 ms (limit 50 ms)")
        # The Host PC still believes it records: the samples stopped on the way.
        assert "still reports recording (isRecording 0)" in detail
        assert "check the link cable" in detail

    def test_the_limit_is_the_rigs(self, host_pylink):
        tracker, host, clock = recording(host_pylink, max_sample_gap_ms=200)
        host.pull_cable()
        assert frames(tracker, clock, 0.19) == [None] * round(0.19 / FRAME)
        assert any(frames(tracker, clock, 0.03))

    def test_a_blink_is_never_a_dropout(self, host_pylink):
        # A blink is samples arriving that say "no eye": MISSING_DATA gaze,
        # with a timestamp that still advances.
        tracker, host, clock = recording(host_pylink)
        host.gaze = (MISSING_DATA, MISSING_DATA)
        for _ in range(240):
            clock.advance(FRAME)
            assert tracker.recording_fault() is None
            assert tracker.get_gaze() is None  # no position, as a blink should be

    def test_a_sample_repeated_within_the_limit_is_not_a_dropout(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        clock.advance(0.010)
        first = tracker.get_gaze()
        # The same sample handed back twice in one instant, and then a gap
        # of 40 ms with nothing new: repeats, all inside the limit.
        assert tracker.recording_fault() is None
        assert tracker.get_gaze() == first
        host.pull_cable()
        assert frames(tracker, clock, 0.040) == [None] * round(0.040 / FRAME)
        host.delivering = True  # the link recovers before the limit
        assert frames(tracker, clock, 1.0) == [None] * 120

    def test_the_gap_between_trials_is_not_a_gap_in_the_trial(self, host_pylink):
        # No recording between trials means no samples, and the newest one
        # is from the last trial. Counted from the segment's start, an ITI
        # of any length is not a dropout.
        tracker, host, clock = recording(host_pylink)
        frames(tracker, clock, 0.5)
        tracker.stop_trial()
        clock.advance(5.0)
        tracker.start_trial(2, "attempt 1")
        assert tracker.recording_fault() is None
        assert frames(tracker, clock, 0.5) == [None] * 60

    def test_a_recording_that_never_delivers_is_a_dropout(self, host_pylink):
        # startRecording() succeeded, and nothing ever arrives.
        tracker, host, clock = recording(host_pylink)
        host.pull_cable()
        answers = frames(tracker, clock, 0.1)
        assert any(answer is not None for answer in answers)

    def test_a_link_that_is_down_is_named(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        frames(tracker, clock, 0.05)
        host.link_down()
        detail = next(answer for answer in frames(tracker, clock, 0.1) if answer is not None)
        assert "did not answer isRecording() (link terminated)" in detail
        assert "the link to it is down" in detail
        assert "100.1.1.1" in detail

    def test_a_code_alhazen_does_not_name_is_still_reported(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        host.host_stop(42)
        detail = next(answer for answer in frames(tracker, clock, 0.1) if answer is not None)
        assert "isRecording 42, a code alhazen does not name" in detail

    def test_once_reported_it_repeats_itself_and_asks_nothing_more(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        host.host_stop()
        detail = next(answer for answer in frames(tracker, clock, 0.1) if answer is not None)
        assert frames(tracker, clock, 0.1) == [detail] * 12
        assert host.isrecording_calls == 1

    def test_no_open_segment_has_nothing_to_report(self, host_pylink):
        clock = host_pylink.clock
        tracker = EyeLinkTracker(EyeTrackerConfig(backend="eyelink"), None, SCREEN, clock)
        tracker.connect()
        clock.advance(1.0)
        assert tracker.recording_fault() is None
        assert tracker.newest_sample_age_s() is None

    def test_the_age_is_the_newest_samples(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        clock.advance(0.010)
        assert tracker.newest_sample_age_s() == 0.0  # a new sample, first seen now
        host.pull_cable()
        clock.advance(0.030)
        assert tracker.newest_sample_age_s() == pytest.approx(0.030)


class TestAfterADropout:
    """What a dropout leaves for the rest of the trial and for the next one:
    the stop and the messages that follow it are logged, not raised, and the
    next start either records again or fails loudly, naming the rig."""

    def dropped(self, host_pylink, how: str = "link_down"):
        tracker, host, clock = recording(host_pylink)
        frames(tracker, clock, 0.05)
        getattr(host, how)()
        detail = next(answer for answer in frames(tracker, clock, 0.1) if answer is not None)
        return tracker, host, clock, detail

    def test_a_stop_after_a_dropout_is_logged_not_raised(self, host_pylink, caplog):
        tracker, host, clock, detail = self.dropped(host_pylink)
        with caplog.at_level(logging.WARNING):
            tracker.stop_trial()
        assert not tracker.is_recording()
        assert "stopRecording() failed after this trial's dropout" in caplog.text
        assert detail in caplog.text

    def test_a_stop_that_fails_without_a_dropout_still_raises(self, host_pylink):
        # Nothing explains it, so it is as unexpected as ever.
        tracker, host, clock = recording(host_pylink)
        host.link_down()
        with pytest.raises(RuntimeError, match="link terminated"):
            tracker.stop_trial()

    def test_messages_after_a_dropout_are_logged_not_raised(self, host_pylink, caplog):
        tracker, host, clock, detail = self.dropped(host_pylink)
        with caplog.at_level(logging.WARNING):
            tracker.send_message("trial_end")
        assert "message 'trial_end' was not written into the EDF" in caplog.text

    def test_a_message_that_fails_without_a_dropout_still_raises(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        host.link_down()
        with pytest.raises(RuntimeError, match="link terminated"):
            tracker.send_message("stim_on")

    def test_a_tracker_that_is_gone_refuses_the_next_trial_naming_the_rig(self, host_pylink):
        tracker, host, clock, detail = self.dropped(host_pylink)
        tracker.stop_trial()
        with pytest.raises(TrackerError) as excinfo:
            tracker.start_trial(2, "attempt 2")
        message = str(excinfo.value)
        assert message.startswith("EyeLink could not start recording at trial 2: the link failed")
        assert "the Host PC at 100.1.1.1" in message
        # What the previous trial died of, since it is almost always the same.
        assert f"The previous trial's recording had already been lost: {detail}." in message
        # Never pylink's bare error, but chained to it.
        assert isinstance(excinfo.value.__cause__, RuntimeError)

    def test_a_link_that_dies_as_recording_starts_keeps_the_rigs_words(
        self, host_pylink, monkeypatch, caplog
    ):
        # startRecording() succeeded, then the link went. The segment is
        # open, and the runner's finally stops it over the same dead link:
        # that stop must be logged, never raise pylink's bare error over the
        # clear one.
        tracker, host, clock = recording(host_pylink)
        tracker.stop_trial()
        started = FakeEyeLinkHost.startRecording

        def start_then_die(self, *flags):
            code = started(self, *flags)
            self.link_down()
            return code

        monkeypatch.setattr(FakeEyeLinkHost, "startRecording", start_then_die)
        with pytest.raises(TrackerError, match="the link failed as recording started"):
            tracker.start_trial(2, "attempt 1")
        with caplog.at_level(logging.WARNING):
            tracker.stop_trial()  # what the runner's finally does: no raise
        assert not tracker.is_recording()
        assert "stopRecording() failed after this trial's dropout" in caplog.text

    def test_a_start_refused_with_a_code_names_the_code(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        tracker.stop_trial()
        host.start_error = 7
        with pytest.raises(TrackerError, match=r"startRecording failed \(code 7\)"):
            tracker.start_trial(2, "attempt 1")
        assert not tracker.is_recording()

    def test_a_tracker_that_comes_back_records_again(self, host_pylink):
        tracker, host, clock, detail = self.dropped(host_pylink, how="host_stop")
        tracker.stop_trial()
        tracker.start_trial(2, "attempt 2")
        assert host.recordings_started == 2
        assert frames(tracker, clock, 0.5) == [None] * 60

    def test_simulate_dropout_stops_the_host_behind_the_backends_back(self, host_pylink):
        # What check-rig does to prove detection works on the real tracker.
        tracker, host, clock = recording(host_pylink)
        frames(tracker, clock, 0.05)
        said = tracker.simulate_dropout()
        assert "stopRecording() through pylink" in said
        assert tracker.is_recording()  # the backend was not told
        assert not host.recording
        detail = next(answer for answer in frames(tracker, clock, 0.1) if answer is not None)
        assert "isRecording -1, TRIAL_ERROR" in detail
        assert "the Host PC is no longer recording" in detail

    def test_simulate_dropout_needs_an_open_recording(self, host_pylink):
        tracker, host, clock = recording(host_pylink)
        tracker.stop_trial()
        with pytest.raises(TrackerError, match="needs an open recording"):
            tracker.simulate_dropout()


# ---------------------------------------------------------------------------
# Teardown: the EDF off the Host PC, and the link released whatever failed
# ---------------------------------------------------------------------------


def link_terminated(*args) -> None:
    """A pylink call on a link that died mid-teardown: pylink's own error."""
    raise RuntimeError("link terminated")


class TestShutdown:
    """shutdown() retrieves the EDF when a run asked for it, and says so
    loudly when it cannot; and it releases the link (close()) whatever
    happened before, the way the TRACKPixx3 backend releases its device."""

    def connected(self, host_pylink) -> tuple[EyeLinkTracker, FakeEyeLinkHost]:
        """A tracker that recorded one trial, as a session leaves it."""
        tracker, host, _ = recording(host_pylink)
        tracker.stop_trial()
        return tracker, host

    def test_the_edf_is_retrieved_and_the_link_released(self, host_pylink, tmp_path):
        # The happy path, unchanged: closed on the Host PC, copied into the
        # run directory under the name the runner gave, then disconnected.
        tracker, host = self.connected(host_pylink)
        tracker.shutdown(tmp_path / "run.edf")
        assert (tmp_path / "run.edf").read_bytes() == b"EDF"
        assert "clear_screen 0" in host.commands
        assert host.closed

    def test_a_link_down_with_a_run_behind_it_raises_naming_the_edf(self, host_pylink, tmp_path):
        # The bug this pins: a dead link was a WARNING and a return, so the
        # runner recorded the run as complete with its eye data still on the
        # Host PC, and the link was never closed.
        tracker, host = self.connected(host_pylink)
        host.link_down()
        destination = tmp_path / "run.edf"
        with pytest.raises(TrackerError) as excinfo:
            tracker.shutdown(destination)
        message = str(excinfo.value)
        # What failed, which file, where it is, and where it belongs.
        assert "the link to the Host PC is down at shutdown" in message
        assert f"'{tracker.host_file}'" in message
        assert "the Host PC at 100.1.1.1" in message
        assert f"copy it from there by hand to {destination}" in message
        assert not destination.exists()
        assert host.closed

    def test_a_link_down_with_no_run_behind_it_is_logged_and_released(self, host_pylink, caplog):
        # check-rig and the accuracy measurement pass no destination: their
        # recording is not data, so a dead link loses nothing and must not
        # turn a check into a failure. It is said, and the link released.
        tracker, host = self.connected(host_pylink)
        host.link_down()
        with caplog.at_level(logging.WARNING):
            tracker.shutdown(None)
        assert "EyeLink link is down at shutdown" in caplog.text
        assert f"'{tracker.host_file}'" in caplog.text
        assert host.closed

    @pytest.mark.parametrize("step", ["setOfflineMode", "closeDataFile"])
    def test_a_link_that_dies_with_no_run_behind_it_raises_a_tracker_error(
        self, host_pylink, monkeypatch, step
    ):
        # check-rig's shutdown(None). Nothing is lost, but a link that dies
        # while the EDF closes is still a fault, and it used to leave as
        # pylink's bare RuntimeError — past check-rig's `except AlhazenError`,
        # as a traceback instead of a failed check.
        tracker, host = self.connected(host_pylink)
        monkeypatch.setattr(FakeEyeLinkHost, step, link_terminated)
        with pytest.raises(TrackerError) as excinfo:
            tracker.shutdown(None)
        message = str(excinfo.value)
        assert "the EyeLink failed while closing the EDF (link terminated)" in message
        assert f"'{tracker.host_file}'" in message and "100.1.1.1" in message
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        assert host.closed

    def test_a_failed_transfer_still_releases_the_link(self, host_pylink, monkeypatch, tmp_path):
        tracker, host = self.connected(host_pylink)
        monkeypatch.setattr(FakeEyeLinkHost, "receiveDataFile", link_terminated)
        with pytest.raises(TrackerError, match=r"failed to retrieve EDF 'AL\w{6}\.EDF'"):
            tracker.shutdown(tmp_path / "run.edf")
        assert host.closed

    @pytest.mark.parametrize("step", ["setOfflineMode", "closeDataFile"])
    def test_a_link_that_dies_while_the_edf_is_closed_names_the_edf(
        self, host_pylink, monkeypatch, tmp_path, step
    ):
        # Up when shutdown() asked, gone a moment later: the same lost
        # retrieval as a link found down, said the same way — not as
        # pylink's bare error, which names no file.
        tracker, host = self.connected(host_pylink)
        monkeypatch.setattr(FakeEyeLinkHost, step, link_terminated)
        with pytest.raises(TrackerError) as excinfo:
            tracker.shutdown(tmp_path / "run.edf")
        message = str(excinfo.value)
        assert "the EyeLink failed while closing the EDF (link terminated)" in message
        assert f"'{tracker.host_file}'" in message
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        assert host.closed

    def test_a_trial_left_open_is_stopped_and_its_failure_named(
        self, host_pylink, monkeypatch, tmp_path
    ):
        # A session that ends mid-trial leaves its segment for shutdown() to
        # stop; a stop that fails there is as much a lost retrieval.
        tracker, host, _ = recording(host_pylink)
        monkeypatch.setattr(FakeEyeLinkHost, "stopRecording", link_terminated)
        with pytest.raises(TrackerError, match=r"'AL\w{6}\.EDF'"):
            tracker.shutdown(tmp_path / "run.edf")
        assert host.closed

    def test_a_close_that_fails_too_does_not_hide_the_first_error(
        self, host_pylink, monkeypatch, tmp_path, caplog
    ):
        # Two failures, one raise: the one naming the stranded EDF is what
        # propagates, and close()'s is logged rather than lost.
        tracker, host = self.connected(host_pylink)
        host.link_down()
        monkeypatch.setattr(FakeEyeLinkHost, "close", link_terminated)
        with caplog.at_level(logging.ERROR), pytest.raises(TrackerError, match=r"'AL\w{6}\.EDF'"):
            tracker.shutdown(tmp_path / "run.edf")
        assert "EyeLink close() failed as well (link terminated)" in caplog.text

    def test_a_close_that_fails_on_its_own_still_raises(self, host_pylink, monkeypatch, tmp_path):
        # The EDF is safe, but a link that would not close is still a fault.
        tracker, host = self.connected(host_pylink)
        monkeypatch.setattr(FakeEyeLinkHost, "close", link_terminated)
        with pytest.raises(RuntimeError, match="link terminated"):
            tracker.shutdown(tmp_path / "run.edf")
        assert (tmp_path / "run.edf").read_bytes() == b"EDF"


class TestAFailedConnect:
    """connect() opens the link and then the EDF on it. When the EDF step
    fails, the link it opened is closed before the error leaves — as the
    SpikeGLX and NI-DAQ backends clean up after their own failed connects —
    rather than left open behind a tracker that reports no connection."""

    @pytest.mark.parametrize("step", ["openDataFile", "sendCommand"])
    def test_the_link_is_released_and_the_error_is_the_rigs(self, host_pylink, monkeypatch, step):
        monkeypatch.setattr(FakeEyeLinkHost, step, link_terminated)
        tracker = EyeLinkTracker(
            EyeTrackerConfig(backend="eyelink"), None, SCREEN, host_pylink.clock
        )
        with pytest.raises(TrackerError, match="EyeLink connect to 100.1.1.1 failed"):
            tracker.connect()
        (host,) = host_pylink.hosts
        assert host.closed
        # Nothing is left for a later shutdown() to talk to: the link is gone.
        host.closed = False
        tracker.shutdown(None)
        assert not host.closed

    def test_a_close_that_fails_as_well_does_not_hide_the_connect_error(
        self, host_pylink, monkeypatch, caplog
    ):
        monkeypatch.setattr(FakeEyeLinkHost, "openDataFile", link_terminated)
        monkeypatch.setattr(FakeEyeLinkHost, "close", link_terminated)
        tracker = EyeLinkTracker(
            EyeTrackerConfig(backend="eyelink"), None, SCREEN, host_pylink.clock
        )
        with caplog.at_level(logging.ERROR), pytest.raises(TrackerError, match="connect"):
            tracker.connect()
        assert "EyeLink close() failed as well" in caplog.text


class TestMonocular:
    """eyetracker.monocular on the EyeLink: sent to the Host PC over the link,
    and checked against what the recording reports."""

    def test_monocular_is_sent_to_the_host(self, fake_pylink, fake_psychopy):
        _, connection, _ = configured(fake_pylink, monocular=True, eye="right")
        assert "binocular_enabled = NO" in connection.commands
        assert "active_eye = RIGHT" in connection.commands

    def test_a_binocular_rig_sends_nothing_about_eyes(self, fake_pylink, fake_psychopy):
        _, connection, _ = configured(fake_pylink)
        assert not [c for c in connection.commands if "binocular" in c or "active_eye" in c]

    def test_a_refused_command_stops_the_session_set_up(self, fake_pylink, fake_psychopy):
        cfg = EyeTrackerConfig(backend="eyelink", monocular=True, eye="right")
        tracker = EyeLinkTracker(cfg, FakeDisplay(), SCREEN, FakeClock())
        tracker.connect()
        (connection,) = fake_pylink.connections
        connection.sendCommand = lambda text: 1 if "binocular" in text else 0  # type: ignore[method-assign]
        with pytest.raises(TrackerError, match="refused 'binocular_enabled = NO'"):
            tracker.configure(SCREEN, FakeClock())

    def _start(self, host_pylink, host_eye: int):
        clock = host_pylink.clock
        cfg = EyeTrackerConfig(backend="eyelink", monocular=True, eye="right")
        tracker = EyeLinkTracker(cfg, None, SCREEN, clock)
        tracker.connect()
        (host,) = host_pylink.hosts
        host.eye = host_eye
        tracker.start_trial(1, "attempt 1")
        return tracker, host

    def test_a_recording_on_the_rigs_eye_reads_it(self, host_pylink):
        tracker, host = self._start(host_pylink, RIGHT_EYE)
        assert host.messages[-1] == "EYE_USED 1 RIGHT"

    @pytest.mark.parametrize("host_eye", [LEFT_EYE, BINOCULAR])
    def test_a_recording_on_any_other_eye_is_refused(self, host_pylink, host_eye):
        with pytest.raises(TrackerError, match="monocular on the right eye"):
            self._start(host_pylink, host_eye)


# ---------------------------------------------------------------------------
# A pylink without LEFT_EYE, RIGHT_EYE and BINOCULAR, as PyLink 2.2.596 is:
# eyeAvailable() still answers 0, 1, 2 or -1
# ---------------------------------------------------------------------------

EYE_NAMES = ("LEFT_EYE", "RIGHT_EYE", "BINOCULAR")


@pytest.fixture
def unnamed_eyes_pylink(host_pylink):
    """The simulated Host PC, behind a pylink that has none of the eye names."""
    for name in EYE_NAMES:
        delattr(host_pylink.module, name)
    return host_pylink


class TestAPylinkWithoutEyeNames:
    def _start(self, pylink, host_eye: int, **cfg_kwargs):
        cfg = EyeTrackerConfig(backend="eyelink", **cfg_kwargs)
        tracker = EyeLinkTracker(cfg, None, SCREEN, pylink.clock)
        tracker.connect()
        (host,) = pylink.hosts
        host.eye = host_eye
        tracker.start_trial(1, "attempt 1")
        return tracker, host

    def test_the_stand_in_has_none_of_the_names(self, unnamed_eyes_pylink):
        for name in EYE_NAMES:
            assert not hasattr(unnamed_eyes_pylink.module, name)

    def test_a_binocular_recording_reads_the_left_eye(self, unnamed_eyes_pylink):
        tracker, host = self._start(unnamed_eyes_pylink, 2)
        assert tracker._eye_index == 0
        assert host.messages[-1] == "EYE_USED 0 LEFT"

    @pytest.mark.parametrize(
        ("host_eye", "index", "message"),
        [(0, 0, "EYE_USED 0 LEFT"), (1, 1, "EYE_USED 1 RIGHT")],
    )
    def test_a_recording_that_is_not_monocular_reads_the_eye_reported(
        self, unnamed_eyes_pylink, host_eye, index, message
    ):
        tracker, host = self._start(unnamed_eyes_pylink, host_eye)
        assert tracker._eye_index == index
        assert host.messages[-1] == message

    def test_a_monocular_left_rig_reads_the_left_eye(self, unnamed_eyes_pylink):
        tracker, host = self._start(unnamed_eyes_pylink, 0, monocular=True, eye="left")
        assert tracker._eye_index == 0
        assert host.messages[-1] == "EYE_USED 0 LEFT"

    def test_a_monocular_right_rig_reads_the_right_eye(self, unnamed_eyes_pylink):
        tracker, host = self._start(unnamed_eyes_pylink, 1, monocular=True, eye="right")
        assert tracker._eye_index == 1
        assert host.messages[-1] == "EYE_USED 1 RIGHT"

    @pytest.mark.parametrize(
        ("eye", "host_eye", "reported"),
        [
            ("right", 0, "the left eye"),
            ("right", 2, "both eyes"),
            ("left", 1, "the right eye"),
            ("left", -1, r"no usable eye \(-1\)"),
        ],
    )
    def test_a_monocular_rig_refuses_any_other_eye_by_name(
        self, unnamed_eyes_pylink, eye, host_eye, reported
    ):
        with pytest.raises(TrackerError, match=f"recording {reported} .* monocular on the {eye}"):
            self._start(unnamed_eyes_pylink, host_eye, monocular=True, eye=eye)

    def test_no_eye_data_is_refused_as_before(self, unnamed_eyes_pylink):
        with pytest.raises(TrackerError, match=r"reported no usable eye \(-1\) at trial 1"):
            self._start(unnamed_eyes_pylink, -1)

    def test_no_eye_data_is_refused_the_same_with_the_names(self, host_pylink):
        with pytest.raises(TrackerError, match=r"reported no usable eye \(-1\) at trial 1"):
            self._start(host_pylink, -1)

    def test_a_calibration_result_names_the_eye(self, fake_pylink, fake_psychopy):
        for name in EYE_NAMES:
            delattr(fake_pylink.module, name)
        for eye, words in [
            (1, "right (reported by the tracker)"),
            (0, "left (reported by the tracker)"),
            (2, "both (reported by the tracker; the session reads the left)"),
            (-1, "not known yet (the tracker reports it when recording starts)"),
        ]:
            tracker, connection, _ = configured(fake_pylink, calibration_advance="auto")
            fake_pylink.connections.clear()
            connection.eye = eye
            assert tracker.calibrate().eye == words

    def test_names_pylink_does_have_are_its_own(self, host_pylink):
        assert [_eye_code(host_pylink.module, name) for name in EYE_NAMES] == [0, 1, 2]
        host_pylink.module.RIGHT_EYE = 7
        assert _eye_code(host_pylink.module, "RIGHT_EYE") == 7

    def test_the_fallbacks_are_eyelink_h(self):
        assert (eyelink.LEFT_EYE, eyelink.RIGHT_EYE, eyelink.BINOCULAR) == (0, 1, 2)
