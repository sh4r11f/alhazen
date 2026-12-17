"""The operator's target map: what a validation and a calibration say of each
target (session/eyetracker.py), and what a walk in progress says of the
targets it is on (session/procedure_control.py). Nothing is invented: a
target with no gaze is missing, a result with no targets has no map, and a
tracker that lays out its own has no positions.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_session_eyetracker import SCREEN

from alhazen.devices.eyetracker.eye_naming import CAMERA_NAMING
from alhazen.devices.eyetracker.procedures import TargetError, ValidationResult
from alhazen.devices.eyetracker.protocol import CalibrationResult, CalibrationTarget
from alhazen.live_monitor import runtime
from alhazen.session.eyetracker import calibration_target_map, validation_target_map
from alhazen.session.operator_commands import OperatorCommands
from alhazen.session.procedure_control import ProcedureControl
from alhazen.testing import FakeClock


def deg(px: float) -> float:
    return px / 40.0


def measured(x: float, y: float, dx: float, dy: float, error: float) -> TargetError:
    return TargetError((x, y), (x + dx, y + dy), error, 12)


def missed(x: float, y: float, reason: str = "no gaze") -> TargetError:
    return TargetError((x, y), None, None, 0, reason=reason)


def validation(targets: list[TargetError], **more: Any) -> ValidationResult:
    return ValidationResult(tuple(targets), threshold_deg=0.5, t=10.0, **more)


class TestValidationMap:
    def test_each_target_is_where_it_was_with_its_offset_right_and_up_positive(self) -> None:
        result = validation(
            [measured(-400, 200, 8, -4, 0.22), measured(0, 0, -4, 0, 0.1)], target_set="HV9"
        )
        out = validation_target_map(result, deg, eye="right")
        assert out is not None
        assert out["kind"] == "validation" and out["layout"] == "HV9" and out["unit"] == "deg"
        (eye,) = out["eyes"]
        assert eye["label"] == "Right eye"
        first, second = eye["targets"]
        assert first["n"] == 1 and first["at"] == [-10.0, 5.0]
        assert first["offset"] == pytest.approx([0.2, -0.1])
        assert first["state"] == "collected" and first["error_deg"] == 0.22
        assert second["offset"] == pytest.approx([-0.1, 0.0])

    def test_a_missed_target_is_missing_with_no_gaze_and_keeps_its_reason(self) -> None:
        out = validation_target_map(
            validation([measured(0, 0, 4, 0, 0.1), missed(400, 0, "stream stalled")]), deg
        )
        assert out is not None
        target = out["eyes"][0]["targets"][1]
        assert target["state"] == "missing"
        assert target["gaze"] is None and target["offset"] is None and target["error_deg"] is None
        assert target["reason"] == "stream stalled"

    def test_mean_and_worst_are_of_the_measured_targets_and_name_the_worst(self) -> None:
        out = validation_target_map(
            validation([measured(0, 0, 4, 0, 0.1), missed(1, 1), measured(9, 9, 0, 12, 0.3)]), deg
        )
        assert out is not None
        eye = out["eyes"][0]
        assert eye["mean_deg"] == pytest.approx(0.2)
        assert eye["worst_deg"] == 0.3 and eye["worst_target"] == 3
        assert eye["label"] == "Gaze"

    def test_a_target_over_the_worst_limit_is_rejected_by_the_results_own_limits(self) -> None:
        result = validation(
            [measured(0, 0, 4, 0, 0.6), measured(9, 9, 0, 40, 1.2)], worst_threshold_deg=1.0
        )
        out = validation_target_map(result, deg)
        assert out is not None
        assert [t["state"] for t in out["eyes"][0]["targets"]] == ["collected", "rejected"]
        assert out["limits"] == {"mean_deg": 0.5, "worst_deg": 1.0}

    def test_nothing_measured_has_no_mean_or_worst_and_no_targets_has_no_map(self) -> None:
        out = validation_target_map(validation([missed(0, 0)]), deg)
        assert out is not None
        eye = out["eyes"][0]
        assert eye["mean_deg"] is None and eye["worst_deg"] is None and eye["worst_target"] is None
        assert validation_target_map(validation([]), deg) is None

    def test_a_non_grid_layout_keeps_its_own_positions(self) -> None:
        spots = [(0, 0), (-333, 111), (57, -260), (410, 95), (-120, -40)]
        out = validation_target_map(validation([measured(x, y, 2, 2, 0.07) for x, y in spots]), deg)
        assert out is not None
        assert [t["at"] for t in out["eyes"][0]["targets"]] == [[deg(x), deg(y)] for x, y in spots]


def calibration(targets: list[CalibrationTarget], **more: Any) -> CalibrationResult:
    return CalibrationResult(
        ok=True,
        layout="HV5",
        n_targets=len(targets),
        eye="both",
        advance="manual",
        t=5.0,
        targets=tuple(targets),
        **more,
    )


class TestCalibrationMap:
    def test_both_eyes_are_two_maps_left_before_right_each_with_its_own_fit(self) -> None:
        out = calibration_target_map(
            calibration(
                [
                    CalibrationTarget((0, 0), (4, 0), (0, -8), 0.1, 0.2),
                    CalibrationTarget((400, 0), (404, 4), None, 0.14, None),
                ]
            ),
            deg,
        )
        assert out is not None and out["kind"] == "calibration" and out["fitted"] is True
        left, right = out["eyes"]
        assert (left["eye"], left["label"]) == ("left", "Left eye")
        assert (right["eye"], right["label"]) == ("right", "Right eye")
        assert left["targets"][0]["offset"] == pytest.approx([0.1, 0.0])
        assert right["targets"][0]["offset"] == pytest.approx([0.0, -0.2])
        # The right eye was not measured at the second target: missing there,
        # and the left eye's fit is not shown in its place.
        assert right["targets"][1]["state"] == "missing" and right["targets"][1]["gaze"] is None
        assert right["worst_target"] == 1 and left["worst_target"] == 2
        assert out["limits"] is None

    def test_one_eye_is_one_map_and_camera_naming_is_said(self) -> None:
        out = calibration_target_map(
            calibration(
                [CalibrationTarget((0, 0), None, (4, 0), None, 0.1)], eye_naming=CAMERA_NAMING
            ),
            deg,
        )
        assert out is not None
        assert [eye["label"] for eye in out["eyes"]] == ["Camera's right eye"]

    def test_a_tracker_that_reports_no_targets_has_no_map(self) -> None:
        # The EyeLink lays out and fits its own: no positions are assumed.
        assert calibration_target_map(calibration([]), deg) is None
        unfitted = [CalibrationTarget((0, 0), None, None, None, None)]
        assert calibration_target_map(calibration(unfitted), deg) is None


class NoPage:
    def poll_commands(self) -> list[Any]:
        return []

    def publish_commands(self, records: list[dict[str, Any]]) -> None:
        pass


def control(kind: str, positions: list[tuple[float, float]]) -> ProcedureControl:
    made = ProcedureControl(
        operator=OperatorCommands(NoPage()),
        screen=SCREEN,
        clock=FakeClock(),
        publish_view=None,
        camera=lambda: {"live": True, "has_frames": True, "reason": "live"},
        trial_index=lambda: 0,
    )
    made._kind = kind  # type: ignore[assignment]
    made._positions = list(positions)
    return made


SPOTS = [(0.0, 0.0), (-300.0, 200.0), (300.0, -200.0)]


class TestWalkInProgress:
    def test_a_calibration_says_collected_active_and_pending_at_the_real_positions(self) -> None:
        procedure = control("calibration", SPOTS).view(2, 3, "target 2 of 3")["procedure"]
        assert [t["state"] for t in procedure["targets"]] == ["collected", "active", "pending"]
        assert [t["n"] for t in procedure["targets"]] == [1, 2, 3]
        px2deg = SCREEN.px2deg
        assert procedure["targets"][1]["at"] == [px2deg(-300.0), px2deg(200.0)]

    def test_a_validation_only_says_shown_of_a_target_it_has_left(self) -> None:
        procedure = control("validation", SPOTS).view(3, 3, "target 3 of 3")["procedure"]
        assert [t["state"] for t in procedure["targets"]] == ["shown", "shown", "active"]

    def test_before_the_first_target_all_are_pending_and_none_active_once_ended(self) -> None:
        waiting = control("calibration", SPOTS).view(None, None, "starting")["procedure"]
        assert {t["state"] for t in waiting["targets"]} == {"pending"}
        ended = control("calibration", SPOTS).view(3, 3, "ok", ended=True)["procedure"]
        assert {t["state"] for t in ended["targets"]} == {"collected"}

    def test_a_tracker_that_lays_out_its_own_sends_no_targets(self) -> None:
        procedure = control("calibration", []).view(1, 9, "target 1 of 9")["procedure"]
        assert procedure["targets"] == [] and procedure["targets_known"] is False

    def test_the_shapes_older_pages_draw_are_still_sent_and_the_view_is_json(self) -> None:
        view = control("validation", SPOTS).view(1, 3, "target 1 of 3")
        assert len(view["shapes"]) == 3
        json.dumps(view)


def test_the_page_carries_the_target_map_script_and_styles() -> None:
    page = runtime.page_html('{"status": "complete"}')
    assert "const TargetMap" in page and ".tm-loupe" in page


class TestSkippedTargets:
    def test_a_skipped_target_is_still_to_come_not_collected(self) -> None:
        # Target 1 was skipped: target 2 is up and nothing has been taken.
        procedure = control("calibration", SPOTS).view(2, 3, "target 2 of 3", taken=frozenset())[
            "procedure"
        ]
        assert [t["state"] for t in procedure["targets"]] == ["pending", "active", "pending"]

    def test_the_skipped_target_back_at_the_end_has_the_others_collected(self) -> None:
        procedure = control("calibration", SPOTS).view(
            1, 3, "target 1 of 3", taken=frozenset({1, 2})
        )["procedure"]
        assert [t["state"] for t in procedure["targets"]] == ["active", "collected", "collected"]
