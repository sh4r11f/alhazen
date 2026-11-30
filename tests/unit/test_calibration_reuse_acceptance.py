"""Calibration reuse and acceptance (scientific review 2.1: B1-06, E-06,
B2-10, B1-07, B2-03).

A reused calibration has to be the same eye, monocular mode, species,
tracking mode, device and subject, recent enough where the rig sets an age,
and is validated afresh before trials. The pass rule is 3.17's; the limits
in force and the rule that set them are recorded with every validation and
in the ledger. The validation in force goes on every trial row.
Synthetic records only; nothing here opens a device.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from tests.unit.test_startup_calibration import (
    MONITOR,
    VIEWPIXX,
    Device,
    good_record,
    make,
    result,
    validation,
)

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker.procedures import TargetError, ValidationResult
from alhazen.devices.eyetracker.protocol import GazeSample
from alhazen.session.eyetracker import failed_validation_record
from alhazen.session.startup_calibration import CalibrationLedger, previous_calibration
from alhazen.task.plan import TrialPlan
from support import COMPLETED, FakeClock, FreshScriptedTracker, RunForFrames, SessionHarness


def previous(tmp_path, record, cfg=VIEWPIXX, tracker=None, subject="s01"):
    ledger = CalibrationLedger(tmp_path / "x.jsonl")
    ledger.append(record)
    return previous_calibration(tracker or Device(), cfg, MONITOR, ledger, subject)


class Reporting(Device):
    """A tracker that says which device it is and how it tracks."""

    def __init__(self, **context):
        super().__init__()
        self.context = context

    def calibration_context(self):
        return dict(self.context)


class TestAReusedCalibrationMustBeTheSameMeasurement:
    def test_the_same_setup_is_offered(self, tmp_path):
        assert previous(tmp_path, good_record()).reusable is True

    @pytest.mark.parametrize(
        ("now", "why"),
        [
            ({"eye": "right"}, "eye_setting"),
            ({"eye": "left", "monocular": True}, "monocular"),
            ({"species": "nhp"}, "species"),
            ({"device_id": "tpx-b"}, "device_id"),
        ],
    )
    def test_a_changed_eye_mode_species_or_device_is_not_offered(self, tmp_path, now, why):
        cfg = EyeTrackerConfig(backend="viewpixx", **now)
        found = previous(tmp_path, good_record(), cfg=cfg)
        assert found.reusable is False
        assert why in found.reason

    def test_what_the_device_reports_about_itself_must_match(self, tmp_path):
        then = {"device": "EYELINK CL 5.15", "tracking_mode": "pupil-CR 1000 Hz"}
        record = good_record(**then)
        assert previous(tmp_path, record, tracker=Reporting(**then)).reusable is True
        changed = previous(
            tmp_path, record, tracker=Reporting(**{**then, "tracking_mode": "pupil 500 Hz"})
        )
        assert changed.reusable is False and "tracking_mode" in changed.reason

    def test_what_cannot_be_compared_is_said_beside_the_request(self, tmp_path):
        found = previous(tmp_path, good_record())
        assert found.reusable is True
        assert set(found.unverified) >= {"species", "tracking_mode", "device"}
        assert "cannot be compared" in "\n".join(found.lines())

    def test_a_record_from_before_these_were_kept_still_reads_and_is_not_offered(self, tmp_path):
        old = {
            k: v
            for k, v in good_record().items()
            if k not in {"eye_setting", "monocular", "species", "device_id"}
        }
        found = previous(tmp_path, old)
        assert found.record == old
        assert found.reusable is False
        assert "does not say" in found.reason

    def test_a_stale_calibration_is_not_offered_where_the_rig_sets_an_age(self, tmp_path):
        then = datetime.now(timezone.utc) - timedelta(hours=30)
        record = good_record(time=then.isoformat(timespec="seconds"))
        limited = EyeTrackerConfig(backend="viewpixx", calibration_reuse_max_age_h=12)
        found = previous(tmp_path, record, cfg=limited)
        assert found.reusable is False and "older than" in found.reason
        # No limit (the default): offered, with its age beside the request.
        unlimited = previous(tmp_path, record)
        assert unlimited.reusable is True
        assert "30 h ago" in "\n".join(unlimited.lines())

    def test_a_record_with_no_readable_time_is_stale_under_a_limit(self, tmp_path):
        limited = EyeTrackerConfig(backend="viewpixx", calibration_reuse_max_age_h=12)
        found = previous(tmp_path, good_record(time="yesterday"), cfg=limited)
        assert found.reusable is False and "age is unknown" in found.reason


class TestAReuseIsValidatedAfresh:
    def test_reuse_validates_before_trials_and_records_the_numbers(self, tmp_path):
        request, monitor, _shown, events, _ = make(tmp_path, ["r"], record=good_record())
        assert request.request() is True
        assert monitor.calls == 0 and monitor.validated == 1
        choice = events[0][1]
        assert choice["choice"] == "reused previous"
        assert choice["validation"]["accepted"] is True
        assert choice["previous"]["record"]["run_dir"] == "old-run"

    def test_a_reuse_that_fails_its_validation_does_not_start_trials(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path,
            ["r", "return"],
            results=[result()],
            record=good_record(),
            validations=[validation(2.5)],
        )
        assert request.request() is True
        assert monitor.validated == 1 and monitor.calls == 1
        assert "did not pass" in shown[1][1]
        assert [e[1]["choice"] for e in events] == ["calibrated"]

    def test_going_on_under_it_is_an_explicit_recorded_choice(self, tmp_path):
        request, _monitor, shown, events, _ = make(
            tmp_path, ["r", "a"], record=good_record(), validations=[validation(2.5)]
        )
        assert request.request() is True
        assert "A           accept the reused calibration" in shown[1][1]
        choice = events[0][1]
        assert choice["choice"] == "reused previous without a passed validation"
        assert choice["on_failed_validation"]["max_error_deg"] == 2.5

    def test_reuse_is_never_the_default_key(self, tmp_path):
        request, monitor, _shown, events, _ = make(
            tmp_path, ["return"], results=[result()], record=good_record()
        )
        assert request.request() is True
        assert monitor.calls == 1 and events[0][1]["choice"] == "calibrated"

    def test_a_rig_may_say_it_validates_reuse_some_other_way(self, tmp_path):
        cfg = EyeTrackerConfig(backend="viewpixx", validate_reused_calibration=False)
        request, monitor, _shown, events, _ = make(tmp_path, ["r"], record=good_record(), cfg=cfg)
        assert request.request() is True
        assert monitor.validated == 0
        assert events[0][1]["validation"] is None


def measured(*errors):
    return tuple(TargetError((0.0, 0.0), (0.0, 0.0), e, 6) for e in errors)


def held_to(cfg, *errors):
    return ValidationResult(
        measured(*errors),
        cfg.accuracy_max_deg,
        t=0,
        worst_threshold_deg=cfg.accuracy_worst_limit_deg,
        limit_rule=cfg.accuracy_limit_rule,
    )


class TestTheLimitsInForceAreRecorded:
    """The pass rule is 3.17's (mean within accuracy_max_deg, worst within
    accuracy_worst_max_deg or twice the mean limit); what is new is that the
    record says which limits passed each validation."""

    def test_the_default_rule_is_recorded_as_the_default(self):
        cfg = EyeTrackerConfig(backend="viewpixx", accuracy_max_deg=1.0)
        checked = held_to(cfg, 0.3, 0.3, 0.3, 1.5)
        assert checked.accepted is True
        payload = checked.payload()
        assert (payload["mean_threshold_deg"], payload["worst_threshold_deg"]) == (1.0, 2.0)
        assert payload["threshold_deg"] == 1.0 and payload["limit_rule"] == "default 2x"

    def test_a_stated_worst_limit_is_recorded_as_stated(self):
        cfg = EyeTrackerConfig(backend="viewpixx", accuracy_max_deg=0.8, accuracy_worst_max_deg=1.2)
        payload = held_to(cfg, 0.3, 0.3, 0.3, 1.5).payload()
        assert (payload["mean_threshold_deg"], payload["worst_threshold_deg"]) == (0.8, 1.2)
        assert payload["limit_rule"] == "accuracy_max_deg/accuracy_worst_max_deg"

    def test_the_stricter_rule_is_the_two_keys_set_equal(self):
        # Finding B1-07's option: one bad target fails whatever the mean.
        cfg = EyeTrackerConfig(backend="viewpixx", accuracy_max_deg=1.0, accuracy_worst_max_deg=1.0)
        checked = held_to(cfg, 0.1, 0.1, 0.1, 1.4)
        assert checked.mean_error_deg < 1.0 and checked.accepted is False
        assert checked.payload()["worst_threshold_deg"] == 1.0

    def test_the_stated_key_logs_no_warning(self, caplog):
        with caplog.at_level(logging.WARNING):
            EyeTrackerConfig(backend="viewpixx", accuracy_worst_max_deg=2.0)
        assert caplog.text == ""

    def test_the_ledger_and_the_override_record_carry_the_limits(self):
        assert good_record()["accuracy_limits"] == {
            "mean_threshold_deg": VIEWPIXX.accuracy_max_deg,
            "worst_threshold_deg": VIEWPIXX.accuracy_worst_limit_deg,
            "limit_rule": VIEWPIXX.accuracy_limit_rule,
        }
        record = failed_validation_record(held_to(VIEWPIXX, 5.0, 5.0))
        assert record["limit_rule"] == VIEWPIXX.accuracy_limit_rule
        assert record["mean_threshold_deg"] == VIEWPIXX.accuracy_max_deg


class TestTheValidationInForceIsOnEveryTrialRow:
    def run(self, tmp_path, in_force):
        clock = FakeClock()
        harness = SessionHarness(
            tmp_path,
            clock=clock,
            tracker=FreshScriptedTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock),
            n_trials=2,
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(2, COMPLETED)]),
        )
        harness.runner._eyetracker.validation = in_force
        harness.runner.run()
        return harness.recorder.trials

    def test_a_passed_validation(self, tmp_path):
        rows = self.run(tmp_path, validation(0.2))
        for row in rows:
            assert row["validation_status"] == "passed"
            assert row["validation_t"] == 2.0
            assert row["validation_mean_error_deg"] == pytest.approx(0.2)
            assert row["validation_max_error_deg"] == pytest.approx(0.2)

    def test_a_failed_one_and_none_at_all_are_said_too(self, tmp_path):
        assert {r["validation_status"] for r in self.run(tmp_path / "a", validation(2.5))} == {
            "failed"
        }
        rows = self.run(tmp_path / "b", None)
        assert {r["validation_status"] for r in rows} == {"none"}
        assert all(r["validation_max_error_deg"] is None for r in rows)
        json.dumps(rows[0]["validation_status"])
