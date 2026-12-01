"""Scenes: frames made before they are shown, degree sizing, a seed per
trial, and a build-time frame budget (scientific review 3.5: A-05, A-06,
A-16).

A scene was rendered on the CPU and handed to the window as a new texture
on every frame, sized by a letterbox factor only, and its randomness came
from whatever seed the file held. All of that is still the default. These
tests are for what a task may now opt into, and for the default not having
moved.

No window and no GPU: the display is the suite's simulated one, or a
stand-in for PsychoPy's ImageStim that counts what it is asked to do, and
the timer is a list of numbers.
"""

from __future__ import annotations

import csv
import logging
import math
import sys
import types
from typing import Any

import numpy as np
import pytest
from tests.unit.test_task_hooks import Params, SilentTask
from tests.unit.test_task_hooks import build as build_task

from alhazen import TrialPlan
from alhazen.display.screen import Screen
from alhazen.errors import ConfigError
from alhazen.scenes import (
    SceneStimulus,
    check_frame_budget,
    headless_render,
    load_scene,
    presentation,
    scene_time_dependence,
    trial_scene_seed,
)
from alhazen.testing import FakeClock, FakeDisplay
from support import MONITOR, SCREEN, RunForFrames

W, H = 40, 30


def sim() -> FakeDisplay:
    return FakeDisplay(FakeClock())


def scene_of(*elements: dict[str, Any], **top: Any):
    return load_scene(
        {
            "version": 1,
            "background": "#808080",
            "width": W,
            "height": H,
            "layers": [{"element": element} for element in elements],
            **top,
        }
    )


STILL = {"type": "rect", "x": 5, "y": 5, "width": 10, "height": 10, "fill": "#ffffff"}
MOVING = {"type": "rect", "x": {"expr": "time * 60"}, "y": 5, "width": 6, "height": 6}
DOTS = {
    "type": "dotField",
    "cx": 20,
    "cy": 15,
    "width": 30,
    "height": 20,
    "count": 12,
    "speed": 0,
    "seed": {"expr": "params.seed"},
}


class Ticks:
    """A timer that advances by a scripted amount at each reading."""

    def __init__(self, *steps: float, then: float = 0.0) -> None:
        self.steps = list(steps)
        self.then = then
        self.now = 0.0

    def __call__(self) -> float:
        self.now += self.steps.pop(0) if self.steps else self.then
        return self.now


@pytest.fixture
def window(monkeypatch):
    """A display of kind "psychopy" and a psychopy.visual.ImageStim that
    records every construction, every image it is given and every draw."""
    log: list[tuple[Any, ...]] = []

    class ImageStim:
        def __init__(self, win: Any, image: Any = None, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self._image = None
            log.append(("made", id(self)))
            if image is not None:
                self.image = image

        @property
        def image(self) -> Any:
            return self._image

        @image.setter
        def image(self, value: Any) -> None:
            self._image = value
            log.append(("texture", id(self)))

        def draw(self) -> None:
            log.append(("draw", id(self)))

    visual = types.SimpleNamespace(ImageStim=ImageStim)
    monkeypatch.setitem(sys.modules, "psychopy", types.SimpleNamespace(visual=visual))
    monkeypatch.setitem(sys.modules, "psychopy.visual", visual)
    display = types.SimpleNamespace(kind="psychopy", window=object())
    return display, log


def count(log: list[tuple[Any, ...]], what: str) -> int:
    return sum(1 for entry in log if entry[0] == what)


def play(stimulus: SceneStimulus, dts: list[float]) -> None:
    for dt in dts:
        stimulus.update(dt)
        stimulus.draw()


class TestTheDefaultPathIsUnchanged:
    def test_every_draw_renders_at_the_measured_scene_time(self):
        scene = scene_of(MOVING)
        stimulus = SceneStimulus(sim(), SCREEN, scene)
        play(stimulus, [1 / 60, 1 / 60, 2 / 60])
        assert stimulus.frame_mode == "live"
        assert stimulus.render_count == stimulus.draw_count == 3
        for frame, when in zip(stimulus.frames, (1 / 60, 2 / 60, 4 / 60), strict=True):
            assert np.array_equal(frame, headless_render(scene, time=when, dt=0.0)) or (
                np.array_equal(frame, headless_render(scene, time=when, dt=1000 / 60))
            )
        assert stimulus.seed is None and stimulus.budget is None and not stimulus.prepared

    def test_a_real_window_still_gets_one_stim_and_a_texture_per_frame(self, window):
        display, log = window
        stimulus = SceneStimulus(display, SCREEN, scene_of(MOVING))
        play(stimulus, [1 / 60] * 4)
        assert count(log, "made") == 1
        assert count(log, "texture") == 4 and count(log, "draw") == 4

    def test_the_letterbox_scale_and_position_are_as_before(self):
        stimulus = SceneStimulus(sim(), SCREEN, scene_of(STILL))
        assert stimulus.scale == pytest.approx(min(1920 / W, 1080 / H))
        assert stimulus.scene_to_screen(W / 2, H / 2) == (0.0, 0.0)


class TestAStaticSceneIsRenderedOncePerTrial:
    def test_one_render_however_many_frames_are_drawn(self):
        scene = scene_of(STILL)
        stimulus = SceneStimulus(sim(), SCREEN, scene, frames="static")
        assert stimulus.render_count == 1  # at construction, before any draw
        play(stimulus, [1 / 60] * 50)
        assert stimulus.render_count == 1 and stimulus.draw_count == 50
        assert all(frame is stimulus.prepared[0] for frame in stimulus.frames)
        assert np.array_equal(stimulus.frames[-1], headless_render(scene, time=0.0))

    def test_it_is_the_picture_the_live_path_draws(self):
        scene = scene_of(STILL)
        live = SceneStimulus(sim(), SCREEN, scene)
        static = SceneStimulus(sim(), SCREEN, scene, frames="static")
        play(live, [1 / 60, 3 / 60])
        play(static, [1 / 60, 3 / 60])
        assert all(np.array_equal(a, b) for a, b in zip(live.frames, static.frames, strict=True))

    def test_a_real_window_gets_one_texture_before_the_first_draw(self, window):
        display, log = window
        stimulus = SceneStimulus(display, SCREEN, scene_of(STILL), frames="static")
        assert [entry[0] for entry in log] == ["made", "texture"]
        play(stimulus, [1 / 60] * 20)
        assert count(log, "texture") == 1 and count(log, "draw") == 20

    @pytest.mark.parametrize(
        ("element", "where"),
        [
            (MOVING, "layers[0].element.x"),
            ({**STILL, "width": {"expr": "10 + dt"}}, "layers[0].element.width"),
            ({**DOTS, "speed": 30}, "dotField"),
            ({key: value for key, value in DOTS.items() if key != "speed"}, "dotField"),
            ({**DOTS, "lifetime": 0.5}, "dotField"),
            ({"type": "group", "children": [{"element": MOVING}]}, "children[0].element.x"),
        ],
    )
    def test_a_scene_that_moves_is_refused(self, element, where):
        scene = scene_of(element)
        assert scene_time_dependence(scene)
        with pytest.raises(ConfigError, match="changes with time") as error:
            SceneStimulus(sim(), SCREEN, scene, params={"seed": 1}, frames="static")
        assert where in str(error.value)

    def test_a_background_that_reads_time_counts(self):
        scene = scene_of(STILL, background={"expr": "time > 1 ? '#000000' : '#ffffff'"})
        assert scene_time_dependence(scene) == ["background"]

    def test_still_dots_and_params_are_static(self):
        assert scene_time_dependence(scene_of(STILL, DOTS)) == []


class TestAnAnimatedSceneIsPreparedAheadOfTime:
    def prepared(self, display: Any = None, **kwargs: Any) -> SceneStimulus:
        return SceneStimulus(
            display or sim(),
            SCREEN,
            scene_of(MOVING),
            frames="prepared",
            duration_s=0.1,
            refresh_rate_hz=60.0,
            **kwargs,
        )

    def test_every_frame_is_rendered_at_construction_and_none_after(self):
        stimulus = self.prepared()
        assert len(stimulus.prepared) == 7  # round(0.1 * 60) + 1
        assert stimulus.render_count == 7 and stimulus.draw_count == 0
        play(stimulus, [1 / 60] * 6)
        assert stimulus.render_count == 7 and stimulus.draw_count == 6

    def test_frame_i_is_the_scene_at_i_periods(self):
        stimulus = self.prepared()
        scene = scene_of(MOVING)
        for index, frame in enumerate(stimulus.prepared):
            assert np.array_equal(frame, headless_render(scene, time=index / 60, dt=1000 / 60))

    def test_by_time_it_follows_the_measured_flips_like_the_live_path(self):
        stimulus = self.prepared()
        # frame 2 stayed up for two periods: the scene skips ahead
        play(stimulus, [1 / 60, 1 / 60, 2 / 60, 1 / 60])
        assert stimulus.shown == [1, 2, 4, 5]

    def test_flip_jitter_does_not_change_the_frame(self):
        stimulus = self.prepared()
        play(stimulus, [1 / 60 + 0.0004, 1 / 60 - 0.0006, 1 / 60 + 0.0003])
        assert stimulus.shown == [1, 2, 3]

    def test_by_frame_the_sequence_is_the_same_whatever_the_flips_did(self):
        on_time, dropped = self.prepared(advance="frame"), self.prepared(advance="frame")
        play(on_time, [1 / 60] * 4)
        play(dropped, [1 / 60, 3 / 60, 1 / 60, 2 / 60])
        assert on_time.shown == dropped.shown == [0, 1, 2, 3]

    def test_past_the_last_frame_the_last_is_held_and_counted(self, caplog):
        stimulus = self.prepared(advance="frame")
        with caplog.at_level(logging.WARNING):
            play(stimulus, [1 / 60] * 9)
        assert stimulus.shown[-3:] == [6, 6, 6] and stimulus.overrun == 2
        assert caplog.text.count("past its last frame") == 1

    def test_a_real_window_makes_every_texture_before_the_first_draw(self, window):
        display, log = window
        stimulus = self.prepared(display)
        assert [entry[0] for entry in log] == ["made", "texture"] * 7
        made = len(log)
        play(stimulus, [1 / 60] * 6)
        after = log[made:]
        # while frames are shown: draws of textures that already exist
        assert [entry[0] for entry in after] == ["draw"] * 6
        assert len({entry[1] for entry in after}) == 6

    def test_it_needs_a_duration_and_a_rate(self):
        with pytest.raises(ConfigError, match="duration_s and refresh_rate_hz"):
            SceneStimulus(sim(), SCREEN, scene_of(MOVING), frames="prepared")

    def test_too_many_frames_are_refused_before_any_is_rendered(self, window):
        display, log = window
        at_limit = 7 * W * H * 15  # uint8 frame (3) + float32 for the window (12)
        with pytest.raises(ConfigError, match=r"7 frames of 40 x 30 px.*over the limit") as e:
            self.prepared(display, max_prepared_bytes=at_limit - 1)
        assert "smaller canvas" in str(e.value) and not log
        assert "not a limit on GPU memory or on the process" in str(e.value)
        assert len(self.prepared(display, max_prepared_bytes=at_limit).prepared) == 7

    def test_a_simulated_display_keeps_and_counts_the_uint8_frames_only(self):
        with pytest.raises(ConfigError, match="over the limit"):
            self.prepared(max_prepared_bytes=7 * W * H * 3 - 1)
        stimulus = self.prepared(max_prepared_bytes=7 * W * H * 3)
        assert stimulus.prepared_bytes == 7 * W * H * 3

    def test_the_count_is_the_arrays_actually_kept(self, window):
        """What the window is handed is float32 and owns its data, and the
        preflight figure is the bytes of every array kept, to the byte."""
        display, _ = window
        stimulus = self.prepared(display)
        handed = [stim.image for stim in stimulus._stims]
        for frame, array in zip(stimulus.prepared, handed, strict=True):
            assert frame.dtype == np.uint8 and array.dtype == np.float32
            assert array.base is None and array.flags.c_contiguous
            assert array.shape == (H, W, 3)
        kept = sum(a.nbytes for a in stimulus.prepared) + sum(a.nbytes for a in handed)
        assert kept == stimulus.prepared_bytes
        assert kept == presentation.prepared_payload_bytes(7, W, H, window=True)
        assert kept == 7 * W * H * 15

    def test_the_prepared_texture_is_the_live_one_in_float32(self, window):
        display, _ = window
        stimulus = self.prepared(display)
        for frame, stim in zip(stimulus.prepared, stimulus._stims, strict=True):
            live = SceneStimulus._for_window(frame)
            assert live.dtype == np.float64  # the live path's array is as it was
            # computed in float32, so within float32 rounding of the live value
            assert np.allclose(stim.image, live, rtol=0.0, atol=2.0**-22)
            assert stim.image.min() >= -1.0 and stim.image.max() <= 1.0

    def test_the_live_path_still_hands_over_float64(self, window):
        display, _ = window
        stimulus = SceneStimulus(display, SCREEN, scene_of(MOVING))
        play(stimulus, [1 / 60])
        frame = headless_render(scene_of(MOVING), time=1 / 60, dt=1000 / 60)
        assert stimulus._stim.image.dtype == np.float64
        assert np.array_equal(stimulus._stim.image, np.flipud(frame.astype(float) / 127.5 - 1.0))
        assert stimulus.prepared_bytes == 0

    def test_thirty_frames_of_1280_by_720_on_a_window_are_over_the_default(self):
        """The case from review: 414,720,000 bytes were counted and
        admitted while float64 arrays were kept. Now 15 bytes per pixel is
        what is kept, and one more frame than fits is refused. Arithmetic
        only: no frame is allocated."""
        limit = presentation.MAX_PREPARED_BYTES
        per_frame = 1280 * 720 * 15
        assert presentation.prepared_payload_bytes(30, 1280, 720, window=True) == 414_720_000
        fits = limit // per_frame
        assert fits == 38
        assert presentation.refuse_oversized(fits, 1280, 720, limit, window=True) <= limit
        with pytest.raises(ConfigError, match="39 frames of 1280 x 720 px.*host arrays"):
            presentation.refuse_oversized(fits + 1, 1280, 720, limit, window=True)
        # the float64 arrays the first version kept would not have fitted
        assert 30 * 1280 * 720 * (3 + 24) == 746_496_000 > limit
        # a simulated display keeps a fifth of that
        assert presentation.prepared_payload_bytes(30, 1280, 720, window=False) == 82_944_000

    def test_a_1280_by_720_scene_is_refused_through_the_stimulus(self, window):
        display, log = window
        scene = scene_of(MOVING, width=1280, height=720)
        with pytest.raises(ConfigError, match="39 frames of 1280 x 720 px"):
            SceneStimulus(
                display, SCREEN, scene, frames="prepared", duration_s=38 / 60, refresh_rate_hz=60.0
            )
        assert not log  # refused before a frame or a texture was made

    def test_unknown_modes_are_refused(self):
        with pytest.raises(ConfigError, match="frames must be one of"):
            SceneStimulus(sim(), SCREEN, scene_of(STILL), frames="gpu")
        with pytest.raises(ConfigError, match="advance must be one of"):
            self.prepared(advance="clock")


class TestSizeInDegrees:
    """``width_deg`` is a full centred width (Screen.size2px); ``pos_deg``
    is a point (Screen.deg2px)."""

    TANGENT = Screen.from_monitor(MONITOR.model_copy(update={"visual_angle": "tangent"}))
    LINEAR = Screen.from_monitor(MONITOR)

    def test_linear_is_degrees_times_px_per_deg(self):
        stimulus = SceneStimulus(sim(), SCREEN, scene_of(STILL), width_deg=8.0)
        assert stimulus.size_px[0] == pytest.approx(8.0 * SCREEN.px_per_deg)
        assert stimulus.scale == pytest.approx(8.0 * SCREEN.px_per_deg / W)
        # one factor for both axes: the height follows the scene's aspect
        assert stimulus.size_px[1] == pytest.approx(stimulus.size_px[0] * H / W)

    def test_under_tangent_the_endpoints_subtend_the_width_asked_for(self):
        screen = self.TANGENT
        stimulus = SceneStimulus(sim(), screen, scene_of(STILL), width_deg=20.0)
        left, _ = stimulus.scene_to_screen(0, H / 2)
        right, _ = stimulus.scene_to_screen(W, H / 2)
        d = screen.distance_px
        subtended = math.degrees(math.atan(right / d) - math.atan(left / d))
        assert subtended == pytest.approx(20.0)
        assert screen.separation_deg((left, 0.0), (right, 0.0)) == pytest.approx(20.0)
        # deg2px used as a width would not: it is the point convention
        assert stimulus.size_px[0] == pytest.approx(screen.size2px(20.0))
        assert stimulus.size_px[0] != pytest.approx(screen.deg2px(20.0))

    def test_height_deg_sizes_the_other_axis(self):
        stimulus = SceneStimulus(sim(), self.TANGENT, scene_of(STILL), height_deg=6.0)
        assert stimulus.size_px[1] == pytest.approx(self.TANGENT.size2px(6.0))

    def test_a_position_in_degrees_is_a_point(self):
        screen = self.TANGENT
        stimulus = SceneStimulus(sim(), screen, scene_of(STILL), width_deg=4.0, pos_deg=(5.0, -2.0))
        centre = stimulus.scene_to_screen(W / 2, H / 2)
        assert centre == pytest.approx((screen.deg2px(5.0), screen.deg2px(-2.0)))
        assert screen.px2deg(centre[0]) == pytest.approx(5.0)

    def test_the_trial_record_reads_the_size_back_in_degrees(self):
        stimulus = SceneStimulus(sim(), self.TANGENT, scene_of(STILL), width_deg=20.0)
        record = stimulus.trial_record()
        assert record["scene_width_deg"] == pytest.approx(20.0)
        assert record["scene_width_px"] == pytest.approx(stimulus.size_px[0])
        assert record["scene_scale"] == stimulus.scale and record["scene_frames"] == "live"
        assert "scene_seed" not in record

    def test_a_real_window_is_given_the_degree_size_and_position(self, window):
        display, _ = window
        stimulus = SceneStimulus(
            display, self.LINEAR, scene_of(STILL), width_deg=8.0, pos_deg=(2.0, 0.0)
        )
        assert stimulus._stim.kwargs["size"] == pytest.approx(stimulus.size_px)
        assert stimulus._stim.kwargs["pos"] == pytest.approx((self.LINEAR.deg2px(2.0), 0.0))

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"width_deg": 8.0, "height_deg": 6.0},
            {"width_deg": 8.0, "scale": 2.0},
            {"width_deg": 0.0},
            {"pos_deg": (1.0, 0.0), "pos": (10.0, 0.0)},
        ],
    )
    def test_contradictions_are_refused(self, kwargs):
        with pytest.raises(ConfigError):
            SceneStimulus(sim(), SCREEN, scene_of(STILL), **kwargs)


class TestASeedPerTrial:
    def test_it_is_a_function_of_its_inputs_and_nothing_else(self):
        seed = trial_scene_seed(1234, 7, 1)
        assert seed == trial_scene_seed(1234, 7, 1)
        assert 0 <= seed < 2**32 and isinstance(seed, int)
        others = {
            trial_scene_seed(1235, 7, 1),
            trial_scene_seed(1234, 8, 1),
            trial_scene_seed(1234, 7, 2),
            trial_scene_seed(1234, 7, 1, name="mask"),
        }
        assert seed not in others and len(others) == 4

    def test_the_value_is_pinned(self):
        # A change here changes every stored run's scenes: do not update it.
        assert trial_scene_seed(1, 0, 1) == 22399943

    @pytest.mark.parametrize("bad", [(-1, 0, 1), (1.5, 0, 1), (1, True, 1), (1, 0, None)])
    def test_bad_inputs_are_refused(self, bad):
        with pytest.raises(ConfigError, match="non-negative integer"):
            trial_scene_seed(*bad)

    def test_the_seed_reaches_the_scene_and_changes_the_dots(self):
        scene = scene_of(DOTS)
        a = SceneStimulus(sim(), SCREEN, scene, seed=11, frames="static")
        b = SceneStimulus(sim(), SCREEN, scene, seed=12, frames="static")
        again = SceneStimulus(sim(), SCREEN, scene, seed=11, frames="static")
        assert not np.array_equal(a.prepared[0], b.prepared[0])
        assert np.array_equal(a.prepared[0], again.prepared[0])
        # reproducible afterwards from the recorded seed alone
        assert np.array_equal(a.prepared[0], headless_render(scene, params={"seed": 11}))
        assert a.trial_record()["scene_seed"] == 11

    def test_a_scene_that_ignores_the_seed_is_refused(self):
        with pytest.raises(ConfigError, match="does not read params.seed"):
            SceneStimulus(sim(), SCREEN, scene_of(STILL), seed=11)

    def test_another_param_may_carry_it(self):
        scene = scene_of({**DOTS, "seed": {"expr": "params.dotSeed"}})
        stimulus = SceneStimulus(sim(), SCREEN, scene, seed=5, seed_param="dotSeed")
        assert stimulus.seed == 5

    def test_a_param_and_a_seed_that_disagree_are_refused(self):
        with pytest.raises(ConfigError, match="give one"):
            SceneStimulus(sim(), SCREEN, scene_of(DOTS), params={"seed": 3}, seed=4)

    def test_a_session_records_each_trials_seed(self, tmp_path):
        scene = scene_of(DOTS)
        built: list[tuple[int, int, int]] = []

        class Seeded(SilentTask):
            name = "seeded-scene-task"

            def build_trial(self, setup):
                seed = trial_scene_seed(setup.cfg.info.seed, setup.trial_index, setup.attempt)
                built.append((setup.trial_index, setup.attempt, seed))
                stimulus = SceneStimulus(
                    setup.display, setup.screen, scene, seed=seed, frames="static", width_deg=4.0
                )
                return TrialPlan(
                    phases=[RunForFrames(1, self.outcomes["DONE"])],
                    stimuli={"scene": stimulus},
                    record=stimulus.trial_record(),
                )

        build_task(tmp_path, Seeded(Params())).run()
        with next((tmp_path / "data").rglob("*_trials.csv")).open() as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == len(built) >= 2
        for row, (index, attempt, seed) in zip(rows, built, strict=True):
            assert int(row["scene_seed"]) == seed
            # recomputed from what the run recorded: session seed 1 (build)
            assert seed == trial_scene_seed(1, index, attempt)
            assert row["scene_frames"] == "static"
            assert float(row["scene_width_deg"]) == pytest.approx(4.0)
        assert len({seed for _, _, seed in built}) == len(built)


class TestTheFrameBudget:
    def test_a_render_inside_the_budget_fits(self):
        # each render takes 2 ms; the budget is half of 16.7 ms
        result = check_frame_budget(lambda t: None, 60.0, timer=Ticks(then=0.001))
        assert result.fits and result.paid_per_frame
        assert result.samples_s == pytest.approx((0.001,) * 3)
        assert result.budget_s == pytest.approx(0.5 / 60)

    def test_the_slowest_sample_decides(self):
        timer = Ticks(0.0, 0.001, 0.0, 0.020, 0.0, 0.001)
        result = check_frame_budget(lambda t: None, 60.0, timer=timer)
        assert not result.fits
        assert result.render_max_s == pytest.approx(0.020)
        assert result.render_median_s == pytest.approx(0.001)

    def test_every_result_carries_its_limits(self):
        result = check_frame_budget(lambda t: None, 60.0, timer=Ticks(then=0.001))
        for phrase in ("CPU render", "Not timed", "texture upload", "may still drop frames"):
            assert phrase in result.limits
        assert result.as_record()["limits"] == presentation.BUDGET_LIMITS

    def test_a_live_scene_over_budget_warns_with_the_limits(self, caplog):
        with caplog.at_level(logging.WARNING):
            stimulus = SceneStimulus(
                sim(),
                SCREEN,
                scene_of(MOVING),
                refresh_rate_hz=120.0,
                budget="warn",
                timer=Ticks(then=0.010),
            )
        assert stimulus.budget is not None and not stimulus.budget.fits
        assert "does not fit the frame budget" in caplog.text
        assert "may still drop frames" in caplog.text
        # the sample renders are not counted as frames of the trial
        assert stimulus.render_count == 0

    def test_refuse_stops_the_build(self):
        with pytest.raises(ConfigError, match='does not fit the frame budget.*frames="prepared"'):
            SceneStimulus(
                sim(),
                SCREEN,
                scene_of(MOVING),
                refresh_rate_hz=120.0,
                budget="refuse",
                timer=Ticks(then=0.010),
            )

    def test_a_scene_that_fits_says_nothing_louder_than_info(self, caplog):
        with caplog.at_level(logging.WARNING):
            stimulus = SceneStimulus(
                sim(),
                SCREEN,
                scene_of(MOVING),
                refresh_rate_hz=60.0,
                budget="refuse",
                timer=Ticks(then=0.0001),
            )
        assert stimulus.budget is not None and stimulus.budget.fits and not caplog.text

    def test_prepared_frames_are_reported_and_never_refused(self, caplog):
        with caplog.at_level(logging.INFO):
            stimulus = SceneStimulus(
                sim(),
                SCREEN,
                scene_of(MOVING),
                frames="prepared",
                duration_s=0.05,
                refresh_rate_hz=60.0,
                budget="refuse",
                timer=Ticks(then=0.010),
            )
        budget = stimulus.budget
        assert budget is not None and not budget.fits and not budget.paid_per_frame
        # timed on the frames it rendered anyway: no extra renders
        assert len(budget.samples_s) == len(stimulus.prepared) == stimulus.render_count == 4
        assert stimulus.prepare_s > 0
        assert "paid once before the frames are shown" in caplog.text

    def test_a_budget_needs_a_refresh_rate(self):
        with pytest.raises(ConfigError, match="refresh_rate_hz"):
            SceneStimulus(sim(), SCREEN, scene_of(STILL), budget="warn")
        with pytest.raises(ConfigError, match="budget must be"):
            SceneStimulus(sim(), SCREEN, scene_of(STILL), budget="strict")
