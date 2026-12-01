"""Visual angle: the linear model stays the default, and a rig may ask for
the exact flat-screen (tangent) model for placement and readback alike
(scientific review 3.3).

One pixels-per-degree for the whole screen overstates the angle away from
the centre. The option changes both directions together, is recorded with
the run, and analysis has a helper that turns a linear run's degrees into
true visual angle.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import yaml
from tests.unit.test_display_on_record import card_of, run_dir_of
from tests.unit.test_gamma_launch_paths import build, rig_file
from tests.unit.test_measure_jobs import MONITOR

from alhazen.analysis import visual_angle as va
from alhazen.analysis.io.viewpixx import _screen_from_snapshot
from alhazen.config.loader import load_rig
from alhazen.config.models import ConfigError, MonitorConfig
from alhazen.display.screen import Screen
from alhazen.errors import DataError
from alhazen.live_monitor.gaze import GazeFeed

# 57.3 cm: one degree is very nearly one centimetre at the centre.
GEOMETRY = dict(width_px=1920, height_px=1080, width_cm=53.0, distance_cm=57.3, refresh_rate_hz=60)


def screen(model: str = "linear") -> Screen:
    return Screen.from_monitor(MonitorConfig(**GEOMETRY, visual_angle=model))


def tangent_rig(tmp_path: Path) -> Path:
    path = rig_file(tmp_path)
    rig = yaml.safe_load(path.read_text())
    rig["monitor"]["visual_angle"] = "tangent"
    path.write_text(yaml.safe_dump(rig))
    return path


class TestTheDefaultIsUnchanged:
    def test_a_monitor_without_the_key_is_linear(self):
        assert MonitorConfig(**GEOMETRY).visual_angle == "linear"
        assert Screen.from_monitor(MonitorConfig(**GEOMETRY)).model == "linear"

    def test_a_screen_built_the_old_way_is_linear(self):
        assert Screen(1920, 1080, 36.0).model == "linear"

    def test_linear_conversions_are_what_they_were(self):
        s = screen()
        for deg in (-20.0, 0.0, 3.5, 15.0):
            assert s.deg2px(deg) == deg * s.px_per_deg
            assert s.px2deg(s.deg2px(deg)) == pytest.approx(deg, abs=1e-12)
        assert s.separation_deg((100.0, 50.0), (-20.0, 10.0)) == math.hypot(120, 40) / s.px_per_deg
        np.testing.assert_array_equal(
            s.px2deg_array(np.array([0.0, 72.0, np.nan])),
            np.array([0.0, 72.0, np.nan]) / s.px_per_deg,
        )

    def test_px_per_deg_is_the_same_number_under_both_models(self):
        assert screen("tangent").px_per_deg == screen().px_per_deg

    def test_an_unknown_model_is_refused(self):
        with pytest.raises(ValueError):
            MonitorConfig(**GEOMETRY, visual_angle="spherical")
        with pytest.raises(ValueError):
            Screen(1920, 1080, 36.0, model="spherical")  # type: ignore[arg-type]


class TestTangentPlacement:
    def test_a_position_is_placed_at_its_true_angle(self):
        s = screen("tangent")
        px_per_cm = GEOMETRY["width_px"] / GEOMETRY["width_cm"]
        for deg in (1.0, 10.0, 20.0, -15.0):
            on_screen_cm = s.deg2px(deg) / px_per_cm
            true_angle = math.degrees(math.atan(on_screen_cm / GEOMETRY["distance_cm"]))
            assert true_angle == pytest.approx(deg, abs=1e-9)

    def test_the_linear_model_overstates_the_angle_off_centre(self):
        s = screen()
        px_per_cm = GEOMETRY["width_px"] / GEOMETRY["width_cm"]
        true_angle = math.degrees(math.atan(s.deg2px(20.0) / px_per_cm / GEOMETRY["distance_cm"]))
        assert 19.0 < true_angle < 19.3  # about 4% short of the 20 it was asked for

    def test_readback_is_the_exact_inverse_of_placement(self):
        s = screen("tangent")
        for deg in (-30.0, -1.0, 0.0, 0.25, 12.0, 40.0):
            assert s.px2deg(s.deg2px(deg)) == pytest.approx(deg, abs=1e-9)
        px = np.array([s.deg2px(d) for d in (-12.0, 0.0, 7.5)] + [np.nan])
        np.testing.assert_allclose(s.px2deg_array(px), [-12.0, 0.0, 7.5, np.nan], atol=1e-9)

    def test_the_two_models_agree_at_one_degree(self):
        assert screen("tangent").deg2px(1.0) == pytest.approx(screen().deg2px(1.0), rel=1e-12)

    def test_an_angle_off_a_flat_screen_is_refused(self):
        with pytest.raises(ValueError, match="flat screen"):
            screen("tangent").deg2px(90.0)

    def test_separation_is_the_angle_between_the_lines_of_sight(self):
        s = screen("tangent")
        a = (s.deg2px(10.0), 0.0)
        b = (s.deg2px(-10.0), 0.0)
        assert s.separation_deg(a, b) == pytest.approx(20.0, abs=1e-9)
        assert s.separation_deg(a, a) == pytest.approx(0.0, abs=1e-9)
        up = (0.0, s.deg2px(10.0))
        # two points 10 degrees out on perpendicular axes
        expected = math.degrees(math.acos(math.cos(math.radians(10.0)) ** 2))
        assert s.separation_deg(a, up) == pytest.approx(expected, abs=1e-9)


class TestFullWidthsAndDiameters:
    """deg2px is a point's coordinate; a full centred width is size2px."""

    def endpoints_subtend(self, s: Screen, width_px: float) -> float:
        """The angle at the eye between the two ends of a centred bar, from
        the geometry in cm and nothing of the Screen's own arithmetic."""
        px_per_cm = GEOMETRY["width_px"] / GEOMETRY["width_cm"]
        half_cm = width_px / 2.0 / px_per_cm
        return 2.0 * math.degrees(math.atan(half_cm / GEOMETRY["distance_cm"]))

    def test_a_20_degree_width_has_its_endpoints_20_degrees_apart(self):
        s = screen("tangent")
        assert self.endpoints_subtend(s, s.size2px(20.0)) == pytest.approx(20.0, abs=1e-9)
        ends = ((-s.size2px(20.0) / 2.0, 0.0), (s.size2px(20.0) / 2.0, 0.0))
        assert s.separation_deg(*ends) == pytest.approx(20.0, abs=1e-9)

    def test_the_coordinate_conversion_used_as_a_width_is_too_wide(self):
        s = screen("tangent")
        assert self.endpoints_subtend(s, s.deg2px(20.0)) == pytest.approx(20.628, abs=1e-3)
        # and deg2px is still the point coordinate: 20 degrees from the centre
        assert s.px2deg(s.deg2px(20.0)) == pytest.approx(20.0, abs=1e-9)

    def test_size_readback_is_the_inverse(self):
        s = screen("tangent")
        for deg in (0.2, 2.0, 20.0, 60.0):
            assert s.px2size(s.size2px(deg)) == pytest.approx(deg, abs=1e-9)
        with pytest.raises(ValueError, match="flat screen"):
            s.size2px(180.0)

    def test_linear_sizes_are_the_numbers_they_were(self):
        s = screen()
        for deg in (0.2, 2.0, 20.0):
            assert s.size2px(deg) == s.deg2px(deg) == deg * s.px_per_deg
            assert s.px2size(s.size2px(deg)) == s.px2deg(s.deg2px(deg))

    def test_the_ruler_bar_is_a_full_width(self):
        from alhazen.config.models import RigConfig
        from alhazen.display.ruler import ruler_report

        def cm(model: str) -> tuple[float, float]:
            rig = RigConfig(data_root="data", monitor=MonitorConfig(**GEOMETRY, visual_angle=model))
            lines = ruler_report(rig, 20.0).splitlines()
            return float(lines[2].split()[0]), float(lines[3].split()[0])

        drawn, exact = cm("tangent")
        assert drawn == exact  # the bar is the exact trigonometry
        drawn, exact = cm("linear")
        assert drawn == pytest.approx(20.0 * screen().px_per_deg * 53.0 / 1920, abs=0.005)
        assert drawn != exact

    def test_the_calibration_picture_is_sized_as_a_full_width(self):
        from alhazen.config.models import CalibrationTargetConfig
        from alhazen.devices.eyetracker.calibration_targets import largest_extent_px

        config = CalibrationTargetConfig(
            appearance="images", images=["animal_1"], image_size_dva=8.0
        )
        for s in (screen(), screen("tangent")):
            assert largest_extent_px(config, s) == pytest.approx(
                s.size2px(8.0) * (config.pulse.max_scale if config.motion == "pulse" else 1.0)
            )

    def test_the_schematics_screen_is_edge_to_edge(self):
        s = screen("tangent")
        assert s.px2size(s.width_px) == pytest.approx(2.0 * s.px2deg(s.width_px / 2.0))


class TestMeasureModeGazeFigures:
    """Target-to-sample errors are separations, not px2deg of a distance."""

    TARGET = (700.0, 300.0)
    SAMPLES = [(730.0, 310.0), (735.0, 305.0), (728.0, 316.0), (733.0, 309.0)]

    def test_gaze_error_is_the_angle_between_the_lines_of_sight(self):
        from alhazen.modes.measure import accuracy

        for s in (screen(), screen("tangent")):
            got = accuracy([self.TARGET], [self.SAMPLES[0]], s)
            assert got["per_target_dva"][0]["error_dva"] == pytest.approx(
                s.separation_deg(self.TARGET, self.SAMPLES[0])
            )
        s = screen("tangent")
        assert accuracy([self.TARGET], [self.SAMPLES[0]], s)["max"] != pytest.approx(
            s.px2deg(math.dist(self.TARGET, self.SAMPLES[0])), rel=1e-6
        )

    def test_accuracy_and_precision_under_tangent(self):
        from alhazen.modes.measure_stats import gaze_quality

        s = screen("tangent")
        one = gaze_quality([self.TARGET], [self.SAMPLES], s)["per_target"][0]
        mean = tuple(np.mean(self.SAMPLES, axis=0))
        assert one["accuracy_dva"] == pytest.approx(s.separation_deg(mean, self.TARGET))
        # not the arctangent of a distance, which is no angle on this screen
        assert one["accuracy_dva"] != pytest.approx(
            s.px2deg(math.dist(mean, self.TARGET)), rel=1e-6
        )
        assert one["bias_dva"][0] == pytest.approx(s.px2deg(mean[0]) - s.px2deg(self.TARGET[0]))
        steps = [
            s.separation_deg(a, b) for a, b in zip(self.SAMPLES, self.SAMPLES[1:], strict=False)
        ]
        assert one["precision_rms_s2s_dva"] == pytest.approx(math.sqrt(np.mean(np.square(steps))))
        away = [s.separation_deg(p, mean) for p in self.SAMPLES]
        assert one["dispersion_sd_dva"] == pytest.approx(math.sqrt(np.mean(np.square(away))))

    def test_gain_under_tangent_is_fitted_in_degrees(self):
        from alhazen.modes.measure_stats import gaze_quality

        s = screen("tangent")
        targets = [(s.deg2px(d), 0.0) for d in (-20.0, 0.0, 20.0)]
        # a tracker that reads every angle 10% short
        samples = [[(s.deg2px(0.9 * d), 0.0)] * 2 for d in (-20.0, 0.0, 20.0)]
        quality = gaze_quality(targets, samples, s)
        assert quality["gain"]["x"] == pytest.approx(0.9, abs=1e-9)

    def test_linear_figures_are_the_numbers_they_were(self):
        from alhazen.modes.measure_stats import gaze_quality

        s = screen()
        one = gaze_quality([self.TARGET], [self.SAMPLES], s)["per_target"][0]
        points = np.asarray(self.SAMPLES)
        bias = points.mean(axis=0) - np.asarray(self.TARGET)
        assert one["accuracy_dva"] == float(np.hypot(*bias)) / s.px_per_deg
        assert one["bias_dva"] == [bias[0] / s.px_per_deg, bias[1] / s.px_per_deg]
        steps = np.diff(points, axis=0)
        assert one["precision_rms_s2s_dva"] == (
            float(np.sqrt(np.mean(np.sum(steps**2, axis=1)))) / s.px_per_deg
        )
        assert one["dispersion_sd_dva"] == (
            float(np.sqrt(np.sum(points.var(axis=0)))) / s.px_per_deg
        )

    def test_validation_precision_under_tangent_is_the_physical_one(self):
        from alhazen.devices.eyetracker.data_quality import measure_quality

        xs, ys = zip(*self.SAMPLES, strict=True)
        tangent = measure_quality(xs, ys, screen("tangent"), source="frame_reads")
        linear = measure_quality(xs, ys, screen(), source="frame_reads")
        assert tangent["rms_s2s_deg"] == tangent["rms_s2s_physical_deg"]
        assert linear["rms_s2s_deg"] != linear["rms_s2s_physical_deg"]
        assert tangent["sd_deg"] < linear["sd_deg"]


class TestRecordedWithTheRun:
    def test_the_snapshot_and_session_json_name_the_model(self, tmp_path):
        build(tangent_rig(tmp_path)).run()
        snapshot = yaml.safe_load((run_dir_of(tmp_path) / "config_snapshot.yaml").read_text())
        assert snapshot["config"]["rig"]["monitor"]["visual_angle"] == "tangent"
        shown = card_of(tmp_path)["display"]["visual_angle"]
        assert shown["model"] == "tangent" and shown["px_per_deg"] > 0
        assert va.visual_angle_model(run_dir_of(tmp_path)) == "tangent"

    def test_a_default_run_is_recorded_linear(self, tmp_path):
        build(rig_file(tmp_path)).run()
        assert card_of(tmp_path)["display"]["visual_angle"]["model"] == "linear"
        assert va.visual_angle_model(run_dir_of(tmp_path)) == "linear"

    def test_analysis_reads_a_run_back_with_the_model_that_placed_it(self, tmp_path):
        build(tangent_rig(tmp_path)).run()
        read = _screen_from_snapshot(run_dir_of(tmp_path))
        assert read.model == "tangent"
        assert read.px2deg(read.deg2px(17.0)) == pytest.approx(17.0, abs=1e-9)

    def test_an_old_snapshot_without_the_key_reads_as_linear(self, tmp_path):
        monitor = {k: v for k, v in MONITOR.model_dump().items() if k != "visual_angle"}
        (tmp_path / "config_snapshot.yaml").write_text(
            yaml.safe_dump({"config": {"rig": {"monitor": monitor}}})
        )
        assert _screen_from_snapshot(tmp_path).model == "linear"
        assert va.visual_angle_model(tmp_path) == "linear"
        va.require_linear(tmp_path)

    def test_an_old_rig_file_still_loads(self, tmp_path):
        assert load_rig(rig_file(tmp_path)).monitor.visual_angle == "linear"

    def test_a_misspelt_model_in_a_rig_file_is_a_config_error(self, tmp_path):
        path = rig_file(tmp_path)
        rig = yaml.safe_load(path.read_text())
        rig["monitor"]["visual_angle"] = "tan"
        path.write_text(yaml.safe_dump(rig))
        with pytest.raises(ConfigError):
            load_rig(path)


class TestTheLiveGazeFeed:
    def kept(self, **kwargs):
        got: list = []

        class Frame:
            t = 0.0
            gaze = (360.0, -180.0)
            gaze_t = 0.0
            gaze_is_new = True

        feed = GazeFeed(lambda batch: got.extend(batch) or True, 36.0, flush_s=0.0, **kwargs)
        return feed, got, Frame

    def test_without_a_converter_it_divides_as_before(self):
        feed, _, _ = self.kept()
        assert feed._px2deg is None and feed._px_per_deg == 36.0

    def test_a_tangent_session_hands_it_the_sessions_own_conversion(self):
        s = screen("tangent")
        feed, _, _ = self.kept(px2deg=s.px2deg)
        assert feed._px2deg(s.deg2px(12.0)) == pytest.approx(12.0)


class TestTheAnalysisHelper:
    def test_linear_degrees_become_the_true_angle(self):
        s = screen()
        px_per_cm = GEOMETRY["width_px"] / GEOMETRY["width_cm"]
        for deg in (0.0, 1.0, 5.0, 10.0, 20.0, -20.0):
            true = math.degrees(math.atan(s.deg2px(deg) / px_per_cm / GEOMETRY["distance_cm"]))
            assert float(va.linear_to_visual_angle(deg)) == pytest.approx(true, abs=1e-9)

    def test_it_needs_no_geometry(self):
        near = Screen.from_monitor(MonitorConfig(**{**GEOMETRY, "distance_cm": 30.0}))
        far = screen()
        # the same linear degrees are the same true angle on any rig
        assert near.deg2px(15.0) != far.deg2px(15.0)
        assert float(va.linear_to_visual_angle(15.0)) == pytest.approx(
            screen("tangent").px2deg(far.deg2px(15.0)), abs=1e-9
        )

    def test_it_is_the_tangent_models_readback(self):
        linear, tangent = screen(), screen("tangent")
        degs = np.array([-18.0, -3.0, 0.0, 8.0, 25.0])
        px = degs * linear.px_per_deg
        np.testing.assert_allclose(
            va.linear_to_visual_angle(degs), tangent.px2deg_array(px), atol=1e-9
        )

    def test_the_inverse_round_trips(self):
        degs = np.array([-40.0, -1.0, 0.0, 12.0, 30.0])
        np.testing.assert_allclose(
            va.linear_to_visual_angle(va.visual_angle_to_linear(degs)), degs, atol=1e-9
        )
        with pytest.raises(ValueError):
            va.visual_angle_to_linear(90.0)

    def test_arrays_and_nan(self):
        out = va.linear_to_visual_angle(np.array([1.0, np.nan]))
        assert out.shape == (2,) and np.isnan(out[1])

    def test_eccentricity_and_separation_match_the_screen(self):
        linear, tangent = screen(), screen("tangent")
        a_deg, b_deg = (12.0, 9.0), (-7.0, 4.0)
        a = tuple(d * linear.px_per_deg for d in a_deg)
        b = tuple(d * linear.px_per_deg for d in b_deg)
        assert float(va.separation(*a_deg, *b_deg)) == pytest.approx(
            tangent.separation_deg(a, b), abs=1e-9
        )
        assert float(va.eccentricity(*a_deg)) == pytest.approx(
            tangent.separation_deg(a, (0.0, 0.0)), abs=1e-9
        )
        # 15 linear degrees out is less than 15 true degrees
        assert float(va.eccentricity(12.0, 9.0)) < 15.0

    def test_a_tangent_run_is_refused_before_it_is_converted_twice(self, tmp_path):
        build(tangent_rig(tmp_path)).run()
        with pytest.raises(DataError, match="already true visual angles"):
            va.require_linear(run_dir_of(tmp_path))

    def test_a_missing_snapshot_is_a_data_error(self, tmp_path):
        with pytest.raises(DataError):
            va.visual_angle_model(tmp_path)


class TestTheTrackpixxReader:
    """A recorded run read back: positions and drift corrections under the
    model its own snapshot names."""

    def run(self, tmp_path: Path, model: str | None) -> Path:
        from test_drift_and_eyelink_commands import ONE_CORRECTION, drifted_run

        run_dir = drifted_run(tmp_path, ONE_CORRECTION)
        if model is not None:
            path = run_dir / "config_snapshot.yaml"
            snapshot = yaml.safe_load(path.read_text())
            snapshot["config"]["rig"]["monitor"]["visual_angle"] = model
            path.write_text(yaml.safe_dump(snapshot))
        return run_dir

    def test_a_tangent_run_reads_true_angles_and_corrects_in_px(self, tmp_path):
        from test_analysis_viewpixx import PX_PER_DEG

        from alhazen.analysis.io.viewpixx import read_run

        run_dir = self.run(tmp_path, "tangent")
        s = _screen_from_snapshot(run_dir)
        samples = read_run(run_dir).samples
        after = samples[samples["t_session"] >= 2.0]
        assert samples["x_dva_raw"].to_numpy() == pytest.approx(s.px2deg(PX_PER_DEG * 1.0))
        assert after["x_dva"].to_numpy() == pytest.approx(s.px2deg(PX_PER_DEG * 0.5))
        assert after["y_dva"].to_numpy() == pytest.approx(s.px2deg(PX_PER_DEG * 0.25))
        np.testing.assert_allclose(
            samples["x_dva"], samples["x_dva_raw"] + samples["drift_x_dva"], atol=1e-12
        )

    def test_a_run_without_the_key_reads_as_it_always_did(self, tmp_path):
        from alhazen.analysis.io.viewpixx import read_run

        samples = read_run(self.run(tmp_path, None)).samples
        after = samples[samples["t_session"] >= 2.0]
        assert samples["x_dva_raw"].to_numpy() == pytest.approx(1.0)
        assert after["x_dva"].to_numpy() == pytest.approx(0.5)
        assert after["drift_x_dva"].to_numpy() == pytest.approx(-0.5)
