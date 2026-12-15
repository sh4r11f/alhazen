"""The EyeLink side of the camera setup (devices/eyetracker/eyelink_camera.py):
named Host actions become the one documented camera-setup key, only while the
Host PC itself says it is on its setup screen, only for a rig that opted in
to bench verification, and never as a confirmed change. Synthetic throughout:
a stand-in pylink, a fake clock, no link and no image of anybody.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from alhazen.devices.eyetracker.camera_setup import (
    EYELINK_ACTIONS,
    NOT_VERIFIED,
    SLOT_NAMES,
    CameraContext,
    CameraRequest,
    slots,
)
from alhazen.devices.eyetracker.eyelink_camera import (
    CLICK_HELD_S,
    CLOSED,
    ELSEWHERE,
    ESTABLISHED,
    HOST_KEYS,
    HOST_ONLY_RATE,
    KEY_EXPIRES_S,
    NOT_ON_SETUP,
    OPEN,
    POLL_STALE_S,
    REACHABLE,
    SET_BY_RIG,
    UNAVAILABLE,
    WALKING,
    EyeLinkCamera,
)
from alhazen.testing import FakeClock

PYLINK = SimpleNamespace(
    EL_IMAGE_MODE=2,
    EL_SETUP_MENU_MODE=3,
    EL_CALIBRATE_MODE=11,
    EL_VALIDATE_MODE=12,
    EL_DRIFT_CORR_MODE=13,
    ENTER_KEY=0x000D,
    CURS_UP=0x4800,
    CURS_DOWN=0x5000,
    CURS_LEFT=0x4B00,
    CURS_RIGHT=0x4D00,
    JUNK_KEY=1,
)
RECORD_MODE = 14
BENCH = CameraContext(phase="setup", bench=True)
PLAIN = CameraContext(phase="setup", bench=False)
GEOMETRY = {"width": 192, "height": 160, "seq": 4}


def request(action: str, value: Any = None, **fields: Any) -> CameraRequest:
    return CameraRequest(action, f"r-{action}", value=value, generation=0, phase="setup", **fields)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def camera(clock: FakeClock) -> EyeLinkCamera:
    """A camera setup whose Host PC is on its setup menu."""
    camera = EyeLinkCamera(PYLINK, now=clock.now, eye="left", monocular=False)
    camera.note_section(OPEN)
    camera.note_mode(PYLINK.EL_SETUP_MENU_MODE)
    return camera


def by_name(camera: EyeLinkCamera, context: CameraContext) -> dict[str, Any]:
    return {capability.name: capability for capability in camera.capabilities(context)}


class TestWhatIsOffered:
    def test_no_action_is_a_procedure_key(self) -> None:
        # C, V, D, accept and cancel stay where they are: nothing here sends them.
        procedure = {"c", "v", "d", "space", "escape", "backspace", "o"}
        plain = {key.key for key in HOST_KEYS if not key.modifiers}
        assert plain.isdisjoint(procedure)
        assert {key.key for key in HOST_KEYS if key.key == "return"} == {"return"}

    def test_every_action_is_one_the_server_passes_on_and_has_a_place(self) -> None:
        names = {key.action for key in HOST_KEYS} | {"pointer_click"}
        assert names <= set(EYELINK_ACTIONS)
        assert {key.slot for key in HOST_KEYS} <= SLOT_NAMES

    def test_without_the_bench_opt_in_only_the_established_actions_are_offered(
        self, camera
    ) -> None:
        # The image, the next view and the thresholds are what alhazen's
        # calibration already sent in its camera section; nothing else.
        offered = by_name(camera, PLAIN)
        assert {
            "image_request",
            "view_next",
            "pupil_threshold_auto",
            "pupil_threshold_up",
            "pupil_threshold_down",
            "cr_threshold_up",
            "cr_threshold_down",
        } == ESTABLISHED
        for key in HOST_KEYS:
            reason = offered[key.action].disabled_reason
            if key.action in ESTABLISHED:
                assert reason is None, key.action
            else:
                assert reason in {NOT_VERIFIED, HOST_ONLY_RATE}, key.action
        assert offered["pointer_click"].disabled_reason == NOT_VERIFIED

    def test_the_bench_opt_in_offers_them_on_the_setup_screen_only(self, camera) -> None:
        offered = by_name(camera, BENCH)
        assert offered["pupil_threshold_auto"].disabled_reason is None
        assert offered["pointer_click"].disabled_reason is None
        camera.note_mode(PYLINK.EL_CALIBRATE_MODE)
        assert by_name(camera, BENCH)["pupil_threshold_auto"].disabled_reason == NOT_ON_SETUP

    def test_the_sample_rate_is_never_offered(self, camera) -> None:
        assert by_name(camera, BENCH)["sample_rate_cycle"].disabled_reason == HOST_ONLY_RATE
        assert camera.act(request("sample_rate_cycle")).status == "rejected"
        assert camera.take_keys() == []

    def test_a_monocular_rig_keeps_its_eye(self, clock) -> None:
        camera = EyeLinkCamera(PYLINK, now=clock.now, eye="right", monocular=True)
        camera.note_mode(PYLINK.EL_SETUP_MENU_MODE)
        offered = by_name(camera, BENCH)
        assert offered["eye_lock_toggle"].disabled_reason == SET_BY_RIG
        assert offered["recorded_eye"].value == "right eye (monocular)"
        assert camera.act(request("eye_lock_toggle")).status == "rejected"
        assert camera.take_keys() == []

    def test_the_image_shown_is_apart_from_the_eye_recorded(self, camera) -> None:
        camera.note_title("RIGHT EYE, thresholds 95/200")
        offered = by_name(camera, BENCH)
        assert offered["inspected_view"].value == "RIGHT EYE, thresholds 95/200"
        assert offered["inspected_view"].evidence == "host only"
        assert offered["recorded_eye"].kind == "measurement"
        assert "RIGHT" not in str(offered["recorded_eye"].value)

    def test_an_action_has_no_value_to_show_for_it(self, camera) -> None:
        # A key press has no reply: nothing is claimed of its result.
        offered = by_name(camera, BENCH)
        assert offered["pupil_fit_toggle"].value is None
        assert offered["pupil_fit_toggle"].evidence == "unknown"

    def test_what_the_offline_read_held_is_a_readout_that_says_when(self, camera) -> None:
        assert "host_corneal_mode" not in by_name(camera, BENCH)
        camera.note_reported({"corneal_mode": "YES", "sample_rate": "1000", "other": "x"})
        offered = by_name(camera, BENCH)
        assert offered["host_corneal_mode"].kind == "measurement"
        assert offered["host_corneal_mode"].value == "YES (at the last offline read)"
        assert offered["host_sample_rate"].slot == "advanced"
        assert "host_other" not in offered

    def test_every_place_is_filled_and_size_says_why_it_is_empty(self, camera) -> None:
        laid_out = {
            slot: entries for slot, _, entries in slots(camera.capabilities(BENCH), UNAVAILABLE)
        }
        assert set(laid_out) == SLOT_NAMES
        (size,) = laid_out["size"]
        assert size.disabled_reason == UNAVAILABLE["size"]


class TestKeys:
    def test_an_action_is_its_one_host_key_handed_over_once(self, camera) -> None:
        outcome = camera.act(request("pupil_threshold_auto"))
        assert outcome.status == "unverified"
        assert "check the Host PC" in outcome.detail
        assert camera.take_keys() == [(ord("a"), 0)]
        assert camera.take_keys() == []

    @pytest.mark.parametrize(
        ("action", "expected"),
        [
            ("image_request", (PYLINK.ENTER_KEY, 0)),
            ("view_next", (PYLINK.CURS_RIGHT, 0)),
            ("pupil_threshold_up", (PYLINK.CURS_UP, 0)),
            ("cr_threshold_up", (ord("+"), 0)),
            ("cr_threshold_down", (ord("-"), 0)),
            ("search_limits_move_left", (PYLINK.CURS_LEFT, 1)),
            ("search_limits_wider", (PYLINK.CURS_RIGHT, 256)),
            ("search_limits_toggle", (ord("u"), 0)),
            ("overlay_threshold_colors", (ord("t"), 0)),
        ],
    )
    def test_the_documented_key_of_each_action(self, camera, action, expected) -> None:
        assert camera.act(request(action)).status == "unverified"
        assert camera.take_keys() == [expected]

    def test_keys_keep_their_order(self, camera) -> None:
        for action in ("pupil_threshold_up", "pupil_threshold_up", "pupil_threshold_down"):
            camera.act(request(action))
        assert camera.take_keys() == [
            (PYLINK.CURS_UP, 0),
            (PYLINK.CURS_UP, 0),
            (PYLINK.CURS_DOWN, 0),
        ]

    def test_an_unknown_name_sends_nothing(self, camera) -> None:
        assert camera.act(request("run_command")).status == "rejected"
        assert camera.take_keys() == []

    @pytest.mark.parametrize(
        "mode", [PYLINK.EL_CALIBRATE_MODE, PYLINK.EL_VALIDATE_MODE, RECORD_MODE, None]
    )
    def test_nothing_is_taken_off_the_setup_screen(self, camera, mode) -> None:
        # The same key means something else during a calibration.
        camera.note_mode(mode)
        outcome = camera.act(request("pupil_threshold_auto"))
        assert (outcome.status, outcome.detail) == ("rejected", NOT_ON_SETUP)
        assert camera.take_keys() == []

    def test_a_key_still_waiting_when_the_host_leaves_setup_is_dropped(self, camera) -> None:
        camera.act(request("pupil_fit_toggle"))
        camera.note_mode(PYLINK.EL_CALIBRATE_MODE)
        camera.note_mode(PYLINK.EL_SETUP_MENU_MODE)
        assert camera.take_keys() == []

    def test_a_key_that_waited_too_long_is_dropped_not_sent_late(self, camera, clock) -> None:
        camera.act(request("pupil_fit_toggle"))
        clock.advance(KEY_EXPIRES_S + 0.01)
        camera.note_mode(PYLINK.EL_SETUP_MENU_MODE)
        assert camera.take_keys() == []

    def test_a_mode_read_by_a_poll_that_stopped_is_no_mode(self, camera, clock) -> None:
        # doTrackerSetup() returned: nothing polls, so nothing can be delivered.
        clock.advance(POLL_STALE_S + 0.01)
        assert camera.act(request("pupil_threshold_auto")).status == "rejected"
        assert camera.phase() == ELSEWHERE
        assert by_name(camera, BENCH)["image_request"].disabled_reason == NOT_ON_SETUP

    def test_before_any_poll_nothing_is_taken(self, clock) -> None:
        camera = EyeLinkCamera(PYLINK, now=clock.now, eye="left", monocular=False)
        assert camera.act(request("image_request")).status == "rejected"
        assert camera.phase() == ELSEWHERE

    def test_a_pylink_without_the_mode_names_uses_the_header_values(self, clock) -> None:
        camera = EyeLinkCamera(SimpleNamespace(), now=clock.now, eye="left", monocular=False)
        camera.note_section(OPEN)
        camera.note_mode(3)
        assert camera.phase() == "setup"
        camera.note_mode(12)
        assert camera.phase() == "validation"


class TestPhaseAndFit:
    def test_the_phase_is_what_the_host_is_doing(self, camera) -> None:
        assert camera.phase() == "setup"
        camera.note_mode(PYLINK.EL_IMAGE_MODE)
        assert camera.phase() == "setup"
        camera.note_mode(PYLINK.EL_CALIBRATE_MODE)
        assert camera.phase() == "calibration"
        camera.note_mode(PYLINK.EL_VALIDATE_MODE)
        assert camera.phase() == "validation"
        camera.note_mode(PYLINK.EL_DRIFT_CORR_MODE)
        assert camera.phase() == "drift"
        camera.note_mode(RECORD_MODE)
        assert camera.phase() == ELSEWHERE

    def test_a_fit_is_fresh_only_when_a_calibration_began_after_the_change(self, camera) -> None:
        assert camera.fit_is_fresh() is None
        camera.act(request("pupil_threshold_auto"))
        assert camera.fit_is_fresh() is False
        # A validation alone fits nothing.
        camera.note_mode(PYLINK.EL_VALIDATE_MODE)
        assert camera.fit_is_fresh() is False
        camera.note_mode(PYLINK.EL_CALIBRATE_MODE)
        assert camera.fit_is_fresh() is True
        camera.note_mode(PYLINK.EL_SETUP_MENU_MODE)
        camera.act(request("cr_threshold_up"))
        assert camera.fit_is_fresh() is False

    def test_a_display_action_leaves_the_fit_as_it_was(self, camera) -> None:
        camera.note_mode(PYLINK.EL_CALIBRATE_MODE)
        camera.note_mode(PYLINK.EL_SETUP_MENU_MODE)
        for action in ("image_request", "view_next", "overlay_crosshairs"):
            camera.act(request(action))
        assert camera.fit_is_fresh() is True


class TestMouse:
    SIZE = (192, 160)

    def test_with_no_click_the_mouse_is_at_the_centre_and_not_pressed(self, camera) -> None:
        assert camera.mouse(self.SIZE) == ((96.0, 80.0), 0)

    def test_a_click_is_pressed_at_its_pixel_then_released_there(self, camera, clock) -> None:
        click = request("pointer_click", {"x": 40, "y": 30}, geometry=GEOMETRY)
        assert camera.act(click).status == "unverified"
        assert camera.mouse(self.SIZE) == ((40.0, 30.0), 1)
        clock.advance(CLICK_HELD_S + 0.01)
        camera.note_mode(PYLINK.EL_IMAGE_MODE)
        assert camera.mouse(self.SIZE) == ((40.0, 30.0), 0)
        assert camera.mouse(self.SIZE) == ((96.0, 80.0), 0)

    def test_a_click_without_the_frame_it_was_made_on_is_refused(self, camera) -> None:
        assert camera.act(request("pointer_click", {"x": 40, "y": 30})).status == "rejected"
        assert camera.act(request("pointer_click", None, geometry=GEOMETRY)).status == "rejected"
        assert camera.mouse(self.SIZE) == ((96.0, 80.0), 0)

    def test_a_click_outside_the_image_being_sent_is_never_pressed(self, camera) -> None:
        camera.act(request("pointer_click", {"x": 500, "y": 30}, geometry=GEOMETRY))
        assert camera.mouse(self.SIZE) == ((96.0, 80.0), 0)

    def test_a_click_is_released_when_the_host_leaves_the_setup_screen(self, camera) -> None:
        camera.act(request("pointer_click", {"x": 40, "y": 30}, geometry=GEOMETRY))
        camera.note_mode(PYLINK.EL_CALIBRATE_MODE)
        assert camera.mouse(self.SIZE) == ((96.0, 80.0), 0)

    def test_release_forgets_keys_and_clicks(self, camera) -> None:
        camera.act(request("pointer_click", {"x": 40, "y": 30}, geometry=GEOMETRY))
        camera.act(request("pupil_fit_toggle"))
        camera.release()
        assert camera.take_keys() == []
        assert camera.mouse(self.SIZE) == ((96.0, 80.0), 0)

    def test_a_click_counts_as_a_tracking_change(self, camera) -> None:
        camera.act(request("pointer_click", {"x": 40, "y": 30}, geometry=GEOMETRY))
        assert camera.fit_is_fresh() is False


class TestColour:
    def test_the_colour_image_goes_with_the_grey_frame_of_its_size_once(self, camera) -> None:
        colour = np.zeros((4, 6, 3), dtype=np.uint8)
        colour[1, 2] = (0, 255, 0)
        camera.colour_frame(colour)
        got = camera.take_colour((4, 6))
        assert got is not None and got.shape == (4, 6, 3)
        assert tuple(got[1, 2]) == (0, 255, 0)
        assert camera.take_colour((4, 6)) is None

    def test_a_colour_image_of_another_size_is_not_used(self, camera) -> None:
        camera.colour_frame(np.zeros((4, 6, 3), dtype=np.uint8))
        assert camera.take_colour((5, 6)) is None


class TestTheSectionOfTheCalibration:
    """The calibration that owns the tracker's keys says where it stands
    (``note_section``): camera keys are handed over in its open camera
    section alone, whatever mode the tracker reports."""

    def waiting(self, clock: FakeClock, section: str, mode: int) -> EyeLinkCamera:
        camera = EyeLinkCamera(PYLINK, now=clock.now, eye="left", monocular=False)
        camera.note_section(section)
        camera.note_mode(mode)
        return camera

    def test_closed_is_refused_even_on_the_setup_menu(self, clock) -> None:
        # A validation or a drift check draws through the same graphics.
        camera = self.waiting(clock, CLOSED, PYLINK.EL_SETUP_MENU_MODE)
        assert camera.act(request("pupil_threshold_auto")).status == "rejected"
        assert camera.act(request("image_request")).status == "rejected"
        assert camera.take_keys() == [] and camera.take_wanted() is False
        assert by_name(camera, BENCH)["image_request"].disabled_reason == NOT_ON_SETUP

    def test_reachable_takes_show_camera_alone_and_sends_no_key_for_it(self, clock) -> None:
        camera = self.waiting(clock, REACHABLE, PYLINK.EL_CALIBRATE_MODE)
        assert camera.phase() == "calibration"
        offered = by_name(camera, BENCH)
        assert offered["image_request"].disabled_reason is None
        assert offered["pupil_threshold_auto"].disabled_reason == WALKING
        assert camera.act(request("pupil_threshold_auto")).status == "rejected"
        assert camera.act(request("pointer_click", {"x": 1, "y": 1}, geometry=GEOMETRY)).status == (
            "rejected"
        )
        assert camera.act(request("image_request")).status == "unverified"
        # The calibration opens the section itself: asked once, no key queued.
        assert camera.take_keys() == []
        assert camera.take_wanted() is True and camera.take_wanted() is False
        assert camera.fit_is_fresh() is not False  # opening it is no tracking change

    def test_a_wish_for_the_section_does_not_outlive_its_chance(self, clock) -> None:
        camera = self.waiting(clock, REACHABLE, PYLINK.EL_CALIBRATE_MODE)
        camera.act(request("image_request"))
        camera.note_section(CLOSED)  # the fit was being accepted by then
        assert camera.take_wanted() is False

    def test_keys_waiting_when_the_section_closes_are_dropped(self, camera) -> None:
        camera.act(request("pupil_threshold_auto"))
        camera.act(request("pointer_click", {"x": 1, "y": 1}, geometry=GEOMETRY))
        camera.note_section(CLOSED)
        camera.note_section(OPEN)
        assert camera.take_keys() == []
        assert camera.mouse((192, 160)) == ((96.0, 80.0), 0)
