"""Validation targets, precision and data loss (scientific review 2.2:
B2-04, B1-12, B1-11, B2-12, B1-10).

A validation can be run on points the calibration did not use and on the
task's own positions; each target carries its error as a physical angle
beside the nominal one, and its precision (RMS sample-to-sample, SD) and
data loss from the tracker's native-rate samples where the backend has
them; and the session writes one data-quality summary. Everything here is
synthetic: scripted subjects, and tests/fake_sdk.py for the TRACKPixx3.
"""

from __future__ import annotations

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest
from test_eyetracker_procedures import Rig
from test_session_eyetracker import SpaceEverySecond, session  # noqa: F401 - a fixture
from test_trackpixx_recording import device, trial  # noqa: F401 - device is a fixture
from test_trackpixx_recording import rig as viewpixx_rig

from alhazen.config.models import EyeTrackerConfig
from alhazen.data.paths import SessionPaths
from alhazen.devices.eyetracker.data_quality import (
    NativeSamples,
    held_out_targets,
    measure_quality,
    physical_angle_deg,
    session_summary,
)
from alhazen.devices.eyetracker.procedures import validation_plan
from alhazen.devices.eyetracker.viewpixx import calibration_targets
from alhazen.errors import ConfigError
from alhazen.session.builder import task_validation_points
from alhazen.session.runner import SessionRunner
from alhazen.task.task import Task
from alhazen.testing import FakeClock
from support import SCREEN

TAN1 = math.tan(math.radians(1.0))


class TestPhysicalAngle:
    def test_at_the_centre_it_is_the_nominal_angle(self):
        gaze = (SCREEN.deg2px(0.5), 0.0)
        assert physical_angle_deg((0.0, 0.0), gaze, SCREEN) == pytest.approx(
            math.degrees(math.atan(0.5 * TAN1))
        )
        assert physical_angle_deg((0.0, 0.0), gaze, SCREEN) == pytest.approx(0.5, abs=1e-4)

    def test_at_twenty_degrees_a_nominal_degree_is_less_than_a_physical_one(self):
        target, gaze = (SCREEN.deg2px(20.0), 0.0), (SCREEN.deg2px(21.0), 0.0)
        expected = math.degrees(math.atan(21 * TAN1) - math.atan(20 * TAN1))
        assert physical_angle_deg(target, gaze, SCREEN) == pytest.approx(expected)
        assert expected < 0.9

    def test_a_validation_reports_both_and_judges_on_the_nominal_one(self):
        rig = Rig(accuracy_max_deg=1.0)
        rig.subject.offset_px = (SCREEN.deg2px(0.8), 0.0)
        rig.accept_each_target(5)
        result = rig.validate()
        assert result.accepted and result.mean_error_deg == pytest.approx(0.8)
        for target in result.targets:
            assert target.physical_error_deg == pytest.approx(
                physical_angle_deg(target.target_px, target.gaze_px, SCREEN)
            )
        payload = result.payload()
        assert payload["mean_error_deg"] == pytest.approx(0.8)
        assert payload["mean_physical_error_deg"] == pytest.approx(result.mean_physical_error_deg)
        assert payload["max_physical_error_deg"] == pytest.approx(0.8, abs=1e-3)  # the centre
        # The right-hand target is 0.8 nominal degrees off like the rest, and
        # less than that at the eye.
        assert result.targets[4].physical_error_deg < 0.79
        assert payload["targets"][0]["physical_error_deg"] is not None


class TestValidationPoints:
    def test_left_out_it_is_the_calibrations_own_grid_as_before(self):
        cfg = EyeTrackerConfig(backend="scripted", calibration_type="HV9")
        assert cfg.validation_targets == "calibration"
        name, plan = validation_plan(cfg, SCREEN)
        assert name == "calibration"
        assert [p.position for p in plan] == calibration_targets("HV9", SCREEN, 0.6)
        assert all(p.in_calibration is True for p in plan)

    @pytest.mark.parametrize("layout", ["HV5", "HV9", "HV13"])
    def test_held_out_shares_no_point_with_any_calibration_layout(self, layout):
        cfg = EyeTrackerConfig(
            backend="scripted", calibration_type=layout, validation_targets="held_out"
        )
        name, plan = validation_plan(cfg, SCREEN)
        assert name == "held_out"
        assert [p.position for p in plan] == held_out_targets(SCREEN, cfg.calibration_area)
        assert len(plan) == 8
        assert all(p.in_calibration is False for p in plan)
        grid = calibration_targets(layout, SCREEN, cfg.calibration_area)
        assert not set(grid) & {p.position for p in plan}
        w, h = SCREEN.width_px / 2 * 0.6, SCREEN.height_px / 2 * 0.6
        assert all(abs(x) <= w and abs(y) <= h for x, y in (p.position for p in plan))

    def test_another_layout_says_which_points_the_calibration_used(self):
        cfg = EyeTrackerConfig(
            backend="scripted", calibration_type="HV5", validation_targets="HV13"
        )
        _, plan = validation_plan(cfg, SCREEN)
        assert len(plan) == 13
        assert sum(p.in_calibration for p in plan) == 5

    def test_the_rigs_and_the_tasks_points_follow_in_degrees(self):
        cfg = EyeTrackerConfig(
            backend="scripted",
            validation_targets="held_out",
            validation_extra_points_deg=[[5.0, -2.0]],
        )
        name, plan = validation_plan(cfg, SCREEN, [(-3.0, 4.0), (5.0, -2.0), (0.0, 0.0)])
        assert name == "held_out+extra+task"
        assert [(p.source, p.position) for p in plan[8:]] == [
            ("extra", (SCREEN.deg2px(5.0), SCREEN.deg2px(-2.0))),
            ("task", (SCREEN.deg2px(-3.0), SCREEN.deg2px(4.0))),
            ("task", (0.0, 0.0)),  # the centre: not held out, the calibration used it
        ]
        assert [p.in_calibration for p in plan[8:]] == [False, False, True]

    def test_the_eyelinks_own_grid_is_not_guessed_at(self):
        cfg = EyeTrackerConfig(backend="eyelink", calibration_type="HV9")
        _, plan = validation_plan(cfg, SCREEN)
        assert all(p.in_calibration is None for p in plan)

    def test_a_point_that_is_not_a_position_is_refused_when_the_rig_loads(self):
        with pytest.raises(ValueError, match="validation_extra_points_deg"):
            EyeTrackerConfig(backend="scripted", validation_extra_points_deg=[[1.0, math.nan]])

    def test_the_walk_measures_the_chosen_points_and_records_them(self):
        rig = Rig(validation_targets="held_out", validation_extra_points_deg=[[2.0, 1.0]])
        rig.accept_each_target(9)
        result = rig.validate()
        assert rig.subject.shown == [
            *held_out_targets(SCREEN, 0.6),
            (SCREEN.deg2px(2.0), SCREEN.deg2px(1.0)),
        ]
        payload = result.payload()
        assert payload["target_set"] == "held_out+extra"
        assert [t["source"] for t in payload["targets"]] == ["held_out"] * 8 + ["extra"]
        assert all(t["in_calibration"] is False for t in payload["targets"])

    def test_a_tasks_points_are_checked_before_the_session(self):
        class Somewhere:
            name = "somewhere"

            def __init__(self, points):
                self._points = points

            def validation_points_deg(self):
                return self._points

        assert task_validation_points(Somewhere([(4, 0), [0.0, -4.5]])) == ((4.0, 0.0), (0.0, -4.5))
        with pytest.raises(ConfigError, match="validation_points_deg"):
            task_validation_points(Somewhere([(4.0,)]))
        with pytest.raises(ConfigError, match="finite"):
            task_validation_points(Somewhere([(4.0, math.inf)]))
        assert Task.validation_points_deg(object()) == []  # a task has none by default
        assert task_validation_points(SimpleNamespace(name="old")) == ()


class TestCalibrationLayoutDefault:
    def test_a_human_trackpixx_rig_that_names_no_layout_gets_hv13(self):
        cfg = EyeTrackerConfig(backend="viewpixx", species="human")
        assert cfg.calibration_type == "HV13"
        assert cfg.model_dump()["calibration_type"] == "HV13"  # what the snapshot records

    @pytest.mark.parametrize("layout", ["HV5", "HV9", "HV13"])
    def test_a_layout_the_rig_names_is_kept(self, layout):
        for species in ("human", "nhp"):
            cfg = EyeTrackerConfig(backend="viewpixx", species=species, calibration_type=layout)
            assert cfg.calibration_type == layout

    def test_every_other_rig_keeps_hv5(self):
        assert EyeTrackerConfig(backend="viewpixx", species="nhp").calibration_type == "HV5"
        assert EyeTrackerConfig(backend="viewpixx").calibration_type == "HV5"
        assert EyeTrackerConfig(backend="eyelink").calibration_type == "HV5"
        assert EyeTrackerConfig(backend="scripted").calibration_type == "HV5"


class TestMeasureQuality:
    def test_rms_and_sd_of_a_known_signal(self):
        a = SCREEN.deg2px(0.05)
        x = np.array([a, -a] * 50)
        q = measure_quality(x, np.zeros(100), SCREEN, source="test")
        assert q["rms_s2s_deg"] == pytest.approx(0.1)
        assert q["rms_s2s_physical_deg"] == pytest.approx(0.1, rel=1e-3)
        assert q["sd_deg"] == pytest.approx(0.05)
        assert q["data_loss"] == 0.0 and q["n_pairs"] == 99

    def test_a_step_across_a_lost_sample_is_not_a_step(self):
        x = np.array([0.0, 0.0, np.nan, 500.0, 500.0])
        q = measure_quality(x, np.zeros(5), SCREEN, source="test")
        assert q["rms_s2s_deg"] == 0.0 and q["n_pairs"] == 2
        assert q["n_valid"] == 4 and q["data_loss"] == pytest.approx(0.2)

    def test_samples_that_never_arrived_are_lost_too(self):
        # 0.1 s at 1 kHz is 101 samples; 80 arrived, 8 of them with no position.
        x = np.zeros(80)
        x[:8] = np.nan
        q = measure_quality(x, np.zeros(80), SCREEN, source="test", rate_hz=1000.0, span_s=0.1)
        assert q["n_expected"] == 101 and q["n_samples"] == 80 and q["n_valid"] == 72
        assert q["data_loss"] == pytest.approx(1 - 72 / 101)

    def test_nothing_measured_is_none_not_zero(self):
        q = measure_quality([math.nan], [math.nan], SCREEN, source="test")
        assert q["rms_s2s_deg"] is None and q["sd_deg"] is None and q["data_loss"] == 1.0


class NativeRig(Rig):
    """A Rig whose tracker also hands over a 1 kHz stream: the subject's
    position with alternating jitter, every tenth sample lost."""

    RATE = 1000.0
    JITTER_DEG = 0.02

    def __init__(self, **cfg_kwargs) -> None:
        super().__init__(**cfg_kwargs)
        self.asked: list[tuple[float, float]] = []
        self.targets_at: list[tuple[float, tuple[float, float]]] = []
        make = self.subject.make_target

        def make_target(position):
            self.targets_at.append((self.clock.now(), position))
            return make(position)

        self.subject.make_target = make_target  # type: ignore[method-assign]
        self.tracker.native_samples = self.native_samples  # type: ignore[attr-defined]

    def native_samples(self, t_start: float, t_end: float) -> NativeSamples:
        self.asked.append((t_start, t_end))
        t = np.arange(round(t_start * self.RATE), round(t_end * self.RATE) + 1) / self.RATE
        index = np.arange(len(t))
        shown = np.array([at for at, _ in self.targets_at])
        which = np.searchsorted(shown, t, side="right") - 1
        positions = np.array([position for _, position in self.targets_at])[which]
        jitter = SCREEN.deg2px(self.JITTER_DEG) * np.where(index % 2 == 0, 1.0, -1.0)
        lost = np.round(t * self.RATE).astype(int) % 10 == 0
        return NativeSamples(
            t=t,
            x=np.where(lost, np.nan, positions[:, 0] + jitter),
            y=np.where(lost, np.nan, positions[:, 1]),
            rate_hz=self.RATE,
            time_base="device_sample",
            source="synthetic_native",
        )


class TestPrecisionAndDataLoss:
    def test_without_native_samples_it_is_the_frame_reads_and_says_so(self):
        rig = Rig()
        a = SCREEN.deg2px(0.05)
        flips = {"n": 0}

        def jitter(t):
            flips["n"] += 1
            return (a if flips["n"] % 2 else -a, 0.0)

        rig.subject.perturb = jitter
        rig.accept_each_target(5)
        result = rig.validate()
        for target in result.targets:
            q = target.quality
            assert q["sample_source"] == "frame_reads" and q["rate_hz"] is None
            assert q["rms_s2s_deg"] == pytest.approx(0.1)
            assert q["n_samples"] == target.n_unique and q["data_loss"] == 0.0
        assert result.quality_note == ""

    @pytest.mark.parametrize(
        ("accept_pays", "blink"),
        [
            # The window the first accept (at 0.3 s) starts: the gaze after it.
            ("measured", (0.32, 0.36)),
            # The window it commits when paid at the press: the gaze before it.
            ("press", (0.22, 0.26)),
        ],
    )
    def test_a_blink_in_the_window_is_data_loss_on_that_target(self, accept_pays, blink):
        rig = Rig(validation_min_valid_fraction=0.5)
        start, end = blink
        rig.subject.perturb = lambda t: setattr(rig.subject, "blink", start < t < end) or (0, 0)
        rig.accept_each_target(5)
        result = rig.validate(accept_pays=accept_pays)
        losses = [t.quality["data_loss"] for t in result.targets]
        assert losses[0] > 0 and losses[1:] == [0.0] * 4

    def test_native_samples_give_each_target_its_precision_and_loss(self):
        rig = NativeRig()
        rig.accept_each_target(5)
        result = rig.validate()
        assert len(rig.asked) == 1  # one read, after the walk
        assert result.quality_note == ""
        for target in result.targets:
            q = target.quality
            assert q["sample_source"] == "synthetic_native"
            assert q["sample_time_base"] == "device_sample" and q["rate_hz"] == 1000.0
            assert q["window_t"] == list(target.sample_span)
            # Far more samples than the dozen frames that were read.
            assert q["n_samples"] > 5 * target.n_unique
            assert q["data_loss"] == pytest.approx(0.1, abs=0.03)
            # Neighbours 2 * jitter apart, except across a lost sample.
            assert q["rms_s2s_deg"] == pytest.approx(2 * NativeRig.JITTER_DEG, rel=1e-6)
            assert q["sd_deg"] == pytest.approx(NativeRig.JITTER_DEG, rel=0.05)
        # The accuracy is still the walk's own measurement.
        assert result.mean_error_deg == pytest.approx(0.0, abs=1e-9)

    def test_a_native_read_that_fails_never_costs_the_validation(self):
        rig = NativeRig()

        def broken(t_start, t_end):
            raise RuntimeError("ring gone")

        rig.tracker.native_samples = broken  # type: ignore[attr-defined]
        rig.accept_each_target(5)
        result = rig.validate()
        assert result.accepted
        assert "ring gone" in result.quality_note
        assert result.payload()["quality_note"] == result.quality_note
        assert all(t.quality["sample_source"] == "frame_reads" for t in result.targets)

    def test_a_tracker_with_none_to_give_says_so(self):
        rig = NativeRig()
        rig.tracker.native_samples = lambda a, b: None  # type: ignore[attr-defined]
        rig.accept_each_target(5)
        result = rig.validate()
        assert result.accepted and "no native samples" in result.quality_note


class TestTrackPixxNativeSamples:
    def test_the_recordings_frames_come_back_on_the_session_clock(self, device):  # noqa: F811
        clock = FakeClock(start=10.0)
        tracker = viewpixx_rig(device, clock)
        tracker._calibrated = True
        start = clock.now()
        trial(tracker, clock, 1, seconds=0.5)
        samples = tracker.native_samples(start + 0.1, start + 0.3)
        assert samples is not None
        assert samples.source == "trackpixx_schedule" and samples.time_base == "device_sample"
        assert samples.rate_hz == pytest.approx(2000.0, rel=0.01)
        assert len(samples.t) == pytest.approx(400, abs=4)  # 0.2 s at 2 kHz
        assert samples.t.min() >= start + 0.1 and samples.t.max() <= start + 0.3
        assert np.all(np.diff(samples.t) > 0)
        # eye: left (the default) is the recording's Left Screen X/Y.
        assert np.all(samples.x == 100.0) and np.all(samples.y == 200.0)

    def test_a_lost_eye_is_a_sample_with_no_position(self, device):  # noqa: F811
        from fake_sdk import per_eye

        clock = FakeClock(start=10.0)
        tracker = viewpixx_rig(device, clock)
        tracker._calibrated = True
        device.positions = per_eye(right=(-40.0, 10.0), left=(9000.0, 9000.0))
        start = clock.now()
        trial(tracker, clock, 1, seconds=0.2)
        samples = tracker.native_samples(start + 0.05, start + 0.15)
        assert samples is not None and len(samples.t) > 100
        assert np.all(np.isnan(samples.x))

    def test_the_legacy_path_and_read_time_have_none(self, device):  # noqa: F811
        clock = FakeClock(start=10.0)
        legacy = viewpixx_rig(device, clock, recording_path="legacy_csv")
        legacy._calibrated = True
        assert legacy.native_samples(0.0, 100.0) is None

    def test_only_the_newest_frames_are_kept_in_memory(self, device, monkeypatch):  # noqa: F811
        from alhazen.devices.eyetracker import viewpixx as module

        monkeypatch.setattr(module, "NATIVE_KEEP_FRAMES", 1000)
        clock = FakeClock(start=10.0)
        tracker = viewpixx_rig(device, clock)
        for index in range(1, 5):
            trial(tracker, clock, index, seconds=0.3)
        kept = sum(len(batch) for batch in tracker._native)
        assert 1000 <= kept < 1000 + len(tracker._native[0])


class TestSessionSummary:
    def validated(self, session, **cfg):  # noqa: F811
        s = session(poll_keys=SpaceEverySecond(), **cfg)
        s.monitor.validate()
        return s

    def test_every_validation_is_in_it_with_both_angles(self, session):  # noqa: F811
        s = self.validated(session, validation_targets="held_out")
        s.monitor.validate()
        summary = s.monitor.data_quality_summary()
        assert summary["schema"] == 1 and summary["n_validations"] == 2
        assert summary["last_judged_validation"] == 1
        assert summary["tracker"]["validation_targets"] == "held_out"
        assert summary["tracker"]["mean_threshold_deg"] == 1.0
        line = summary["validations"][0]
        assert line["target_set"] == "held_out"
        assert line["n_not_in_calibration"] == 8 and line["n_in_calibration"] == 0
        assert line["mean_error_deg"] is not None and line["mean_physical_error_deg"] is not None
        assert line["sample_sources"] == ["frame_reads"]
        assert line["data_loss"] == 0.0 and line["median_rms_s2s_deg"] is not None
        assert len(line["targets"]) == 8 and line["targets"][0]["quality"]["n_valid"] > 0
        json.dumps(summary)  # plain data

    def test_the_task_points_reach_the_walk_and_the_event(self, session):  # noqa: F811
        s = session(poll_keys=SpaceEverySecond())
        s.monitor.task_validation_points_deg = ((3.0, 3.0),)
        s.monitor.validate()
        name, payload = s.events[-1]
        assert name == "VALIDATION" and payload["target_set"] == "calibration+task"
        assert payload["targets"][-1]["source"] == "task"
        assert payload["targets"][-1]["target_px"] == [SCREEN.deg2px(3.0), SCREEN.deg2px(3.0)]

    def test_the_runner_writes_it_beside_the_tables(self, session, tmp_path):  # noqa: F811
        s = self.validated(session)
        paths = SimpleNamespace(data_quality_path=tmp_path / "run_data-quality.json")
        runner = SimpleNamespace(_eyetracker=s.monitor, _paths=paths)
        SessionRunner._write_data_quality_summary(runner)
        written = json.loads(paths.data_quality_path.read_text())
        assert written == json.loads(json.dumps(s.monitor.data_quality_summary()))
        assert SessionPaths.data_quality_path.fget is not None

    def test_a_session_with_no_validation_writes_no_file(self, session, tmp_path):  # noqa: F811
        s = session()
        paths = SimpleNamespace(data_quality_path=tmp_path / "run_data-quality.json")
        SessionRunner._write_data_quality_summary(
            SimpleNamespace(_eyetracker=s.monitor, _paths=paths)
        )
        SessionRunner._write_data_quality_summary(SimpleNamespace(_eyetracker=None, _paths=paths))
        # A caller's own monitor, written before the record existed.
        SessionRunner._write_data_quality_summary(
            SimpleNamespace(_eyetracker=SimpleNamespace(), _paths=paths)
        )
        assert not paths.data_quality_path.exists()

    def test_an_old_validation_payload_still_summarises(self):
        old = {
            "accepted": True,
            "aborted": False,
            "mean_error_deg": 0.4,
            "max_error_deg": 0.6,
            "n_targets": 1,
            "n_missed": 0,
            "targets": [{"target_px": [0, 0], "gaze_px": [1, 1], "error_deg": 0.4}],
        }
        line = session_summary([old])["validations"][0]
        assert line["mean_physical_error_deg"] is None and line["data_loss"] is None
        assert line["sample_sources"] == [] and line["mean_error_deg"] == 0.4
