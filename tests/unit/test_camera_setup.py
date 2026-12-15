"""The live monitor's Camera setup: the capability vocabulary, the session's
judgement of each request, the stale fit, and the TRACKPixx3's side of it.
Everything here is synthetic: no device, no image of anybody."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

import numpy as np
import pytest
from test_devices_viewpixx import connected
from test_live_monitor import TestRuntime as _Runtime
from test_live_monitor import _state
from test_session_eyetracker import AllSettingsTracker, CameraTracker, Session, result

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker import procedures
from alhazen.devices.eyetracker.camera_setup import (
    ALL_PHASES,
    CHANGE_IN_SETUP,
    NOT_OFFERED,
    NOT_VERIFIED,
    SLOTS,
    TRIALS,
    TRIALS_REASON,
    CameraActionTimeout,
    CameraContext,
    CameraOutcome,
    CameraRequest,
    Capability,
    Choice,
    check_value,
    slots,
    valid_geometry,
    valid_point,
    valid_rectangle,
)
from alhazen.devices.eyetracker.trackpixx_camera import CR_ONLY_REASON, NO_SETTER, NO_SWITCH
from alhazen.errors import TrackerError
from alhazen.live_monitor.runtime import LiveMonitorController
from alhazen.testing import FakeClock
from fake_sdk import FakeTrackPixx, install_fake_pypixxlib

BOX = {"left": 4, "top": 2, "right": 20, "bottom": 12}


@pytest.fixture
def session(monkeypatch):
    """A Session factory (test_session_eyetracker.py) whose calibration
    targets the fake subject looks at."""

    def make(tracker_cls: type = CameraTracker, **cfg_kwargs: Any) -> Session:
        s = Session(tracker_cls, None, **cfg_kwargs)
        monkeypatch.setattr(
            procedures, "target_maker", lambda targets, display, screen, clock: s.make_target
        )
        return s

    return make


class TestCapabilities:
    def test_every_place_is_filled_in_the_same_order_for_any_tracker(self) -> None:
        only = Capability("cr_threshold_up", "cr_threshold", "CR +", "action")
        laid_out = slots([only], {"pupil_fit": "No pupil fit selector in this SDK"})
        assert [slot for slot, _label, _entries in laid_out] == [slot for slot, _ in SLOTS]
        by_slot = {slot: entries for slot, _label, entries in laid_out}
        assert by_slot["cr_threshold"] == [only]
        assert by_slot["pupil_fit"][0].disabled_reason == "No pupil fit selector in this SDK"
        assert by_slot["overlay"][0].disabled_reason == NOT_OFFERED

    def test_a_measurement_is_a_readout_never_a_greyed_control(self) -> None:
        readout = Capability("pupil_size", "size", "Pupil", "measurement", value="31 px")
        assert "disabled_reason" not in readout.as_state("setup")
        assert readout.disabled("anything") is readout
        with pytest.raises(ValueError, match="readout"):
            Capability("x", "size", "X", "measurement", disabled_reason="no")

    def test_a_control_is_greyed_outside_its_phases_and_during_trials(self) -> None:
        toggle = Capability("pupil_fit_toggle", "pupil_fit", "Fit", "action")
        assert toggle.refusal("setup") is None
        assert toggle.as_state("validation")["disabled_reason"] == CHANGE_IN_SETUP
        everywhere = Capability("view_next", "eye", "Next", "action", phases=ALL_PHASES)
        assert everywhere.refusal("drift") is None
        assert everywhere.as_state(TRIALS)["disabled_reason"] == TRIALS_REASON

    def test_a_place_that_does_not_exist_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no panel place"):
            Capability("x", "somewhere", "X", "action")

    @pytest.mark.parametrize(
        ("value", "ok"),
        [
            (BOX, True),
            ({"left": 4, "top": 2, "right": 4, "bottom": 12}, False),
            ({"left": -1, "top": 2, "right": 4, "bottom": 12}, False),
            ({"left": 1.5, "top": 2, "right": 4, "bottom": 12}, False),
            ({"left": 4, "top": 2, "right": 20}, False),
            ([4, 2, 20, 12], False),
        ],
    )
    def test_a_rectangle_has_whole_corners_and_an_area(self, value: object, ok: bool) -> None:
        assert valid_rectangle(value) is ok

    def test_a_rectangle_is_held_inside_its_frame(self) -> None:
        assert valid_rectangle(BOX, 32, 24)
        assert not valid_rectangle(BOX, 16, 24)

    def test_points_and_geometry(self) -> None:
        assert valid_point({"x": 3, "y": 0})
        assert not valid_point({"x": 3})
        assert not valid_point({"x": True, "y": 0})
        assert valid_geometry({"width": 32, "height": 24, "seq": 7})
        assert not valid_geometry({"width": 32, "height": 0, "seq": 7})

    def test_values_are_checked_against_the_capability(self) -> None:
        number = Capability("n", "size", "N", "number", bounds=(1, 8))
        assert check_value(number, 8) is None
        assert "from 1 to 8" in (check_value(number, 9) or "")
        assert check_value(number, True) is not None
        choice = Capability(
            "c", "tracking_mode", "C", "choice", choices=(Choice("a", "A"), Choice("b", "B", "no"))
        )
        assert check_value(choice, "a") is None
        assert check_value(choice, "b") == "no"
        assert "no choice" in (check_value(choice, "z") or "")
        action = Capability("a", "overlay", "A", "action")
        assert check_value(action, None) is None
        assert check_value(action, 1) is not None
        pointer = Capability("p", "search_limits", "P", "action", extra={"pointer": True})
        assert check_value(pointer, {"x": 1, "y": 2}) is None
        assert check_value(pointer, None) is not None
        box = Capability("r", "search_limits", "R", "rectangle")
        assert check_value(box, None) is None
        assert check_value(box, BOX) is None


class ActionTracker(CameraTracker):
    """A camera tracker that declares camera actions: a toggle that changes
    tracking, a view step that only changes what is shown, one action per
    eye, and one greyed. Each performs what ``outcomes`` says."""

    camera_unavailable = {"cr_threshold": "No CR threshold in this SDK"}

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock)
        self.acted: list[CameraRequest] = []
        self.fit = "ellipse"
        self.outcomes: dict[str, Any] = {}
        self.capability_reads = 0
        self.capability_error: TrackerError | None = None

    def camera_capabilities(self, context: CameraContext) -> list[Capability]:
        self.capability_reads += 1
        if self.capability_error is not None:
            raise self.capability_error
        locked = Capability("eye_lock_toggle", "advanced", "Eye lock", "action")
        return [
            Capability(
                "pupil_fit_toggle",
                "pupil_fit",
                "Pupil fit",
                "action",
                value=self.fit,
                phases=frozenset({"setup", "calibration"}),
            ),
            Capability(
                "view_next", "eye", "Next view", "action", effect="display", phases=ALL_PHASES
            ),
            Capability("search_limits_left", "search_limits", "Left box", "rectangle", eye="left"),
            locked if context.bench else locked.disabled(NOT_VERIFIED),
        ]

    def camera_action(self, request: CameraRequest) -> CameraOutcome:
        self.acted.append(request)
        outcome = self.outcomes.get(request.action, CameraOutcome("unverified", "sent"))
        if isinstance(outcome, Exception):
            raise outcome
        if request.action == "pupil_fit_toggle" and outcome.status == "confirmed":
            self.fit = outcome.observed
        return outcome


def request(action: str, request_id: str = "r1", **fields: Any) -> CameraRequest:
    fields.setdefault("generation", 0)
    fields.setdefault("phase", "setup")
    return CameraRequest(action, request_id, **fields)


def served(s: Session, *requests: CameraRequest) -> list[str]:
    s.monitor.requests_source = lambda: list(requests)
    return s.monitor.service_live_monitor()


def setup_panel(s: Session, camera: bool = True) -> dict[str, Any]:
    return s.panel("Camera", camera=camera)["data"]["setup"]


def entry(setup: dict[str, Any], name: str) -> dict[str, Any]:
    for slot in setup["slots"]:
        for item in slot["entries"]:
            if item["name"] == name:
                return item
    raise AssertionError(f"no {name} in {[s['slot'] for s in setup['slots']]}")


class TestRequests:
    def test_an_action_is_executed_once_and_reported_as_unverified(self, session) -> None:
        s = session(ActionTracker)
        lines = served(s, request("view_next"))
        assert lines == ["Next view: sent, not verified (sent)."]
        assert [r.action for r in s.tracker.acted] == ["view_next"]
        (event,) = s.events
        assert event[0] == "TRACKER_SETTING"
        assert (
            event[1].items()
            >= {
                "action": "view_next",
                "status": "unverified",
                "source": "live monitor",
                "generation": 0,
                "phase": "setup",
                "effect": "display",
                "fit_invalidated": False,
            }.items()
        )

    def test_a_duplicate_click_is_executed_once_and_never_retried(self, session) -> None:
        s = session(ActionTracker)
        lines = served(s, request("view_next", "same"), request("view_next", "same"))
        assert len(lines) == 1
        assert served(s, request("view_next", "same")) == []
        assert len(s.tracker.acted) == 1

    def test_a_timeout_is_reported_and_not_sent_again(self, session) -> None:
        s = session(ActionTracker)
        s.tracker.outcomes["pupil_fit_toggle"] = CameraActionTimeout("no reply in 0.5 s")
        (line,) = served(s, request("pupil_fit_toggle"))
        assert "sent, no reply: state unknown" in line
        assert len(s.tracker.acted) == 1
        # Unknown is not unchanged: the fit is stale.
        assert s.monitor.fit_stale is not None

    def test_a_tracker_error_after_sending_is_never_a_clean_refusal(self, session) -> None:
        s = session(ActionTracker)
        s.tracker.outcomes["pupil_fit_toggle"] = TrackerError("link dropped")
        (line,) = served(s, request("pupil_fit_toggle"))
        assert "sent, not verified" in line and "link dropped" in line
        assert s.monitor.fit_stale is not None

    def test_a_click_made_under_an_older_generation_is_discarded(self, session) -> None:
        s = session(ActionTracker)
        s.monitor.setup.advance()
        (line,) = served(s, request("pupil_fit_toggle", generation=0))
        assert "not sent" in line and "late" in line
        assert s.tracker.acted == [] and s.events == []

    def test_a_click_that_arrives_in_another_phase_is_discarded(self, session) -> None:
        s = session(ActionTracker)
        (line,) = served(s, request("view_next", phase="calibration"))
        assert "clicked during calibration, arrived during setup" in line
        assert s.tracker.acted == []

    def test_a_greyed_action_is_refused_with_its_reason(self, session) -> None:
        s = session(ActionTracker)
        (line,) = served(s, request("eye_lock_toggle"))
        assert line == f"Eye lock: not sent ({NOT_VERIFIED})."
        assert s.tracker.acted == []

    def test_the_bench_opt_in_offers_it_and_still_reports_unverified(self, session) -> None:
        s = session(ActionTracker)
        # The stand-in backend this Session runs has no such rig key.
        s.monitor._cfg = s.cfg.model_copy(update={"camera_bench_actions": True})
        assert "disabled_reason" not in entry(setup_panel(s), "eye_lock_toggle")
        (line,) = served(s, request("eye_lock_toggle"))
        assert "sent, not verified" in line

    def test_an_action_for_one_eye_never_reaches_the_other(self, session) -> None:
        s = session(ActionTracker)
        (line,) = served(s, request("search_limits_left", value=BOX, eye="right"))
        assert "belongs to the left eye" in line
        assert s.tracker.acted == []
        served(s, request("search_limits_left", "r2", value=BOX, eye="left"))
        assert [r.eye for r in s.tracker.acted] == ["left"]

    def test_a_name_the_tracker_does_not_declare_is_refused(self, session) -> None:
        s = session(ActionTracker)
        (line,) = served(s, request("sample_rate_cycle"))
        assert "no such camera action" in line
        assert s.tracker.acted == []

    def test_a_value_out_of_range_is_refused_before_the_device(self, session) -> None:
        s = session(AllSettingsTracker)
        (line,) = served(s, request("led_intensity", value=99))
        assert "not sent" in line
        assert s.tracker.led == 6

    def test_a_pointer_mapped_onto_a_frame_of_another_size_is_discarded(self, session) -> None:
        class Pointer(ActionTracker):
            def camera_capabilities(self, context: CameraContext) -> list[Capability]:
                return [
                    Capability(
                        "pointer_click", "search_limits", "Click", "action", extra={"pointer": True}
                    )
                ]

        s = session(Pointer)
        s.monitor.camera_sink = lambda frame: None
        s.monitor.stream_camera()
        stale = {"width": 64, "height": 48, "seq": 3}
        (line,) = served(s, request("pointer_click", value={"x": 1, "y": 1}, geometry=stale))
        assert "changed size" in line
        assert s.tracker.acted == []

    def test_a_tracker_without_camera_actions_refuses_them_all(self, session) -> None:
        s = session(CameraTracker)
        (line,) = served(s, request("view_next"))
        assert "no such camera action" in line

    def test_a_numeric_setting_by_name_goes_through_the_same_setter(self, session) -> None:
        s = session(AllSettingsTracker)
        (line,) = served(s, request("iris_size_px", value=120))
        assert line == "Iris size: confirmed."
        assert s.tracker.iris == 120
        assert (
            s.events[0][1].items()
            >= {
                "setting": "iris_size_px",
                "value": 120,
                "requested": 120,
                "observed": 120,
                "previous": 90,
                "fit_invalidated": True,
            }.items()
        )

    def test_automatic_threshold_is_a_request_not_a_confirmed_mode(self, session) -> None:
        s = session(AllSettingsTracker)
        served(s, request("pupil_threshold", value=60))
        (line,) = served(s, request("pupil_threshold", "r2", value=0, generation=1))
        assert "sent, not verified" in line and "cannot confirm" in line


class TestStaleFit:
    def test_a_tracking_change_makes_the_fit_stale_and_drops_its_checks(self, session) -> None:
        s = session(ActionTracker)
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        generation = s.monitor.setup.generation
        s.tracker.outcomes["pupil_fit_toggle"] = CameraOutcome("confirmed", "", "centroid")
        served(s, request("pupil_fit_toggle", generation=generation))
        assert "Pupil fit changed" in (s.monitor.fit_stale or "")
        assert s.monitor.validation is None and s.monitor.drift is None
        assert s.monitor.setup.generation == generation + 1
        assert setup_panel(s)["stale_fit"] == s.monitor.fit_stale

    def test_a_display_change_leaves_the_fit_alone(self, session) -> None:
        s = session(ActionTracker)
        served(s, request("view_next"))
        assert s.monitor.fit_stale is None
        assert s.monitor.setup.generation == 0

    def test_a_confirmed_action_that_changed_nothing_leaves_the_fit_alone(self, session) -> None:
        s = session(ActionTracker)
        s.tracker.outcomes["pupil_fit_toggle"] = CameraOutcome("confirmed", "", "ellipse")
        served(s, request("pupil_fit_toggle"))
        assert s.monitor.fit_stale is None

    def test_a_refused_request_leaves_the_fit_alone(self, session) -> None:
        s = session(ActionTracker)
        served(s, request("eye_lock_toggle"))
        assert s.monitor.fit_stale is None

    def test_a_calibration_made_after_the_change_is_current(self, session) -> None:
        s = session(ActionTracker)
        served(s, request("pupil_fit_toggle"))
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        assert s.monitor.fit_stale is None

    @pytest.mark.parametrize("ended", [result(False), result(None, aborted=True)])
    def test_a_calibration_that_fitted_nothing_leaves_it_stale(self, session, ended) -> None:
        s = session(ActionTracker)
        served(s, request("pupil_fit_toggle"))
        s.tracker.calibration = ended
        s.monitor.calibrate()
        assert s.monitor.fit_stale is not None

    def test_a_change_while_a_target_is_up_stops_the_walk_and_starts_again(self, session) -> None:
        class Walking(ActionTracker):
            """Walks its own targets, reading the session's commands at each;
            the operator changes the pupil fit while target 2 is up."""

            def __init__(self, clock: FakeClock) -> None:
                super().__init__(clock)
                self.walks: list[list[int]] = []
                self.monitor: Any = None

            def set_progress_hook(self, hook: Any) -> None:
                self.hook = hook

            def set_command_source(self, source: Any) -> None:
                self.source = source

            def calibrate(self) -> Any:
                walk: list[int] = []
                self.walks.append(walk)
                for target in (1, 2, 3):
                    self.hook("calibrating", f"target {target} of 3")
                    if len(self.walks) == 1 and target == 2:
                        phase = self.monitor.camera_phase
                        click = request("pupil_fit_toggle", generation=0, phase=phase)
                        self.monitor.requests_source = lambda click=click: [click]
                        # The next report takes the click off the queue.
                        self.hook("calibrating", f"target {target} of 3")
                        self.monitor.requests_source = None
                    if "pause" in self.source({"resume", "back", "pause"}):
                        return result(None, aborted=True)
                    walk.append(target)
                return result(True)

        s = session(Walking)
        s.tracker.monitor = s.monitor
        s.monitor.calibrate()
        # Target 1 of the first walk is not pooled with the second's.
        assert s.tracker.walks == [[1], [1, 2, 3]]
        assert s.monitor.fit_stale is None
        assert s.monitor.calibration is not None and s.monitor.calibration.ok

    def test_a_host_run_calibration_is_current_only_if_the_tracker_says_so(self, session) -> None:
        class HostRun(ActionTracker):
            fresh: bool | None = None

            def camera_phase(self) -> str:
                return "setup"

            def camera_fit_is_fresh(self) -> bool | None:
                return self.fresh

            def set_progress_hook(self, hook: Any) -> None:
                self.hook = hook

            def calibrate(self) -> Any:
                self.hook("camera setup", "")
                self.monitor.setup.handle(request("pupil_fit_toggle"), "setup")
                return result(True)

        for says, stale in ((None, True), (False, True), (True, False)):
            s = session(HostRun)
            s.tracker.monitor = s.monitor
            s.tracker.fresh = says
            s.monitor.calibrate()
            assert (s.monitor.fit_stale is not None) is stale, says

    def test_the_legacy_numeric_request_makes_the_fit_stale_too(self, session) -> None:
        s = session(AllSettingsTracker)
        s.monitor.settings_source = lambda: [("iris_size_px", 120)]
        assert s.monitor.service_live_monitor() == ["Iris size set to 120 px (was 90 px)."]
        assert "Iris size changed" in (s.monitor.fit_stale or "")

    def test_a_setting_written_with_the_value_it_held_changes_nothing(self, session) -> None:
        s = session(AllSettingsTracker)
        s.monitor.settings_source = lambda: [("iris_size_px", 90)]
        s.monitor.service_live_monitor()
        assert s.monitor.fit_stale is None


class TestPanel:
    def test_the_setup_has_every_place_with_reasons_for_the_empty_ones(self, session) -> None:
        s = session(ActionTracker)
        setup = setup_panel(s)
        assert [slot["slot"] for slot in setup["slots"]] == [slot for slot, _ in SLOTS]
        assert entry(setup, "cr_threshold")["disabled_reason"] == "No CR threshold in this SDK"
        assert entry(setup, "eye_lock_toggle")["disabled_reason"] == NOT_VERIFIED
        assert (setup["generation"], setup["phase"]) == (0, "setup")

    def test_the_setup_is_there_before_any_frame_arrives(self, session) -> None:
        s = session(ActionTracker)
        s.tracker.camera_error = TrackerError("no image yet")
        data = s.panel("Camera", camera=True)["data"]
        assert data["form"] == "empty"
        assert "disabled_reason" not in entry(data["setup"], "view_next")

    def test_during_trials_nothing_is_read_and_everything_is_locked(self, session) -> None:
        s = session(ActionTracker)
        setup_panel(s)
        reads = s.tracker.capability_reads
        setup = setup_panel(s, camera=False)
        assert s.tracker.capability_reads == reads
        assert setup["phase"] == TRIALS
        assert entry(setup, "view_next")["disabled_reason"] == TRIALS_REASON

    def test_capabilities_that_cannot_be_read_are_not_offered(self, session) -> None:
        s = session(ActionTracker)
        s.tracker.capability_error = TrackerError("the device did not answer")
        setup = setup_panel(s)
        assert entry(setup, "pupil_fit")["disabled_reason"] == NOT_OFFERED
        (line,) = served(s, request("view_next"))
        assert "no such camera action" in line

    def test_outcomes_are_shown_newest_last_with_their_request_ids(self, session) -> None:
        s = session(ActionTracker)
        served(s, request("view_next", "a"), request("eye_lock_toggle", "b"))
        outcomes = setup_panel(s)["outcomes"]
        assert [(o["request_id"], o["status"]) for o in outcomes] == [
            ("a", "unverified"),
            ("b", "rejected"),
        ]

    def test_the_record_keeps_what_may_have_reached_the_device(self, session) -> None:
        s = session(ActionTracker)
        served(s, request("pupil_fit_toggle", "a"), request("eye_lock_toggle", "b"))
        record = s.monitor.setup.record(s.monitor.fit_stale)
        assert [change["request_id"] for change in record["changes"]] == ["a"]
        assert record["stale_fit"] is not None

    def test_a_legacy_tracker_gets_its_numeric_settings_in_their_places(self, session) -> None:
        s = session(AllSettingsTracker)
        setup = setup_panel(s)
        assert entry(setup, "iris_size_px")["slot"] == "size"
        assert entry(setup, "led_intensity")["slot"] == "illuminator"
        threshold = entry(setup, "pupil_threshold")
        assert (threshold["slot"], threshold["zero_label"]) == ("pupil_threshold", "auto")
        # The old controls are still sent, for a page from before the setup.
        assert [c["setting"] for c in s.panel("Camera", camera=True)["data"]["controls"]] == [
            "iris_size_px",
            "led_intensity",
            "pupil_threshold",
        ]


def by_name(tracker: Any, bench: bool = False) -> dict[str, Capability]:
    context = CameraContext(phase="setup", bench=bench)
    return {c.name: c for c in tracker.camera_capabilities(context)}


class TestTrackPixx:
    @pytest.fixture
    def device(self, monkeypatch) -> FakeTrackPixx:
        fake = install_fake_pypixxlib(monkeypatch)
        fake.libdpx.search_limits = ([1, 2, 30, 20], [0, 0, 0, 0])
        return fake

    def test_without_the_opt_in_everything_unverified_is_greyed(self, device) -> None:
        capabilities = by_name(connected())
        for name in ("search_limits_left", "search_limits_right", "search_limits_enabled"):
            assert capabilities[name].disabled_reason == NOT_VERIFIED
        # The rectangle is read; whether it is in use is not known.
        assert capabilities["search_limits_left"].value["set"] is True
        assert capabilities["search_limits_left"].value["enabled"] is None
        assert capabilities["search_limits_enabled"].value is None
        assert "TPxIsSearchLimitsEnabled" not in device.libdpx.call_log

    def test_cr_only_is_never_offered(self, device) -> None:
        device.libdpx.wrap_mode_registers()
        for bench in (False, True):
            tracking = by_name(connected(), bench)["tracking_mode"]
            assert tracking.disabled_reason == CR_ONLY_REASON
            assert tracking.choices[1].disabled_reason == CR_ONLY_REASON
        assert not any(call.startswith("TPxTrackingMode(1") for call in device.libdpx.call_log)

    def test_the_mode_is_unknown_unless_the_library_returns_it(self, device) -> None:
        tracker = connected()
        assert by_name(tracker, bench=True)["tracking_mode"].evidence == "unknown"
        device.libdpx.wrap_mode_registers()
        device.libdpx.mode_reads_return = False
        tracking = by_name(tracker, bench=True)["tracking_mode"]
        # An older wrapper's None is not mode 0.
        assert (tracking.value, tracking.evidence) == (None, "unknown")
        device.libdpx.mode_reads_return = True
        tracking = by_name(tracker, bench=True)["tracking_mode"]
        assert (tracking.value, tracking.evidence) == ("pupil_cr", "read back")

    def test_the_species_is_read_and_never_set(self, device) -> None:
        device.libdpx.wrap_mode_registers()
        tracker = connected()
        before = len(device.libdpx.call_log)
        species = by_name(tracker, bench=True)["species"]
        assert (species.kind, species.value, species.evidence) == (
            "measurement",
            "human",
            "read back",
        )
        made = device.libdpx.call_log[before:]
        assert "TPxSpecies(0, 0)" in made
        assert not any(call.startswith("TPxSpecies(1") for call in made)

    def test_a_box_is_in_use_only_when_the_device_says_so(self, device) -> None:
        tracker = connected()
        device.libdpx.search_limits_enabled = True
        boxes = by_name(tracker, bench=True)
        assert boxes["search_limits_left"].value["enabled"] is True
        # No rectangle, nothing in use, whatever the switch says.
        assert boxes["search_limits_right"].value["enabled"] is False
        device.libdpx.search_limits_enabled = None
        boxes = by_name(tracker, bench=True)
        assert boxes["search_limits_left"].value["enabled"] is None
        assert boxes["search_limits_enabled"].evidence == "unknown"

    def test_setting_one_eye_leaves_the_other_and_reads_back(self, device) -> None:
        tracker = connected()
        outcome = tracker.camera_action(request("search_limits_right", value=BOX, eye="right"))
        assert outcome.status == "unverified" and "read back" in outcome.detail
        assert device.libdpx.search_limits == ([1, 2, 30, 20], [4, 2, 20, 12])
        outcome = tracker.camera_action(request("search_limits_left", value=None, eye="left"))
        assert device.libdpx.search_limits == ([0, 0, 0, 0], [4, 2, 20, 12])
        assert outcome.observed["set"] is False

    def test_the_subjects_eye_is_mapped_to_its_side_of_the_image(self, device) -> None:
        tracker = connected(camera_left_is="subject_right")
        boxes = by_name(tracker, bench=True)
        # The camera's left rectangle is the subject's right eye.
        assert boxes["search_limits_right"].value["set"] is True
        assert boxes["search_limits_left"].value["set"] is False
        tracker.camera_action(request("search_limits_left", value=BOX, eye="left"))
        assert device.libdpx.search_limits == ([1, 2, 30, 20], [4, 2, 20, 12])

    def test_a_device_that_keeps_its_own_box_is_reported_not_confirmed(self, device) -> None:
        tracker = connected()
        device.libdpx.search_limit_writes_ignored = True
        outcome = tracker.camera_action(request("search_limits_right", value=BOX, eye="right"))
        assert outcome.status == "unverified" and "the device holds" in outcome.detail

    def test_the_switch_is_read_back_separately_from_the_boxes(self, device) -> None:
        tracker = connected()
        outcome = tracker.camera_action(request("search_limits_enabled", value="on"))
        assert (outcome.status, outcome.observed) == ("unverified", "on")
        assert device.libdpx.search_limits == ([1, 2, 30, 20], [0, 0, 0, 0])
        device.libdpx.search_limits_enabled = None
        outcome = tracker.camera_action(request("search_limits_enabled", value="off"))
        assert outcome.observed is None and "does not say" in outcome.detail

    def test_missing_functions_grey_the_control_with_the_sdk_named(self, device, monkeypatch):
        tracker = connected()
        monkeypatch.delattr(type(device.libdpx), "TPxSetSearchLimits")
        for name in ("TPxEnableSearchLimits", "TPxDisableSearchLimits"):
            del device.libdpx.DPxDll.exports[name]
        boxes = by_name(tracker, bench=True)
        assert boxes["search_limits_left"].disabled_reason == NO_SETTER
        assert boxes["search_limits_enabled"].disabled_reason == NO_SWITCH

    def test_limits_that_cannot_be_read_are_not_written(self, device, monkeypatch) -> None:
        tracker = connected()

        def unreadable(self: Any) -> Any:
            raise OSError("read timed out")

        monkeypatch.setattr(type(device.libdpx), "TPxGetSearchLimits", unreadable)
        assert "could not be read" in (
            by_name(tracker, bench=True)["search_limits_left"].disabled_reason or ""
        )
        outcome = tracker.camera_action(request("search_limits_left", value=BOX, eye="left"))
        assert outcome.status == "rejected"
        assert "TPxSetSearchLimits" not in device.libdpx.call_log

    def test_the_places_this_sdk_has_nothing_for_say_so(self, device) -> None:
        assert connected().camera_unavailable["cr_threshold"] == "No CR threshold in this SDK"

    def test_the_recorded_eye_is_a_readout(self, device) -> None:
        eye = by_name(connected(eye="left", monocular=True))["recorded_eye"]
        assert (eye.kind, eye.evidence) == ("measurement", "requested")
        assert "monocular" in eye.value


class TestConfig:
    def test_the_opt_in_is_off_by_default_and_refused_on_a_stand_in(self) -> None:
        assert EyeTrackerConfig(backend="viewpixx").camera_bench_actions is False
        with pytest.raises(ValueError, match="camera_bench_actions"):
            EyeTrackerConfig(backend="mouse_sim", camera_bench_actions=True)


class TestTransport:
    """/api/tracker and /api/camera, over a real server on the loopback."""

    @pytest.fixture
    def served_monitor(self):
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            controller.publish(_state(1, "paused"))
            _Runtime._wait_for_revision(root, token, 1)
            yield controller, root, token
        finally:
            controller.stop()

    @staticmethod
    def _post(root: str, token: str, body: dict[str, Any]) -> int:
        post = urllib.request.Request(
            f"{root}/api/tracker",
            data=json.dumps(body).encode(),
            headers={"X-Alhazen-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(post, timeout=5) as response:
                return int(response.status)
        except urllib.error.HTTPError as refused:
            return refused.code

    @staticmethod
    def _collect(poll: Any, count: int) -> list[Any]:
        got: list[Any] = []
        deadline = time.monotonic() + 3
        while len(got) < count and time.monotonic() < deadline:
            got += poll()
            time.sleep(0.01)
        return got

    @staticmethod
    def _body(action: str, request_id: str, **fields: Any) -> dict[str, Any]:
        return {
            "action": action,
            "request_id": request_id,
            "generation": 2,
            "phase": "setup",
            **fields,
        }

    def test_a_named_action_arrives_with_everything_it_was_clicked_under(self, served_monitor):
        controller, root, token = served_monitor
        geometry = {"width": 32, "height": 24, "seq": 5}
        body = self._body(
            "pointer_click", "t-1", value={"x": 3, "y": 4}, eye="left", geometry=geometry
        )
        assert self._post(root, token, body) == 202
        (got,) = self._collect(controller.poll_camera_requests, 1)
        assert got == CameraRequest(
            "pointer_click",
            "t-1",
            value={"x": 3, "y": 4},
            generation=2,
            phase="setup",
            eye="left",
            geometry=geometry,
        )

    def test_a_click_delivered_twice_is_queued_once(self, served_monitor):
        controller, root, token = served_monitor
        body = self._body("pupil_fit_toggle", "t-twice")
        assert self._post(root, token, body) == 202
        assert self._post(root, token, body) == 202
        assert len(self._collect(controller.poll_camera_requests, 1)) == 1
        time.sleep(0.1)
        assert controller.poll_camera_requests() == []

    @pytest.mark.parametrize(
        "change",
        [
            {"action": "run_command"},
            {"action": "key:C"},
            {"action": ["view_next"]},
            {"generation": None},
            {"generation": -1},
            {"generation": True},
            {"phase": "trials"},
            {"phase": None},
            {"eye": "middle"},
            {"value": "x" * 33},
            {"value": 1.5},
            {"value": {"x": 1, "y": 2}},
            {"geometry": {"width": 0, "height": 24, "seq": 1}},
        ],
        ids=repr,
    )
    def test_anything_but_a_well_formed_named_action_is_refused(self, served_monitor, change):
        controller, root, token = served_monitor
        body = {**self._body("view_next", "t-bad"), **change}
        assert self._post(root, token, body) == 400
        assert controller.poll_camera_requests() == []

    def test_the_numeric_request_of_an_older_page_still_arrives(self, served_monitor):
        controller, root, token = served_monitor
        legacy = {"setting": "iris_size_px", "value": 101, "request_id": "t-legacy"}
        assert self._post(root, token, legacy) == 202
        assert self._collect(controller.poll_settings, 1) == [("iris_size_px", 101)]
        assert controller.poll_camera_requests() == []

    def test_both_kinds_are_kept_whichever_is_polled_first(self, served_monitor):
        controller, root, token = served_monitor
        assert self._post(root, token, self._body("view_next", "t-mixed-1")) == 202
        legacy = {"setting": "led_intensity", "value": 3, "request_id": "t-mixed-2"}
        assert self._post(root, token, legacy) == 202
        settings = self._collect(controller.poll_settings, 1)
        requests = self._collect(controller.poll_camera_requests, 1)
        assert settings == [("led_intensity", 3)]
        assert [r.action for r in requests] == ["view_next"]

    @staticmethod
    def _camera(root: str, token: str, extra: str = "") -> tuple[dict[str, str], bytes]:
        url = f"{root}/api/camera?token={token}&after=0&wait_ms=3000{extra}"
        with urllib.request.urlopen(url, timeout=10) as response:
            return dict(response.headers), response.read()

    def test_colour_travels_beside_grey_and_only_to_a_page_that_asks(self, served_monitor):
        controller, root, token = served_monitor
        grey = np.arange(12, dtype=np.uint8).reshape(3, 4)
        rgb = np.arange(36, dtype=np.uint8).reshape(3, 4, 3)
        controller.publish_camera(grey, 2.0, rgb=rgb)
        deadline = time.monotonic() + 5
        while True:
            headers, body = self._camera(root, token, "&format=rgb")
            if body == rgb.tobytes() or time.monotonic() > deadline:
                break
        assert headers["X-Frame-Format"] == "rgb8"
        assert body == rgb.tobytes()
        # A page from before colour asks for nothing and gets the grey bytes.
        headers, body = self._camera(root, token)
        assert headers["X-Frame-Format"] == "gray8"
        assert body == grey.tobytes()

    def test_a_grey_only_frame_is_grey_whatever_is_asked(self, served_monitor):
        controller, root, token = served_monitor
        grey = np.full((3, 4), 77, dtype=np.uint8)
        controller.publish_camera(grey, 3.0)
        deadline = time.monotonic() + 5
        while True:
            headers, body = self._camera(root, token, "&format=rgb")
            if body == grey.tobytes() or time.monotonic() > deadline:
                break
        assert headers["X-Frame-Format"] == "gray8"
        assert body == grey.tobytes()

    def test_colour_of_another_shape_is_refused(self) -> None:
        controller = LiveMonitorController(auto_open=False)
        grey = np.zeros((3, 4), dtype=np.uint8)
        with pytest.raises(ValueError, match="colour"):
            controller.publish_camera(grey, 0.0, rgb=np.zeros((3, 5, 3), dtype=np.uint8))
        with pytest.raises(ValueError, match="colour"):
            controller.publish_camera(grey, 0.0, rgb=np.zeros((3, 4, 3), dtype=np.float32))


class TestTransportWhileRunning:
    def test_a_camera_action_is_refused_while_trials_run(self) -> None:
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            controller.publish(_state(1, "running"))
            _Runtime._wait_for_revision(root, token, 1)
            body = TestTransport._body("pupil_fit_toggle", "t-run")
            assert TestTransport._post(root, token, body) == 409
            assert controller.poll_camera_requests() == []
        finally:
            controller.stop()


class TestALineNamesItsControl:
    """A step button is labelled for its place on the panel; the line about it
    is read away from there."""

    def test_a_step_is_named_with_the_place_it_stands_in(self) -> None:
        from alhazen.session.camera_setup import _named

        step = Capability("pupil_threshold_up", "pupil_threshold", "+", "action")
        assert _named(step) == "Pupil threshold +"

    def test_a_control_that_names_itself_is_left_alone(self) -> None:
        from alhazen.session.camera_setup import _named

        assert _named(Capability("view_next", "eye", "Next view", "action")) == "Next view"
        box = Capability("search_limits_left", "search_limits", "Left eye box", "rectangle")
        assert _named(box) == "Left eye box"
