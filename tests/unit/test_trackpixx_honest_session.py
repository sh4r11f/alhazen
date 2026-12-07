"""What the session does with a TRACKPixx3 calibration that says what was
measured: the records, the ledger, the start-up request and the panels."""

from __future__ import annotations

from typing import Any

import pytest
import test_session_eyetracker as monitor_tests
import test_startup_calibration as startup_tests
from test_checks import by_name, sim_rig
from test_session_eyetracker import CameraTracker, IrisTracker, Session
from test_startup_calibration import MONITOR, Device, good_record, make

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker import trackpixx_setup as setup
from alhazen.devices.eyetracker.protocol import (
    CalibrationEye,
    CalibrationResult,
    CameraEye,
    CameraFrame,
)
from alhazen.devices.eyetracker.viewpixx import eye_status_text
from alhazen.session.checks import check_rig
from alhazen.session.eyetracker import eye_alert, eye_stat
from alhazen.session.startup_calibration import ledger_entry, previous_calibration
from fake_sdk import install_fake_pypixxlib

session = monitor_tests.session

STATE = {
    "pupil_size_calibration": "cleared",
    "search_limits_cleared": False,
    "search_limits": {"left": [0, 0, 0, 0], "right": [0, 0, 0, 0]},
}
NOTE = "the left eye was not measured at target 2 of 5"


def walked(ok: bool | None = False, note: str = NOTE, unmeasured=(2,)) -> CalibrationResult:
    """A TRACKPixx3 walk that began: ``ok`` False is one the device kept
    with an unmeasured target of the required eye."""
    return CalibrationResult(
        ok=ok,
        layout="HV5",
        n_targets=5,
        eye="left",
        advance="manual",
        t=1.0,
        note=note,
        eye_naming="subject",
        camera_eye="left",
        required_eyes=(
            CalibrationEye(
                "left",
                5 - len(unmeasured),
                tuple(unmeasured),
                0.4,
                3,
                0.2,
                (True, None, True, True, False),
            ),
        ),
        targets_verified=True,
        max_fit_error_deg=None,
        device_state=STATE,
    )


class TestTheRecord:
    def test_the_event_carries_what_was_measured(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = walked()
        s.monitor.calibrate()
        (name, payload) = s.events[0]
        assert name == "CALIBRATION"
        assert payload["ok"] is False and payload["note"] == NOTE
        assert payload["targets_verified"] is True
        assert payload["max_fit_error_deg"] is None
        assert payload["device_state"] == STATE
        assert payload["required_eyes"] == [
            {
                "eye": "left",
                "n_measured": 4,
                "unmeasured_targets": [2],
                "worst_error_deg": 0.4,
                "worst_target": 3,
                "mean_error_deg": 0.2,
                "reflection_at_accept": [True, None, True, True, False],
                "required": True,
                "n_looks": 0,
                "pupil_fraction": None,
                "reflection_fraction": None,
            }
        ]
        assert payload["other_eyes"] == []

    def test_a_tracker_with_none_of_it_keeps_its_event(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = monitor_tests.result(True)
        s.monitor.calibrate()
        payload = s.events[0][1]
        assert not {"required_eyes", "targets_verified", "device_state"} & set(payload)

    def test_the_ledger_entry_carries_it_too(self) -> None:
        entry = ledger_entry(
            walked(), startup_tests.VIEWPIXX, MONITOR, subject="s01", session=1, run_dir="run"
        )
        assert entry["ok"] is False
        assert entry["required_eyes"][0]["unmeasured_targets"] == [2]
        assert entry["device_state"] == STATE and entry["targets_verified"] is True

    def test_a_failed_walk_is_heard_by_the_ledger_and_resets_the_corrections(self, session) -> None:
        s = session(validate_after_calibration=False)
        heard: list[CalibrationResult] = []
        s.monitor.on_calibrated = heard.append
        s.tracker.calibration = walked()
        s.monitor.calibrate()
        assert heard == [s.tracker.calibration]
        assert s.events[0][1]["correction_reset"] is True
        assert s.events[0][1]["ledger"] == "recorded"

    def test_a_failed_walk_is_not_validated(self, session) -> None:
        s = session()
        s.tracker.calibration = walked()
        s.monitor.calibrate()
        assert s.monitor.validation is None
        assert [name for name, _ in s.events] == ["CALIBRATION"]


class TestTheStartUpRequest:
    def test_it_returns_to_the_decision_screen_with_the_note(self, tmp_path) -> None:
        request, monitor, shown, events, _ = make(
            tmp_path, ["c", "c"], results=[walked(), walked(ok=True, note="", unmeasured=())]
        )
        assert request.request() is True
        assert monitor.calls == 2
        assert f"NOT calibrated: {NOTE}" in shown[1][1]
        assert [e[1]["choice"] for e in events] == ["calibrated"]

    def test_the_ledger_does_not_offer_it_though_the_device_holds_it(self, tmp_path) -> None:
        # The device kept the fit, and a good calibration is on record
        # before it: the failed one is the newest, and is not offered.
        request, monitor, shown, events, ledger = make(
            tmp_path, ["c", "r", "escape"], results=[walked()], record=good_record()
        )
        monitor_calibrate = monitor.calibrate

        def calibrate() -> CalibrationResult:
            outcome = monitor_calibrate()
            monitor.device.holds = True
            ledger.append(
                ledger_entry(outcome, monitor.cfg, MONITOR, subject="s01", session=2, run_dir="run")
            )
            return outcome

        monitor.calibrate = calibrate
        assert request.request() is False
        assert "reuse the previous calibration" not in shown[-1][1]
        assert [e[1]["choice"] for e in events] == ["cancelled"]
        previous = previous_calibration(Device(holds=True), monitor.cfg, MONITOR, ledger, "s01")
        assert previous.reusable is False
        assert "did not report success" in previous.reason


class TestTheCalibrationPanels:
    def test_a_failed_walk_is_critical_and_says_why(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = walked()
        s.monitor.calibrate()
        data = s.panel("Calibration")["data"]
        assert data["value"] == "NOT calibrated" and data["status"] == "critical"
        assert data["note"] == NOTE

    def test_a_failed_walk_shows_the_eye_without_what_was_calibrated(self, session) -> None:
        from dataclasses import replace

        mode = "camera's left (both eyes calibrated)"
        s = session(validate_after_calibration=False)
        s.tracker.calibration = replace(walked(), eye=mode)
        s.monitor.calibrate()
        assert s.panel("Calibration")["data"]["secondary"].startswith("eye: camera's left · at ")
        # The record keeps the eye as the tracker gave it.
        assert s.monitor.calibration.eye == mode

    def test_a_calibrated_walk_keeps_the_mode_wording(self, session) -> None:
        from dataclasses import replace

        mode = "camera's left (both eyes calibrated)"
        s = session(validate_after_calibration=False)
        s.tracker.calibration = replace(walked(ok=True, note="", unmeasured=()), eye=mode)
        s.monitor.calibrate()
        assert s.panel("Calibration")["data"]["secondary"].startswith(f"eye: {mode} · at ")


class TestTheEyeStrip:
    @pytest.mark.parametrize("camera_names", [False, True])
    def test_a_pupil_without_a_reflection_is_not_tracked(self, camera_names) -> None:
        line = eye_status_text(True, True, camera_names=camera_names, reflections=(True, False))
        assert eye_stat(line) == {
            "label": "eyes",
            "value": "no reflection",
            "status": "critical",
        }
        assert eye_alert(line) == line

    def test_tracked_and_no_eye_are_what_they_were(self) -> None:
        both = eye_status_text(True, True, reflections=(True, True))
        assert eye_stat(both) == {"label": "eyes", "value": "both tracked"}
        assert eye_alert(both) is None
        none = eye_status_text(False, False, reflections=(False, False))
        assert eye_stat(none)["value"] == "none"


class SetupTracker(IrisTracker):
    """A camera tracker that can say what a TRACKPixx3 says of its set-up."""

    limits: dict[str, list[int]] = {"left": [0, 0, 0, 0], "right": [0, 0, 0, 0]}
    species: str | None = None

    def camera_frame(self) -> CameraFrame:
        return CameraFrame(
            self.pixels,
            t=self._clock.now(),
            eyes=(
                CameraEye("left", 1.0, 1.0, 1.0, reflection_x=1.5, reflection_y=0.5),
                CameraEye("right", 3.0, 1.0, 1.0),
            ),
            reflections_read=True,
        )

    def iris_suggestion(self) -> dict[str, Any]:
        return {
            **setup.iris_suggestion(self.species, 1, 600.0, held_px=self.iris),
            "held_px": self.iris,
        }

    def search_limits(self) -> dict[str, list[int]]:
        return self.limits


def trackpixx_session(tracker_cls: type = SetupTracker, subject_kind=None, **cfg: Any) -> Session:
    """A Session whose rig says its tracker is a TRACKPixx3."""
    from alhazen.session.eyetracker import EyeTrackerMonitor
    from support import SCREEN

    s = Session(tracker_cls)
    s.cfg = EyeTrackerConfig(backend="viewpixx", **cfg)
    s.tracker.species = s.cfg.species
    s.monitor = EyeTrackerMonitor(
        s.tracker,
        s.display,
        SCREEN,
        s.clock,
        s.cfg,
        poll_keys=lambda: [],
        subject_kind=subject_kind,
    )
    return s


class TestTheCameraPanelsSetUp:
    def test_the_reflection_marks_are_in_the_payload(self) -> None:
        data = trackpixx_session().panel("Camera", camera=True)["data"]
        assert data["marks_reflections"] is True
        left, right = data["eyes"]
        assert left["reflection"] == [1.5, 0.5]
        assert right["reflection"] is None

    def test_the_suggestion_is_beside_the_control(self) -> None:
        data = trackpixx_session().panel("Camera", camera=True)["data"]
        assert data["iris_suggestion"] == {
            "px": 157,
            "text": (
                "Suggested: 157 px (12 mm iris, 50 mm lens at 60 cm, as the device reports them)"
            ),
            "guidance": "Fit the circle to the outer edge of the iris, not the pupil.",
            "note": setup.iris_held_note(157, 90),
        }
        assert "under 70%" in data["iris_suggestion"]["note"]
        (control,) = [c for c in data["controls"] if c["setting"] == "iris_size_px"]
        assert (control["step"], control["coarse_step"]) == (2, 10)

    def test_the_note_follows_the_value_the_page_set(self) -> None:
        s = trackpixx_session()
        s.panel("Camera", camera=True)
        s.monitor.set_iris_size(156)
        assert s.panel("Camera", camera=True)["data"]["iris_suggestion"]["note"] is None

    def test_nhp_has_no_suggestion_and_says_why(self) -> None:
        data = trackpixx_session(species="nhp").panel("Camera", camera=True)["data"]
        assert data["iris_suggestion"]["px"] is None
        assert "species: nhp" in data["iris_suggestion"]["text"]
        assert "species_note" not in data

    def test_search_limits_are_said_only_when_set(self) -> None:
        s = trackpixx_session(camera_left_is="subject_left")
        assert "search_limits_note" not in s.panel("Camera", camera=True)["data"]
        s.tracker.limits = {"left": [10, 20, 300, 200], "right": [0, 0, 0, 0]}
        assert s.panel("Camera", camera=True)["data"]["search_limits_note"] == (
            "search limits set: left eye [10, 20, 300, 200]"
        )

    def test_search_limits_name_the_cameras_side_when_the_rig_does_not_say(self) -> None:
        s = trackpixx_session()
        s.tracker.limits = {"left": [10, 20, 300, 200], "right": [0, 0, 0, 0]}
        assert (
            "camera's left eye [10, 20, 300, 200]"
            in (s.panel("Camera", camera=True)["data"]["search_limits_note"])
        )
        # An eye with no rectangle set is not listed.
        assert "right" not in s.panel("Camera", camera=True)["data"]["search_limits_note"]

    @pytest.mark.parametrize(
        ("subject_kind", "advice"),
        [(None, "human, or nhp for a monkey"), ("monkey", "species: nhp for this monkey")],
    )
    def test_an_unset_species_is_noted(self, subject_kind, advice) -> None:
        data = trackpixx_session(subject_kind=subject_kind).panel("Camera", camera=True)["data"]
        assert data["species_note"] == setup.unset_species_notice(subject_kind)
        assert advice in data["species_note"]

    def test_another_tracker_has_none_of_it(self, session) -> None:
        data = session(CameraTracker).panel("Camera", camera=True)["data"]
        assert not {"species_note", "iris_suggestion", "search_limits_note"} & set(data)


class TestCheckRigSaysAnUnsetSpecies:
    def check(self, monkeypatch, tmp_path, **cfg):
        install_fake_pypixxlib(monkeypatch)
        rig = sim_rig(tmp_path, eyetracker=EyeTrackerConfig(backend="viewpixx", **cfg))
        return by_name(check_rig(rig))

    def test_a_line_that_is_not_a_failure(self, monkeypatch, tmp_path) -> None:
        line = self.check(monkeypatch, tmp_path)["eyetracker species"]
        assert line.ok is True
        assert line.detail == f"NOT SET: {setup.unset_species_notice()}"

    def test_no_line_when_it_is_set(self, monkeypatch, tmp_path) -> None:
        assert "eyetracker species" not in self.check(monkeypatch, tmp_path, species="human")

    def test_no_line_for_another_tracker(self, tmp_path) -> None:
        rig = sim_rig(tmp_path, eyetracker=EyeTrackerConfig(backend="mouse_sim"))
        assert "eyetracker species" not in by_name(check_rig(rig))
