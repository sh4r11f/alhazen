"""A TRACKPixx3 calibration says what the tracker measured.

A target whose required eye the device returned no raw vector for is not a
calibration point; the corneal reflection is read and shown; the walk starts
from a known device state; and the expected iris size has a suggestion.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import pytest
import test_devices_viewpixx as backend_tests
from test_devices_viewpixx import (
    AUTO_FIXATION_S,
    AUTO_SETTLE_S,
    START,
    STATUS_REFRESH_S,
    calibrating,
    connected,
)

from alhazen.config.models import EYETRACKER_IGNORED_FIELDS, VIEWPIXX_ONLY_FIELDS, EyeTrackerConfig
from alhazen.devices.eyetracker import trackpixx_setup as setup
from alhazen.devices.eyetracker import viewpixx
from alhazen.devices.eyetracker.viewpixx import (
    AUTO_RESAMPLE_LIMIT,
    PUPIL_EYE_ORDER,
    REFLECTION_EYE_ORDER,
    camera_eyes,
    eye_status_text,
    read_reflections,
    reflections_found,
    required_camera_eyes,
    unmeasured_eyes,
)
from alhazen.errors import TrackerError
from fake_sdk import FakeLibdpx, per_eye

fake_pypixxlib = backend_tests.fake_pypixxlib
fake_psychopy = backend_tests.fake_psychopy

LOG = "alhazen.devices.eyetracker.viewpixx"
PER_TARGET = math.ceil((AUTO_SETTLE_S + AUTO_FIXATION_S) / STATUS_REFRESH_S)
NAN, INF = float("nan"), float("inf")


def raw(left=None, right=None):
    """A per-target answer: each eye's raw vector, or the perfect one."""

    def answer(x, y):
        good = (x / 100.0 + 1.0, y / 100.0 + 1.0)
        return (*(right or good), *(left or good))

    return answer


# ----------------------------------------------------------------------
# A: which eyes a walk requires, and what an unmeasured one does
# ----------------------------------------------------------------------


class TestRequiredEyes:
    @pytest.mark.parametrize(
        ("eye", "monocular", "camera_left_is", "expected"),
        [
            ("left", False, None, ("left",)),
            ("right", False, None, ("right",)),
            ("average", False, None, ("left", "right")),
            ("left", True, None, ("left",)),
            ("right", True, None, ("right",)),
            ("left", False, "subject_left", ("left",)),
            ("right", False, "subject_left", ("right",)),
            ("average", False, "subject_left", ("left", "right")),
            ("left", True, "subject_left", ("left",)),
            ("left", False, "subject_right", ("right",)),
            ("right", False, "subject_right", ("left",)),
            ("average", False, "subject_right", ("left", "right")),
            ("left", True, "subject_right", ("right",)),
            ("right", True, "subject_right", ("left",)),
        ],
    )
    def test_the_truth_table(self, eye, monocular, camera_left_is, expected):
        assert required_camera_eyes(eye, monocular, camera_left_is) == expected

    def test_a_monocular_average_is_refused(self):
        with pytest.raises(TrackerError, match="monocular"):
            required_camera_eyes("average", True, None)

    def test_unmeasured_is_decided_per_required_eye(self):
        answer = per_eye(right=(1.0, 2.0), left=(0.0, 0.0))
        assert unmeasured_eyes(answer, ("left",)) == ("left",)
        assert unmeasured_eyes(answer, ("right",)) == ()
        assert unmeasured_eyes(answer, ("left", "right")) == ("left",)


class TestAnUnmeasuredTargetIsNotACalibrationPoint:
    @pytest.mark.parametrize("bad", [(0.0, 0.0), (NAN, 1.0), (1.0, INF)])
    def test_it_is_refused_and_sampled_again(self, fake_pypixxlib, fake_psychopy, bad, caplog):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        said: list[str] = []
        tracker.set_progress_hook(lambda stage, detail: said.append(detail))
        calls = {"n": 0}

        def answer(x, y):
            calls["n"] += 1
            # The second target's first sample has no left eye.
            return raw(left=bad)(x, y) if calls["n"] == 2 else raw()(x, y)

        fake_pypixxlib.libdpx.raw_at_target = answer
        fake_psychopy.keys.extend([START] + ["space"] * 6)
        with caplog.at_level(logging.WARNING, logger=LOG):
            result = tracker.calibrate()
        assert result.ok is True
        # Six samples for five targets: the refused one was taken again.
        assert len(fake_pypixxlib.calibration_points) == 6
        assert fake_pypixxlib.calibration_points[1][:2] == fake_pypixxlib.calibration_points[2][:2]
        line = (
            "target 2 of 5 not measured: the tracker had a pupil but returned no measurement "
            "for the camera's left eye (most often the corneal reflection)"
        )
        assert line in caplog.text
        assert any("target 2 of 5" in d and "not measured" in d for d in said)
        (eye,) = result.required_eyes
        assert (eye.eye, eye.n_measured, eye.unmeasured_targets) == ("left", 5, ())
        assert result.targets_verified is True

    def test_the_eye_is_named_as_the_subjects_when_the_rig_says(
        self, fake_pypixxlib, fake_psychopy, caplog
    ):
        tracker = calibrating(
            fake_pypixxlib,
            fake_psychopy,
            calibration_type="HV5",
            eye="right",
            camera_left_is="subject_right",
        )
        calls = {"n": 0}

        def answer(x, y):
            calls["n"] += 1
            # The subject's right eye is the camera's left.
            return raw(left=(0.0, 0.0))(x, y) if calls["n"] == 1 else raw()(x, y)

        fake_pypixxlib.libdpx.raw_at_target = answer
        fake_psychopy.keys.extend([START] + ["space"] * 6)
        with caplog.at_level(logging.WARNING, logger=LOG):
            result = tracker.calibrate()
        assert "no measurement for the right eye" in caplog.text
        assert "camera's" not in caplog.text
        assert result.required_eyes[0].eye == "right"

    def test_the_other_eye_unmeasured_is_accepted_and_recorded(self, fake_pypixxlib, fake_psychopy):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", eye="right")
        fake_pypixxlib.libdpx.raw_at_target = raw(left=(0.0, 0.0))
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert result.ok is True
        assert len(fake_pypixxlib.calibration_points) == 5
        assert [eye.eye for eye in result.required_eyes] == ["right"]
        assert all(t.left_px is None and t.right_px is not None for t in result.targets)

    def test_average_requires_both(self, fake_pypixxlib, fake_psychopy):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", eye="average")
        fake_pypixxlib.libdpx.raw_at_target = raw(right=(0.0, 0.0))
        fake_psychopy.keys.extend([START] + ["space"] * 3)
        result = tracker.calibrate()
        # Never past the first target; the window closed on it in the end.
        assert result.aborted and "target 1 of 5" in result.note
        assert [eye.eye for eye in result.required_eyes] == ["left", "right"]

    def test_auto_advance_gives_up_after_three_and_the_result_is_failed(
        self, fake_pypixxlib, fake_psychopy, caplog
    ):
        tracker = calibrating(
            fake_pypixxlib, fake_psychopy, calibration_type="HV5", calibration_advance="auto"
        )
        fake_pypixxlib.libdpx.raw_at_target = raw(left=(0.0, 0.0))
        fake_psychopy.keys.extend([START] + [None] * (10 * PER_TARGET))
        with caplog.at_level(logging.WARNING, logger=LOG):
            result = tracker.calibrate()
        assert AUTO_RESAMPLE_LIMIT == 3
        assert len(fake_pypixxlib.calibration_points) == 3
        assert result.ok is False and not result.aborted
        assert "target 1 of 5 was not measured for the camera's left eye in 3" in result.note
        assert "holds NO calibration" in result.note
        assert fake_pypixxlib.finished_calibration is False
        assert result.required_eyes[0].unmeasured_targets == (1,)

    def test_a_key_pressed_in_auto_does_not_count_toward_the_three(
        self, fake_pypixxlib, fake_psychopy
    ):
        tracker = calibrating(
            fake_pypixxlib, fake_psychopy, calibration_type="HV5", calibration_advance="auto"
        )
        fake_pypixxlib.libdpx.raw_at_target = raw(left=(0.0, 0.0))
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert len(fake_pypixxlib.calibration_points) == 5
        assert result.aborted  # still on target 1 when the window closed

    def test_a_walk_the_device_keeps_with_an_unmeasured_required_target_is_failed(
        self, fake_pypixxlib, fake_psychopy, monkeypatch
    ):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        fake_pypixxlib.libdpx.raw_at_target = lambda x, y: (
            raw(left=(0.0, 0.0))(x, y)
            if (x, y) != (0.0, 0.0) and x == 0.0 and y > 0
            else raw()(x, y)
        )
        # The rule on the result holds by itself: with the walk's own refusal
        # out of the way, the unmeasured target reaches the end of the walk.
        real = viewpixx.unmeasured_eyes
        monkeypatch.setattr(
            viewpixx,
            "unmeasured_eyes",
            lambda answer, required: (
                real(answer, required) if fake_pypixxlib.finished_calibration else ()
            ),
        )
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert tracker.calibration_state() is True  # the device holds it; nothing is cleared
        assert result.ok is False and not result.aborted
        assert "the camera's left eye was not measured at target 2 of 5" in result.note
        (eye,) = result.required_eyes
        assert (eye.n_measured, eye.unmeasured_targets) == (4, (2,))
        assert eye.worst_error_deg == pytest.approx(0.0, abs=1e-9)

    def test_without_the_raw_call_nothing_is_verified_and_ok_follows_the_device(
        self, fake_pypixxlib, fake_psychopy, monkeypatch
    ):
        monkeypatch.delattr(FakeLibdpx, "TPxGetEyePositionDuringCalib_returnsRaw")
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert result.ok is True
        assert result.targets_verified is False
        assert "the targets were NOT verified as measured" in result.note
        assert result.measurement_record()["targets_verified"] is False


class TestTheFitErrorLimit:
    def walk(self, fake_pypixxlib, fake_psychopy, **cfg):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", **cfg)
        # Once fitted, the left eye lands 100 px right of the third target.
        third = viewpixx.calibration_targets("HV5", tracker._screen, 0.6)[2]
        fake_pypixxlib.libdpx.raw_at_target = lambda x, y: (
            raw(left=((x + 100.0) / 100.0 + 1.0, y / 100.0 + 1.0))(x, y)
            if (x, y) == third
            else raw()(x, y)
        )
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        return tracker, tracker.calibrate()

    def test_unset_it_changes_nothing_but_the_record(self, fake_pypixxlib, fake_psychopy):
        tracker, result = self.walk(fake_pypixxlib, fake_psychopy)
        assert result.ok is True and result.max_fit_error_deg is None
        (eye,) = result.required_eyes
        assert eye.worst_target == 3
        assert eye.worst_error_deg == pytest.approx(tracker._screen.px2deg(100.0))
        assert eye.mean_error_deg == pytest.approx(tracker._screen.px2deg(100.0) / 5)

    def test_set_a_target_over_it_fails_the_calibration_and_is_named(
        self, fake_pypixxlib, fake_psychopy
    ):
        _, result = self.walk(fake_pypixxlib, fake_psychopy, calibration_max_fit_error_deg=1.0)
        assert result.ok is False and result.max_fit_error_deg == 1.0
        assert "the camera's left eye's fitted error at target 3 of 5" in result.note
        assert "over the 1° limit (calibration_max_fit_error_deg)" in result.note

    def test_set_and_met_the_calibration_passes(self, fake_pypixxlib, fake_psychopy):
        _, result = self.walk(fake_pypixxlib, fake_psychopy, calibration_max_fit_error_deg=10.0)
        assert result.ok is True

    def test_the_other_eye_over_it_never_fails(self, fake_pypixxlib, fake_psychopy):
        _, result = self.walk(
            fake_pypixxlib, fake_psychopy, calibration_max_fit_error_deg=1.0, eye="right"
        )
        assert result.ok is True

    @pytest.mark.parametrize(
        "name",
        ["calibration_max_fit_error_deg", "calibration_requires_reflection", "clear_search_limits"],
    )
    def test_the_new_fields_are_trackpixx_only_and_unset_by_default(self, name):
        assert name in VIEWPIXX_ONLY_FIELDS
        assert name in EYETRACKER_IGNORED_FIELDS["eyelink"]
        default = EyeTrackerConfig.model_fields[name].default
        assert default in (None, False)

    @pytest.mark.parametrize("value", [0, -1.0, NAN])
    def test_the_limit_is_a_positive_number(self, value):
        with pytest.raises(ValueError):
            EyeTrackerConfig(backend="viewpixx", calibration_max_fit_error_deg=value)


# ----------------------------------------------------------------------
# B: the corneal reflection
# ----------------------------------------------------------------------


class TestTheReflectionRead:
    def test_the_order_is_the_pupil_centres(self):
        assert REFLECTION_EYE_ORDER == PUPIL_EYE_ORDER == ("left", "right")

    def test_each_eye_gets_its_centre(self):
        libdpx = FakeLibdpx()
        libdpx.reflections = per_eye(right=(21.0, 13.0), left=(9.0, 11.0))
        assert read_reflections(libdpx) == {"left": (9.0, 11.0), "right": (21.0, 13.0)}
        assert reflections_found(libdpx) == (True, True)

    @pytest.mark.parametrize("none", [(0.0, 0.0), (NAN, 3.0), (3.0, INF)])
    def test_found_is_finite_and_not_the_origin(self, none):
        assert not setup.reflection_found(*none)
        assert setup.reflection_found(0.0, 4.0)
        libdpx = FakeLibdpx()
        libdpx.reflections = per_eye(right=none, left=(9.0, 11.0))
        assert reflections_found(libdpx) == (True, False)

    def test_a_library_without_the_call_reads_nothing(self, monkeypatch):
        monkeypatch.delattr(FakeLibdpx, "TPxGetCRCoordinatesInPixels")
        assert read_reflections(FakeLibdpx()) is None
        assert reflections_found(FakeLibdpx()) is None


class TestTheEyeLinesThreeStates:
    @pytest.mark.parametrize(("camera_names", "whose"), [(False, ""), (True, "camera's ")])
    def test_tracked_pupil_only_and_no_eye(self, camera_names, whose):
        def line(left, right, reflections, only=None):
            return eye_status_text(
                left, right, only, camera_names=camera_names, reflections=reflections
            )

        # The wording the line already had is kept.
        assert line(True, True, (True, True)) == "eyes: both tracked"
        assert line(True, False, (True, False)) == f"eyes: {whose}left only"
        assert line(False, False, (False, False)).startswith("NO EYE IN THE CAMERA IMAGE")
        assert line(True, True, None) == "eyes: both tracked"
        # A pupil without a reflection is said, per eye.
        assert line(True, True, (True, False)) == (
            f"eyes: {whose}left tracked, {whose}right pupil but no corneal reflection"
        )
        assert line(True, False, (False, False)) == (
            f"eyes: {whose}left pupil but no corneal reflection, {whose}right no eye"
        )
        assert line(True, True, (False, True), only="left") == (
            f"eye: {whose}left pupil but no corneal reflection (monocular)"
        )
        assert line(True, True, (True, False), only="left") == (
            f"eye: {whose}left tracked (monocular)"
        )

    def test_the_trackers_line_is_in_the_subjects_names(self, fake_pypixxlib):
        tracker = connected(camera_left_is="subject_right")
        # The camera's left eye, the subject's right, has no reflection.
        fake_pypixxlib.libdpx.reflections = per_eye(right=(21.0, 13.0), left=(0.0, 0.0))
        assert tracker.eye_status() == ("eyes: left tracked, right pupil but no corneal reflection")

    def test_without_the_call_the_line_is_about_pupils_and_says_so_once(
        self, fake_pypixxlib, monkeypatch, caplog
    ):
        monkeypatch.delattr(FakeLibdpx, "TPxGetCRCoordinatesInPixels")
        tracker = connected()
        with caplog.at_level(logging.INFO, logger=LOG):
            assert tracker.eye_status() == "eyes: both tracked"
            assert tracker.eye_status() == "eyes: both tracked"
        assert caplog.text.count("has no TPxGetCRCoordinatesInPixels") == 1


class TestTheCameraPayload:
    def test_each_eye_carries_its_reflection_scaled_like_the_circle(self):
        libdpx = FakeLibdpx()
        eyes, _ = camera_eyes(libdpx, 24, 32, 2)
        by_eye = {eye.eye: eye for eye in eyes}
        assert (by_eye["left"].reflection_x, by_eye["left"].reflection_y) == (4.5, 5.5)
        assert (by_eye["right"].reflection_x, by_eye["right"].reflection_y) == (10.5, 6.5)

    def test_an_eye_without_one_carries_none(self):
        libdpx = FakeLibdpx()
        libdpx.reflections = per_eye(right=(0.0, 0.0), left=(9.0, 11.0))
        eyes, _ = camera_eyes(libdpx, 24, 32, 1, "subject_right")
        by_eye = {eye.eye: eye for eye in eyes}
        # The camera's right eye is the subject's left.
        assert by_eye["left"].reflection_x is None
        assert by_eye["right"].reflection_x == 9.0

    def test_the_frame_says_whether_reflections_were_read(self, fake_pypixxlib, monkeypatch):
        from alhazen.session.eyetracker import eye_markers

        frame = connected().camera_frame()
        assert frame.reflections_read is True
        assert eye_markers(frame)[0]["reflection"] == [9.0, 11.0]
        monkeypatch.delattr(FakeLibdpx, "TPxGetCRCoordinatesInPixels")
        frame = connected().camera_frame()
        assert frame.reflections_read is False
        assert "reflection" not in eye_markers(frame)[0]


class TestTheReflectionGate:
    def walk(self, fake_pypixxlib, fake_psychopy, **cfg):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", **cfg)
        # No reflection for the camera's left eye, the one the session reads.
        fake_pypixxlib.libdpx.reflections = per_eye(right=(21.0, 13.0), left=(0.0, 0.0))
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        return tracker.calibrate()

    def test_off_a_target_is_accepted_and_the_reflection_recorded(
        self, fake_pypixxlib, fake_psychopy
    ):
        result = self.walk(fake_pypixxlib, fake_psychopy)
        assert result.ok is True
        assert result.required_eyes[0].reflection_at_accept == (False,) * 5

    def test_on_a_required_eye_without_one_refuses_the_accept(
        self, fake_pypixxlib, fake_psychopy, caplog
    ):
        with caplog.at_level(logging.WARNING, logger=LOG):
            result = self.walk(fake_pypixxlib, fake_psychopy, calibration_requires_reflection=True)
        assert fake_pypixxlib.calibration_points == []
        assert result.aborted
        assert "not accepted: no corneal reflection for the camera's left eye" in caplog.text

    def test_on_the_other_eye_without_one_does_not(self, fake_pypixxlib, fake_psychopy):
        result = self.walk(
            fake_pypixxlib, fake_psychopy, calibration_requires_reflection=True, eye="right"
        )
        assert result.ok is True
        assert result.required_eyes[0].reflection_at_accept == (True,) * 5

    def test_on_a_library_without_the_call_gates_nothing(
        self, fake_pypixxlib, fake_psychopy, monkeypatch
    ):
        monkeypatch.delattr(FakeLibdpx, "TPxGetCRCoordinatesInPixels")
        result = self.walk(fake_pypixxlib, fake_psychopy, calibration_requires_reflection=True)
        assert result.ok is True
        assert result.required_eyes[0].reflection_at_accept == (None,) * 5


# ----------------------------------------------------------------------
# C: the device state a walk starts from
# ----------------------------------------------------------------------


class TestTheWalkStartsFromAKnownState:
    CLEARS = (
        "TPxClearDeviceCalibration",
        "TPxPpSizeCalibrationClear",
        "TPxClearSearchLimits",
        "DPxWriteRegCache",
    )

    def calls(self, fake_pypixxlib):
        return [name for name in fake_pypixxlib.libdpx.call_log if name in self.CLEARS]

    def test_the_order_is_calibration_pupil_size_register_write(
        self, fake_pypixxlib, fake_psychopy
    ):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        fake_pypixxlib.libdpx.pupil_size_calibrated = True
        fake_pypixxlib.libdpx.call_log.clear()
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert self.calls(fake_pypixxlib)[:3] == [
            "TPxClearDeviceCalibration",
            "TPxPpSizeCalibrationClear",
            "DPxWriteRegCache",
        ]
        assert fake_pypixxlib.libdpx.pupil_size_calibrated is False
        assert result.device_state["pupil_size_calibration"] == "cleared"
        assert result.device_state["search_limits_cleared"] is False
        # The recorded baseline (tests/unit/test_contracts.py) is these keys.
        baseline = json.loads(
            (Path(__file__).parents[1] / "fixtures/contracts.json").read_text(encoding="utf-8")
        )
        assert set(result.device_state) == set(baseline["calibration_device_state_fields"])

    def test_an_abort_at_the_guide_clears_nothing(self, fake_pypixxlib, fake_psychopy):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        fake_pypixxlib.libdpx.call_log.clear()
        fake_psychopy.keys.extend(["escape"])
        result = tracker.calibrate()
        assert self.calls(fake_pypixxlib) == []
        assert result.device_state is None and result.measurement_record() == {}

    def test_a_missing_pupil_size_clear_is_warned_of_and_recorded(
        self, fake_pypixxlib, fake_psychopy, monkeypatch, caplog
    ):
        monkeypatch.delattr(FakeLibdpx, "TPxPpSizeCalibrationClear")
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        with caplog.at_level(logging.WARNING, logger=LOG):
            result = tracker.calibrate()
        assert result.ok is True
        assert "has no TPxPpSizeCalibrationClear" in caplog.text
        assert result.device_state["pupil_size_calibration"] == "call missing"

    def test_a_fault_on_the_clear_is_raised(self, fake_pypixxlib, fake_psychopy):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        fake_pypixxlib.libdpx.fault_on["TPxPpSizeCalibrationClear"] = "DPX_ERR_USB"
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        with pytest.raises(TrackerError, match="pupil-size"):
            tracker.calibrate()

    def test_configure_warns_of_a_pupil_size_calibration_from_before(self, fake_pypixxlib, caplog):
        fake_pypixxlib.libdpx.pupil_size_calibrated = True
        with caplog.at_level(logging.WARNING, logger=LOG):
            tracker = connected()
        assert "holds a PUPIL-SIZE calibration from BEFORE this session" in caplog.text
        settings = tracker.reported_settings()
        assert settings.values["pupil_size_calibrated"] is True
        assert settings.read_by["pupil_size_calibrated"] == "TPxIsPpSizeCalibrated"

    def test_configure_says_nothing_of_one_the_device_does_not_hold(self, fake_pypixxlib, caplog):
        with caplog.at_level(logging.WARNING, logger=LOG):
            tracker = connected()
        assert "PUPIL-SIZE" not in caplog.text
        assert tracker.reported_settings().values["pupil_size_calibrated"] is False

    def test_a_library_that_cannot_say_lists_it_as_not_reported(self, fake_pypixxlib, monkeypatch):
        monkeypatch.delattr(FakeLibdpx, "TPxIsPpSizeCalibrated")
        settings = connected().reported_settings()
        assert "pupil_size_calibrated" not in settings.values
        assert "TPxIsPpSizeCalibrated" in settings.not_reported["pupil_size_calibrated"]

    def test_search_limits_are_kept_logged_and_recorded(
        self, fake_pypixxlib, fake_psychopy, caplog
    ):
        fake_pypixxlib.libdpx.search_limits = ([10, 20, 300, 200], [400, 20, 700, 200])
        with caplog.at_level(logging.INFO, logger=LOG):
            tracker = calibrating(
                fake_pypixxlib,
                fake_psychopy,
                calibration_type="HV5",
                camera_left_is="subject_right",
            )
            fake_psychopy.keys.extend([START] + ["space"] * 5)
            result = tracker.calibrate()
        assert "search limits are set on the device before this session" in caplog.text
        assert "search limits are set at the start of this calibration" in caplog.text
        assert fake_pypixxlib.libdpx.search_limit_clears == 0
        # The camera's left rectangle is the subject's right eye's.
        assert result.device_state["search_limits"] == {
            "right": [10, 20, 300, 200],
            "left": [400, 20, 700, 200],
        }
        assert tracker.search_limits() == result.device_state["search_limits"]

    def test_unset_search_limits_are_not_logged(self, fake_pypixxlib, caplog):
        with caplog.at_level(logging.INFO, logger=LOG):
            connected()
        assert "search limits" not in caplog.text

    def test_the_rig_field_clears_them_at_the_start_of_a_walk(self, fake_pypixxlib, fake_psychopy):
        fake_pypixxlib.libdpx.search_limits = ([10, 20, 300, 200], [400, 20, 700, 200])
        tracker = calibrating(
            fake_pypixxlib, fake_psychopy, calibration_type="HV5", clear_search_limits=True
        )
        fake_pypixxlib.libdpx.call_log.clear()
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert self.calls(fake_pypixxlib)[:4] == list(self.CLEARS)
        assert result.device_state["search_limits_cleared"] is True
        assert not setup.search_limits_set(result.device_state["search_limits"])


# ----------------------------------------------------------------------
# D: an unset species
# ----------------------------------------------------------------------


class TestAnUnsetSpeciesIsSaid:
    def test_the_notice_names_the_value_for_a_declared_subject(self):
        assert "set eyetracker.species: human for this human" in setup.unset_species_notice("human")
        assert "set eyetracker.species: nhp for this monkey" in setup.unset_species_notice("monkey")
        generic = setup.unset_species_notice()
        assert "human, or nhp for a monkey" in generic
        assert "cannot be read back" in generic

    def test_one_warning_at_set_up(self, fake_pypixxlib, caplog):
        with caplog.at_level(logging.WARNING, logger=LOG):
            connected()
        assert caplog.text.count("eyetracker.species is not set") == 1

    def test_no_warning_when_the_rig_names_it(self, fake_pypixxlib, caplog):
        with caplog.at_level(logging.WARNING, logger=LOG):
            connected(species="human")
        assert "eyetracker.species is not set" not in caplog.text


# ----------------------------------------------------------------------
# E: the suggested iris size
# ----------------------------------------------------------------------


class TestTheSuggestedIrisSize:
    # 12 * 1280 / (a * distance_mm + b), truncated, worked by hand:
    #   25 mm at 600 mm: 15360 / 209.485   = 73.32
    #   25 mm at 900 mm: 15360 / 309.910   = 49.56
    #   50 mm at 600 mm: 15360 / 97.4202   = 157.67
    #   50 mm at 900 mm: 15360 / 147.4032  = 104.20
    #   75 mm at 600 mm: 15360 / 62.7685   = 244.71
    #   75 mm at 900 mm: 15360 / 96.2995   = 159.50
    @pytest.mark.parametrize(
        ("lens", "distance_mm", "expected"),
        [(0, 600, 73), (0, 900, 49), (1, 600, 157), (1, 900, 104), (2, 600, 244), (2, 900, 159)],
    )
    def test_each_lens_type_at_two_distances(self, lens, distance_mm, expected):
        assert setup.suggested_iris_size(lens, distance_mm) == expected

    @pytest.mark.parametrize(
        ("lens", "distance_mm"), [(3, 600), (1, 0), (1, 10), (0, 60), (1, NAN)]
    )
    def test_no_size_where_the_formulas_give_none_in_the_image(self, lens, distance_mm):
        assert setup.suggested_iris_size(lens, distance_mm) is None

    def test_the_density_value_is_twelve_millimetres(self):
        assert setup.iris_size_from_density(13.2) == 158
        assert setup.iris_size_from_density(0.0) is None

    def test_the_text_names_the_lens_and_distance(self):
        said = setup.iris_suggestion("human", 1, 600.0, 13.2, held_px=150)
        assert said["px"] == 157
        assert said["text"] == (
            "Suggested: 157 px (12 mm iris, 50 mm lens at 60 cm, as the device reports them)"
        )
        assert said["note"] is None
        assert said["guidance"] == "Fit the circle to the outer edge of the iris, not the pupil."

    def test_a_ten_percent_disagreement_shows_both(self):
        # 12 * 14.5 = 174, 10.8 percent over 157; 12 * 14.3 = 171, 8.9 percent.
        apart = setup.iris_suggestion(None, 1, 600.0, 14.5)
        assert "the device's pixel density gives 174 px" in apart["text"]
        assert "differ by more than 10%" in apart["text"]
        assert "pixel density" not in setup.iris_suggestion(None, 1, 600.0, 14.3)["text"]

    @pytest.mark.parametrize(
        ("held", "note"),
        [(109, "under 70%"), (110, None), (204, None), (205, "over 130%")],
    )
    def test_a_held_value_far_from_it_gets_a_quiet_note(self, held, note):
        said = setup.iris_held_note(157, held)
        assert (said is None) if note is None else (note in said)

    def test_no_suggestion_for_nhp_and_why(self):
        said = setup.iris_suggestion("nhp", 1, 600.0, 13.2, held_px=90)
        assert said["px"] is None and said["note"] is None
        assert "12 mm human iris" in said["text"] and "species: nhp" in said["text"]

    def test_the_tracker_reads_the_device_and_configure_logs_it(self, fake_pypixxlib, caplog):
        fake_pypixxlib.libdpx.pixel_density = 13.2
        with caplog.at_level(logging.INFO, logger=LOG):
            tracker = connected()
        said = tracker.iris_suggestion()
        assert (said["px"], said["held_px"]) == (157, 90)
        assert "under 70%" in said["note"]
        assert "the device holds 90 px. Suggested: 157 px" in caplog.text
        assert "outer edge of the iris" in caplog.text

    def test_nothing_is_written_to_the_device(self, fake_pypixxlib):
        tracker = connected()
        tracker.iris_suggestion()
        assert fake_pypixxlib.libdpx.iris_size == 90


class TestAnAdvisoryReadNeverFails:
    """The reads that only inform (the camera set-up at configure(), the
    corneal reflection with each look) are a record, never a failure: a
    vendor call that raises is logged once and read as None."""

    @staticmethod
    def raising(libdpx, call):
        def fail(*_args):
            libdpx.error = "DPX_ERR_USB_REQ_FAILED"
            raise RuntimeError(f"{call} broke")

        setattr(libdpx, call, fail)

    @pytest.mark.parametrize(
        "call",
        [
            "TPxGetPixelDensity",
            "TPxGetLens",
            "TPxGetDistance",
            "TPxIsPpSizeCalibrated",
            "TPxGetSearchLimits",
            "TPxGetCRCoordinatesInPixels",
        ],
    )
    def test_configure_carries_on_past_a_call_that_raises(self, fake_pypixxlib, caplog, call):
        self.raising(fake_pypixxlib.libdpx, call)
        with caplog.at_level(logging.WARNING, logger=LOG):
            tracker = connected()
            tracker.iris_suggestion()
            tracker.search_limits()
            tracker.eye_status()
            tracker.eye_status()
        assert caplog.text.count(f"{call} failed (") == 1
        assert f"{call} broke" in caplog.text
        # The fault is cleared: the next device call does not inherit it.
        assert fake_pypixxlib.libdpx.error == "DPX_SUCCESS"

    def test_a_raising_lens_or_distance_gives_no_suggestion(self, fake_pypixxlib):
        self.raising(fake_pypixxlib.libdpx, "TPxGetLens")
        said = connected().iris_suggestion()
        assert said["px"] is None and said["held_px"] == 90

    def test_a_raising_density_keeps_the_formulas_suggestion(self, fake_pypixxlib):
        self.raising(fake_pypixxlib.libdpx, "TPxGetPixelDensity")
        said = connected().iris_suggestion()
        assert (said["px"], said["density_px"]) == (157, None)

    @pytest.mark.parametrize("answer", [([1, 2, 3, 4],), 7, ([1, 2, 3, 4], ["a"] * 4), None])
    def test_search_limits_of_an_unexpected_shape_are_not_read(
        self, fake_pypixxlib, caplog, answer
    ):
        fake_pypixxlib.libdpx.TPxGetSearchLimits = lambda: answer
        with caplog.at_level(logging.WARNING, logger=LOG):
            tracker = connected()
        assert tracker.search_limits() is None
        assert caplog.text.count("TPxGetSearchLimits failed (") == 1

    def test_a_walk_goes_on_when_the_search_limits_and_pupil_size_reads_raise(
        self, fake_pypixxlib, fake_psychopy
    ):
        self.raising(fake_pypixxlib.libdpx, "TPxGetSearchLimits")
        self.raising(fake_pypixxlib.libdpx, "TPxIsPpSizeCalibrated")
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert result.ok is True
        assert result.device_state["search_limits"] is None

    def test_a_raising_reflection_read_reads_as_not_read_once(
        self, fake_pypixxlib, fake_psychopy, caplog
    ):
        self.raising(fake_pypixxlib.libdpx, "TPxGetCRCoordinatesInPixels")
        with caplog.at_level(logging.INFO, logger=LOG):
            tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
            # The eye line is today's: a fitted pupil is "tracked".
            assert "tracked" in tracker.eye_status()
            frame = tracker.camera_frame()
            fake_psychopy.keys.extend([START] + ["space"] * 5)
            result = tracker.calibrate()
        # The image and its iris circles are still sent, without the marks.
        assert frame.reflections_read is False
        assert [eye.reflection_x for eye in frame.eyes] == [None, None]
        assert result.ok is True
        assert all(
            flag is None for eye in result.required_eyes for flag in eye.reflection_at_accept
        )
        assert caplog.text.count("TPxGetCRCoordinatesInPixels failed (") == 1
        # Not the line for a library without the call.
        assert "has no TPxGetCRCoordinatesInPixels" not in caplog.text

    def test_a_raising_reflection_read_does_not_gate_acceptance(
        self, fake_pypixxlib, fake_psychopy
    ):
        self.raising(fake_pypixxlib.libdpx, "TPxGetCRCoordinatesInPixels")
        tracker = calibrating(
            fake_pypixxlib,
            fake_psychopy,
            calibration_type="HV5",
            calibration_requires_reflection=True,
        )
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        assert tracker.calibrate().ok is True

    def test_only_the_eyes_whose_search_limit_is_set_are_listed(self, fake_pypixxlib, caplog):
        fake_pypixxlib.libdpx.search_limits = ([10, 20, 300, 200], [0, 0, 0, 0])
        with caplog.at_level(logging.INFO, logger=LOG):
            tracker = connected()
        assert "camera's left eye [10, 20, 300, 200]." in caplog.text
        assert "[0, 0, 0, 0]" not in caplog.text
        assert setup.search_limits_in_use(tracker.search_limits()) == {"left": [10, 20, 300, 200]}
        assert setup.search_limits_in_use(None) == {}


# ---------------------------------------------------------------------------
# The eye line reads a register cache it refreshed itself
# ---------------------------------------------------------------------------


@pytest.fixture
def latching(fake_pypixxlib, monkeypatch):
    """The fake device with a register cache like the real one's: what the
    eye reads answer is what the device held at the last DPxUpdateRegCache,
    not what it holds now."""
    libdpx = fake_pypixxlib.libdpx
    latched = {"pupils": list(libdpx.pupils), "reflections": list(libdpx.reflections)}
    refresh = FakeLibdpx.DPxUpdateRegCache
    pupil_size = FakeLibdpx.TPxGetPupilSize
    reflections = FakeLibdpx.TPxGetCRCoordinatesInPixels

    def update(self) -> None:
        refresh(self)
        latched["pupils"], latched["reflections"] = list(self.pupils), list(self.reflections)

    def answer_from_cache(read, name):
        def cached(self):
            held = getattr(self, name)
            setattr(self, name, latched[name])
            try:
                return read(self)
            finally:
                setattr(self, name, held)

        return cached

    monkeypatch.setattr(FakeLibdpx, "DPxUpdateRegCache", update)
    monkeypatch.setattr(FakeLibdpx, "TPxGetPupilSize", answer_from_cache(pupil_size, "pupils"))
    monkeypatch.setattr(
        FakeLibdpx,
        "TPxGetCRCoordinatesInPixels",
        answer_from_cache(reflections, "reflections"),
    )
    return libdpx


class TestTheEyeLineIsFreshOnItsOwn:
    def test_it_follows_the_pupil_with_the_camera_stream_off(self, latching):
        # No camera frame is read here, and no gaze: the only refresh of the
        # register cache is the eye look's own.
        tracker = connected()
        both = tracker.eye_status()
        assert both == "eyes: both tracked"
        latching.pupils = per_eye(right=(3.0, 2.0), left=(0.0, 0.0))
        one = tracker.eye_status()
        assert one != both and "camera's right" in one
        latching.pupils = per_eye(right=(3.0, 2.0), left=(3.0, 2.0))
        assert tracker.eye_status() == both

    def test_it_follows_the_reflection_too(self, latching):
        tracker = connected(camera_left_is="subject_right")
        assert tracker.eye_status() == "eyes: both tracked"
        latching.reflections = per_eye(right=(21.0, 13.0), left=(0.0, 0.0))
        assert tracker.eye_status() == ("eyes: left tracked, right pupil but no corneal reflection")

    def test_one_refresh_per_look(self, latching):
        tracker = connected()
        before = latching.cache_updates
        tracker.eye_status()
        assert latching.cache_updates == before + 1

    def test_at_most_one_refresh_per_screen_refresh(self, latching, fake_psychopy):
        tracker = calibrating(latching, fake_psychopy)
        tracker._display.window.monitorFramePeriod = 1.0 / 60.0
        before = latching.cache_updates
        tracker._eye_look()
        tracker._eye_look()
        assert latching.cache_updates == before + 1
        # A frame later the next look refreshes again.
        tracker._clock.advance(1.0 / 60.0)
        tracker._eye_look()
        assert latching.cache_updates == before + 2

    def test_a_walk_refreshes_once_per_pass_of_its_loop(self, latching, fake_psychopy):
        # The fixation check's raw read comes after the eye look in the same
        # pass and reads the cache that look refreshed.
        tracker = calibrating(latching, fake_psychopy, calibration_fixation_check=True)
        tracker._display.window.monitorFramePeriod = 1.0 / 60.0
        looks = []
        look = tracker._eye_look

        def counted():
            before = latching.cache_updates
            answer = look()
            looks.append(latching.cache_updates - before)
            return answer

        tracker._eye_look = counted
        raw_reads = []
        vectors = tracker._raw_eye_vectors

        def raw(*, refresh=True):
            before = latching.cache_updates
            answer = vectors(refresh=refresh)
            raw_reads.append(latching.cache_updates - before)
            return answer

        tracker._raw_eye_vectors = raw
        fake_psychopy.keys.extend([START] + [None] * 6 + ["escape"])
        tracker.calibrate()
        assert looks and set(looks) <= {0, 1}
        assert raw_reads and set(raw_reads) == {0}


# ---------------------------------------------------------------------------
# Both eyes' results after a calibration
# ---------------------------------------------------------------------------


class TestBothEyesAreRecorded:
    def walk(self, fake_pypixxlib, fake_psychopy, **cfg):
        """An HV5 walk in which the camera's left eye lands 100 px off the
        third target once fitted, and has no reflection throughout."""
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", **cfg)
        third = viewpixx.calibration_targets("HV5", tracker._screen, 0.6)[2]
        fake_pypixxlib.libdpx.raw_at_target = lambda x, y: (
            raw(left=((x + 100.0) / 100.0 + 1.0, y / 100.0 + 1.0))(x, y)
            if (x, y) == third
            else raw()(x, y)
        )
        fake_pypixxlib.libdpx.reflections = per_eye(right=(21.0, 13.0), left=(0.0, 0.0))
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        return tracker, tracker.calibrate()

    def test_the_eye_the_session_does_not_read_has_a_record_too(
        self, fake_pypixxlib, fake_psychopy
    ):
        tracker, result = self.walk(fake_pypixxlib, fake_psychopy, eye="right")
        (read,), (other,) = result.required_eyes, result.other_eyes
        assert (read.eye, read.required) == ("right", True)
        assert (other.eye, other.required) == ("left", False)
        assert type(other) is type(read)
        assert other.n_measured == read.n_measured == 5
        assert other.worst_target == 3
        assert other.worst_error_deg == pytest.approx(tracker._screen.px2deg(100.0))
        assert other.mean_error_deg == pytest.approx(tracker._screen.px2deg(100.0) / 5)
        assert read.mean_error_deg == pytest.approx(0.0, abs=1e-9)
        assert [eye.eye for eye in result.calibrated_eyes] == ["left", "right"]

    def test_the_looks_are_the_walks_own(self, fake_pypixxlib, fake_psychopy):
        _, result = self.walk(fake_pypixxlib, fake_psychopy, eye="right")
        (read,), (other,) = result.required_eyes, result.other_eyes
        assert read.n_looks == other.n_looks > 0
        assert read.pupil_fraction == other.pupil_fraction == 1.0
        # The camera's left eye never had a reflection.
        assert (read.reflection_fraction, other.reflection_fraction) == (1.0, 0.0)

    def test_a_missing_pupil_is_counted_from_the_looks_with_no_new_read(
        self, fake_pypixxlib, fake_psychopy
    ):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", eye="right")
        libdpx = fake_pypixxlib.libdpx
        looks = []
        look = tracker._eye_look

        def alternating():
            # The camera's left pupil is there in every other look.
            libdpx.pupils = per_eye(
                right=(3.0, 2.0), left=(3.0, 2.0) if len(looks) % 2 else (0.0, 0.0)
            )
            looks.append(libdpx.cache_updates)
            return look()

        tracker._eye_look = alternating
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        (other,) = result.other_eyes
        # The walk's looks, not the guide's before it; no read beyond them.
        assert 0 < other.n_looks <= len(looks)
        assert 0.0 < other.pupil_fraction < 1.0
        assert other.pupil_fraction * other.n_looks == pytest.approx(
            round(other.pupil_fraction * other.n_looks)
        )
        assert result.required_eyes[0].pupil_fraction == 1.0

    def test_under_subject_names_each_record_is_the_subjects_eye(
        self, fake_pypixxlib, fake_psychopy
    ):
        # The camera's left eye is the subject's right: the session reads the
        # subject's left, the camera's right, which fitted cleanly.
        _, result = self.walk(
            fake_pypixxlib, fake_psychopy, eye="left", camera_left_is="subject_right"
        )
        (read,), (other,) = result.required_eyes, result.other_eyes
        assert (read.eye, other.eye) == ("left", "right")
        assert other.worst_target == 3 and other.reflection_fraction == 0.0
        assert read.reflection_fraction == 1.0
        assert result.eye_naming == "subject"

    def test_a_monocular_rig_has_the_one_eye(self, fake_pypixxlib, fake_psychopy):
        _, result = self.walk(fake_pypixxlib, fake_psychopy, eye="right", monocular=True)
        assert [eye.eye for eye in result.required_eyes] == ["right"]
        assert result.other_eyes == ()
        assert result.better_other_eye() is None

    def test_a_rig_that_requires_both_has_no_other_eye(self, fake_pypixxlib, fake_psychopy):
        _, result = self.walk(fake_pypixxlib, fake_psychopy, eye="average")
        assert sorted(eye.eye for eye in result.required_eyes) == ["left", "right"]
        assert all(eye.required for eye in result.required_eyes)
        assert result.other_eyes == ()

    def test_the_better_other_eye_never_changes_ok(self, fake_pypixxlib, fake_psychopy):
        # The session reads the camera's left eye, the worse one.
        _, result = self.walk(fake_pypixxlib, fake_psychopy, eye="left")
        better = result.better_other_eye()
        assert better is not None and better.eye == "right"
        assert result.ok is True
        _, same = self.walk(fake_pypixxlib, fake_psychopy, eye="right")
        assert same.better_other_eye() is None and same.ok is True

    def test_the_record_carries_both(self, fake_pypixxlib, fake_psychopy):
        _, result = self.walk(fake_pypixxlib, fake_psychopy, eye="right")
        record = result.measurement_record()
        assert [eye["eye"] for eye in record["required_eyes"]] == ["right"]
        assert [eye["eye"] for eye in record["other_eyes"]] == ["left"]
        assert record["other_eyes"][0]["required"] is False
        assert record["other_eyes"][0].keys() == record["required_eyes"][0].keys()
