"""The EyeLink camera setup wired into alhazen's calibration (calibration.py
``get_input_key`` / ``get_mouse_state``, eyelink.py ``_drive_keys``).

One route and one owner: a named action from the Camera setup panel is the
only way to the camera, and the calibration's drive (eyelink_drive.py) is
the one thing that sends the tracker keys. *Show camera* during a
calibration asks the drive to put its walk aside and open the camera
section; camera keys leave only while the drive rests in that section, never
with a key of the drive's own, never into a walk, a fit being accepted, a
validation or the time after the calibration. The image travels in colour
beside its grey, and nothing of it reaches the subject's screen.

Synthetic: the stand-in tracker of test_devices_eyelink.py, a made-up
palette image, a fake clock.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_devices_eyelink import ENTER, ESC
from test_eyelink_camera_image import FakeWindow, SubjectDisplay, install_sdk

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker.calibration import make_calibration_graphics
from alhazen.devices.eyetracker.camera_setup import NOT_VERIFIED, CameraRequest
from alhazen.devices.eyetracker.eyelink import EyeLinkTracker
from alhazen.devices.eyetracker.eyelink_camera import NOT_ON_SETUP, WALKING
from alhazen.session.eyetracker import EyeTrackerMonitor
from alhazen.testing import FakeClock
from support import SCREEN

UP = 0x4800
GEOMETRY = {"width": 6, "height": 4, "seq": 1}


class Rig:
    """An EyeLink session whose calibration is run by the session's monitor:
    the tracker, a page's request queue, the keyboard, and what was
    published. ``steps`` are played in order, each once its condition holds
    at a turn of pylink's loop: ``(when, do)``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, bench: bool = True, **cfg: Any) -> None:
        self.clock = FakeClock()
        self.state = install_sdk(monkeypatch)
        self.display = SubjectDisplay(self.clock)
        self.cfg = EyeTrackerConfig(
            backend="eyelink",
            **{
                "calibration_opens_camera": False,
                "validation_on_command": False,
                "validate_after_calibration": False,
                "calibration_type": "HV3",
                "camera_bench_actions": bench,
                **cfg,
            },
        )
        self.tracker = EyeLinkTracker(self.cfg, self.display, SCREEN, self.clock)
        self.tracker.connect()
        self.tracker.configure(SCREEN, self.clock)
        self.link = self.state.connections[0]
        self.link.clock = self.clock
        self.link.on_turn = self._turn
        self.monitor = EyeTrackerMonitor(
            self.tracker, self.display, SCREEN, self.clock, self.cfg, poll_keys=lambda: []
        )
        self.queue: list[CameraRequest] = []
        self.monitor.requests_source = self._drain
        self.published: list[tuple[str, str]] = []
        self.monitor.publisher = lambda status, message: self.published.append((status, message))
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.monitor.emit = lambda name, payload: self.events.append((name, payload))
        self.sent: list[Any] = []
        self.monitor.camera_sink = self.sent.append
        self.pressed: list[str] = []
        self.steps: list[tuple[Any, Any]] = []
        self.n = 0
        import psychopy.event as event

        event.getKeys = self._keyboard  # type: ignore[attr-defined]

    # What the stand-ins read ------------------------------------------

    def _drain(self) -> list[CameraRequest]:
        queued, self.queue[:] = list(self.queue), []
        return queued

    def _keyboard(self, modifiers: bool = False) -> list[Any]:
        pressed, self.pressed[:] = list(self.pressed), []
        return [(key, {}) for key in pressed]

    def _turn(self, host: Any, turn: int) -> None:
        self.clock.advance(0.011)  # so the session's idle service is due each turn
        if self.steps and self.steps[0][0]():
            self.steps.pop(0)[1]()

    # What a test says ---------------------------------------------------

    def walking(self) -> bool:
        return self.drive == "walk" and self.link.up is not None

    def in_section(self) -> bool:
        return self.drive == "camera" and self.monitor.camera_phase == "setup"

    @property
    def drive(self) -> str:
        return self.tracker._drive.state

    def click(self, action: str, value: Any = None, **fields: Any) -> None:
        """A click on the Camera setup panel, quoting what the page shows."""
        self.n += 1
        fields.setdefault("phase", self.monitor.camera_phase)
        fields.setdefault("generation", self.monitor.setup.generation)
        fields.setdefault("request_id", f"r{self.n}")
        request_id = fields.pop("request_id")
        self.queue.append(CameraRequest(action, request_id, value=value, **fields))

    def then(self, when: Any, do: Any) -> Rig:
        self.steps.append((when, do))
        return self

    def show_camera(self) -> Rig:
        return self.then(self.walking, lambda: self.click("image_request"))

    def press(self, key: str, when: Any = None) -> Rig:
        return self.then(when or self.in_section, lambda: self.pressed.append(key))

    def host_keys(self) -> list[int]:
        return [key for _where, key in self.link.keys_received]

    def settings(self) -> list[tuple[str, str]]:
        return [
            (payload["action"], payload["status"])
            for name, payload in self.events
            if name == "TRACKER_SETTING" and "action" in payload
        ]

    def said(self, words: str) -> bool:
        return any(words in message for _status, message in self.published)

    def entry(self, name: str) -> dict[str, Any]:
        setup = self.monitor.panels(camera=True)[0]["data"]["setup"]
        return next(e for slot in setup["slots"] for e in slot["entries"] if e["name"] == name)


class TestOneRouteToTheCamera:
    def test_show_camera_puts_the_walk_aside_and_actions_leave_as_host_keys(self, monkeypatch):
        rig = Rig(monkeypatch)
        rig.show_camera()
        rig.then(rig.in_section, lambda: rig.click("pupil_threshold_auto"))
        rig.then(lambda: ord("a") in rig.host_keys(), lambda: rig.click("pupil_threshold_up"))
        rig.press("escape", when=lambda: UP in rig.host_keys())
        result = rig.monitor.calibrate()
        # C, the walk left, the image opened, the two keys, the setup left.
        assert rig.host_keys() == [ord("c"), ESC, ENTER, ord("a"), UP, ESC]
        assert rig.settings() == [
            ("image_request", "unverified"),
            ("pupil_threshold_auto", "unverified"),
            ("pupil_threshold_up", "unverified"),
        ]
        assert rig.said("sent, not verified")
        assert result.aborted and "camera section was closed" in result.note

    def test_a_tuning_key_never_enters_a_running_calibration(self, monkeypatch):
        rig = Rig(monkeypatch, calibration_advance="auto")
        seen: list[dict[str, Any]] = []
        rig.link.auto = False  # held at the first target until the click was answered

        def tune() -> None:
            seen.append(rig.entry("pupil_threshold_auto"))
            rig.click("pupil_threshold_auto")
            rig.click("search_limits_toggle")

        rig.then(rig.walking, tune)
        rig.then(lambda: rig.said("not sent"), lambda: setattr(rig.link, "auto", True))
        result = rig.monitor.calibrate()
        assert seen[0]["disabled_reason"] == WALKING
        # Nothing but the calibration's own keys: start, accept the fit, leave.
        assert rig.host_keys() == [ord("c"), ENTER, ESC]
        assert rig.settings() == []
        assert result.ok is True and rig.monitor.fit_stale is None

    def test_a_click_made_in_the_section_arriving_in_the_walk_is_late(self, monkeypatch):
        rig = Rig(monkeypatch)
        rig.show_camera()
        # Clicked while the section was open; taken off the queue only after
        # Resume started the calibration again.
        held: list[CameraRequest] = []

        def click_and_hold() -> None:
            rig.click("pupil_threshold_auto")
            held.extend(rig._drain())
            rig.pressed.append("space")

        rig.then(rig.in_section, click_and_hold)
        rig.then(rig.walking, lambda: rig.queue.extend(held))
        rig.press("escape", when=lambda: rig.said("late"))
        result = rig.monitor.calibrate()
        assert ord("a") not in rig.host_keys()
        assert rig.settings() == [("image_request", "unverified")]
        assert result.aborted

    def test_a_key_still_waiting_when_the_section_closes_is_dropped(self, monkeypatch):
        rig = Rig(monkeypatch)
        rig.show_camera()

        # Resume and a camera action at the same poll: the calibration's C
        # goes, the camera's key does not go with it or after it.
        def both() -> None:
            rig.click("pupil_threshold_auto")
            rig.pressed.append("space")

        rig.then(rig.in_section, both)
        rig.press("escape", when=rig.walking)
        rig.monitor.calibrate()
        assert rig.host_keys() == [ord("c"), ESC, ENTER, ord("c"), ESC, ESC]
        assert ord("a") not in rig.host_keys()

    def test_nothing_waits_for_the_next_calibration(self, monkeypatch):
        rig = Rig(monkeypatch, calibration_advance="auto")
        rig.link.auto = False
        rig.show_camera()

        # The same turn: ESC closes the section before the key's poll.
        def close_with_a_key_waiting() -> None:
            rig.pressed.append("escape")
            rig.tracker.camera_action(CameraRequest("pupil_fit_toggle", "x", generation=0))

        rig.then(rig.in_section, close_with_a_key_waiting)
        rig.monitor.calibrate()
        # Between procedures: refused, with what to do.
        assert rig.entry("pupil_threshold_auto")["disabled_reason"] == NOT_ON_SETUP
        rig.click("pupil_threshold_auto", phase="setup")
        assert any("not sent" in line for line in rig.monitor.service_live_monitor())
        before = len(rig.host_keys())
        rig.link.auto = True
        result = rig.monitor.calibrate()
        assert rig.host_keys()[before:] == [ord("c"), ENTER, ESC]
        assert ord("q") not in rig.host_keys() and ord("a") not in rig.host_keys()
        assert result.ok is True

    def test_a_click_delivered_twice_is_one_key(self, monkeypatch):
        rig = Rig(monkeypatch)
        rig.show_camera()
        rig.then(rig.in_section, lambda: rig.click("pupil_fit_toggle", request_id="same"))
        rig.then(
            lambda: ord("q") in rig.host_keys(),
            lambda: rig.click("pupil_fit_toggle", request_id="same"),
        )
        # The second delivery is taken off the queue, then a poll goes by.
        rig.then(lambda: not rig.queue, lambda: None)
        rig.then(lambda: True, lambda: None)
        rig.press("escape")
        rig.monitor.calibrate()
        assert rig.host_keys().count(ord("q")) == 1
        assert rig.settings().count(("pupil_fit_toggle", "unverified")) == 1

    def test_without_the_opt_in_only_the_established_actions_are_sent(self, monkeypatch):
        rig = Rig(monkeypatch, bench=False)
        seen: list[dict[str, Any]] = []
        rig.show_camera()

        def tune() -> None:
            seen.append(rig.entry("pupil_fit_toggle"))
            seen.append(rig.entry("pupil_threshold_auto"))
            seen.append(rig.entry("pointer_click"))
            rig.click("pupil_fit_toggle")
            rig.click("pointer_click", {"x": 4, "y": 1}, geometry=GEOMETRY)
            rig.click("pupil_threshold_auto")

        rig.then(rig.in_section, tune)
        rig.press("escape", when=lambda: ord("a") in rig.host_keys())
        rig.monitor.calibrate()
        reasons = [entry.get("disabled_reason") for entry in seen]
        assert reasons == [NOT_VERIFIED, None, NOT_VERIFIED]
        assert ord("q") not in rig.host_keys()
        assert rig.settings() == [
            ("image_request", "unverified"),
            ("pupil_threshold_auto", "unverified"),
        ]

    def test_a_request_source_that_raises_never_reaches_pylink(self, monkeypatch):
        rig = Rig(monkeypatch, calibration_advance="auto")

        def broken() -> list[CameraRequest]:
            raise RuntimeError("the queue is gone")

        rig.monitor.requests_source = broken
        assert rig.monitor.calibrate().ok is True

    def test_the_subjects_screen_gets_targets_only(self, monkeypatch):
        rig = Rig(monkeypatch)
        rig.show_camera()
        rig.then(rig.in_section, lambda: rig.click("pupil_threshold_auto"))
        rig.press("escape", when=lambda: ord("a") in rig.host_keys())
        rig.monitor.calibrate()
        assert rig.sent, "the image did not reach the live monitor"
        assert {draw[0] for draw in rig.state.recorder.draws} == {"circle"}
        assert all(stim.kind != "image" for stim in rig.state.recorder.made)
        assert rig.display.texts == []


class TestTheFitAfterACameraAction:
    def test_a_tracking_action_then_resume_is_a_fresh_fit(self, monkeypatch):
        rig = Rig(monkeypatch, calibration_advance="auto")
        rig.link.auto = False
        rig.show_camera()
        rig.then(rig.in_section, lambda: rig.click("pupil_threshold_auto"))

        def resume() -> None:
            assert rig.monitor.fit_stale is not None
            rig.link.auto = True
            rig.pressed.append("space")

        rig.then(lambda: ord("a") in rig.host_keys(), resume)
        result = rig.monitor.calibrate()
        assert result.ok is True
        assert rig.host_keys() == [ord("c"), ESC, ENTER, ord("a"), ord("c"), ENTER, ESC]
        assert rig.monitor.fit_stale is None

    def test_a_tracking_action_then_closing_leaves_the_fit_stale(self, monkeypatch):
        rig = Rig(monkeypatch, calibration_advance="auto")
        assert rig.monitor.calibrate().ok is True
        rig.link.sendCommand("enable_automatic_calibration = NO")
        rig.show_camera()
        rig.then(rig.in_section, lambda: rig.click("pupil_threshold_auto"))
        rig.press("escape", when=lambda: ord("a") in rig.host_keys())
        second = rig.monitor.calibrate()
        assert second.aborted
        # The earlier fit was made on other settings: it may not be used.
        assert rig.monitor.fit_stale is not None
        rig.link.sendCommand("enable_automatic_calibration = YES")
        assert rig.monitor.calibrate().ok is True
        assert rig.monitor.fit_stale is None

    def test_a_display_action_leaves_the_fit_alone(self, monkeypatch):
        rig = Rig(monkeypatch)
        rig.show_camera()
        rig.then(rig.in_section, lambda: rig.click("view_next"))
        rig.then(lambda: True, lambda: rig.click("overlay_threshold_colors"))
        rig.press("escape", when=lambda: ord("t") in rig.host_keys())
        rig.monitor.calibrate()
        assert rig.monitor.fit_stale is None


class TestTheMouseAndTheImage:
    def test_a_click_on_the_page_is_the_mouse_at_that_pixel_once(self, monkeypatch):
        rig = Rig(monkeypatch)
        states: list[Any] = []
        graphics = rig.state.graphics
        rig.show_camera()

        def click() -> None:
            graphics.setup_image_display(6, 4)
            assert rig.sent[-1].pixels.shape == (4, 6)
            rig.click("pointer_click", {"x": 4, "y": 1}, geometry=GEOMETRY)

        rig.then(lambda: rig.in_section() and bool(rig.sent), click)
        rig.then(lambda: rig.said("click handed over"), lambda: None)
        rig.then(lambda: True, lambda: states.append(graphics.get_mouse_state()))
        rig.then(lambda: True, lambda: rig.clock.advance(0.2))
        rig.then(lambda: True, lambda: states.append(graphics.get_mouse_state()))
        rig.then(lambda: True, lambda: states.append(graphics.get_mouse_state()))
        rig.press("escape")
        rig.monitor.calibrate()
        assert states == [((4.0, 1.0), 1), ((4.0, 1.0), 0), ((3.0, 2.0), 0)]

    def test_a_click_mapped_onto_an_image_of_another_size_is_discarded(self, monkeypatch):
        rig = Rig(monkeypatch)
        states: list[Any] = []
        graphics = rig.state.graphics
        rig.show_camera()

        def click() -> None:
            graphics.setup_image_display(6, 4)
            stale = {"width": 12, "height": 8, "seq": 1}
            rig.click("pointer_click", {"x": 4, "y": 1}, geometry=stale)

        rig.then(lambda: rig.in_section() and bool(rig.sent), click)
        rig.then(lambda: rig.said("changed size"), lambda: None)
        rig.then(lambda: True, lambda: states.append(graphics.get_mouse_state()))
        rig.press("escape")
        rig.monitor.calibrate()
        assert states == [((3.0, 2.0), 0)]

    def test_the_image_travels_in_the_hosts_colours_beside_its_grey(self, monkeypatch):
        rig = Rig(monkeypatch)
        rig.show_camera().press("escape", when=lambda: rig.in_section() and bool(rig.sent))
        rig.monitor.calibrate()
        frame = rig.tracker.camera_frame()
        assert frame.pixels.shape == (4, 6)
        assert frame.rgb is not None and frame.rgb.shape == (4, 6, 3)
        # The pupil box keeps the colour the Host PC drew it in; in the grey
        # frame the same pixel is the overlay's white.
        green = (frame.rgb == (0, 255, 0)).all(axis=-1)
        assert green.any()
        assert (frame.pixels[green] == 255).all()
        # A plain grey pixel of the eye image is the same grey in both.
        assert tuple(int(v) for v in frame.rgb[2, 5]) == (128, 128, 128)

    def test_graphics_without_a_camera_setup_are_as_they_were(self, monkeypatch):
        install_sdk(monkeypatch)
        clock = FakeClock()
        graphics = make_calibration_graphics(None, FakeWindow(clock), SCREEN, now=clock.now)
        graphics.setup_image_display(384, 320)
        assert graphics.get_input_key() is None
        assert graphics.get_mouse_state() == ((192.0, 160.0), 0)
