"""The two ring motions of a calibration target (ring_shrink, ring_knock).

What these hold:

- the config: each ring has its own block with bounds, refused at load
  outside them, and the description says what will be drawn;
- the decisions, pure: each ring's size over time (a function of elapsed
  time, so the same at any refresh rate) and when a knock is due;
- the knock: generated in code (no sound file), built once, silent with one
  log line where audio fails;
- the drawing, with PsychoPy stood in for: a thin outline around a target
  that is itself drawn still, the knock at each return, and the stop — ring
  and knock end for the target up, the time kept with its record.

A software contract with fakes. Nothing here is evidence about what a real
window or sound card does.
"""

from __future__ import annotations

import logging
import math

import numpy as np
import pytest
from test_calibration_targets import (  # noqa: F401
    SCREEN,
    Recorder,
    named_pictures,
    presenter,
)

from alhazen.config.models import (
    CalibrationRingKnockConfig,
    CalibrationRingShrinkConfig,
    CalibrationTargetConfig,
    EyeTrackerConfig,
)
from alhazen.devices.eyetracker.calibration_targets import (
    KNOCK_SAMPLE_RATE,
    KNOCK_SECONDS,
    CalibrationTargets,
    KnockSound,
    check_fits,
    knock_waveform,
    knocks_due,
    largest_extent_px,
    ring_knock_scale,
    ring_line_px,
    ring_shrink_scale,
)
from alhazen.devices.eyetracker.procedures import target_record
from alhazen.errors import TrackerError
from alhazen.testing import FakeClock

SHRINK = CalibrationRingShrinkConfig()
KNOCK = CalibrationRingKnockConfig()


class TestTheConfig:
    def test_the_defaults_are_the_documented_ones(self):
        assert (SHRINK.start_scale, SHRINK.end_scale, SHRINK.rate_hz) == (2.5, 1.0, 3.0)
        assert SHRINK.line_width_dva == 0.1
        assert (KNOCK.max_scale, KNOCK.rate_hz, KNOCK.line_width_dva) == (2.0, 1.0, 0.1)
        assert (KNOCK.knock, KNOCK.knock_volume) == (True, 0.5)

    def test_a_target_that_says_nothing_has_no_ring(self):
        target = EyeTrackerConfig(backend="eyelink").calibration_target
        assert target.motion == "still" and target.is_default

    @pytest.mark.parametrize(
        "block",
        [
            {"rate_hz": 0.0},
            {"rate_hz": 50.0},
            {"start_scale": 9.0},
            {"start_scale": 1.0, "end_scale": 1.0},
            {"start_scale": 1.5, "end_scale": 2.0},
            {"end_scale": 0.5},
            {"line_width_dva": 0.0},
            {"line_width_dva": 3.0},
            {"speed": 1.0},
        ],
    )
    def test_a_shrinking_ring_outside_its_bounds_is_refused(self, block):
        with pytest.raises(ValueError):
            CalibrationTargetConfig(motion="ring_shrink", ring_shrink=block)

    @pytest.mark.parametrize(
        "block",
        [
            {"rate_hz": 0.0},
            {"rate_hz": 50.0},
            {"max_scale": 1.0},
            {"max_scale": 9.0},
            {"line_width_dva": 0.0},
            {"knock_volume": 1.5},
            {"knock_volume": -0.1},
            {"sound": "knock.wav"},
        ],
    )
    def test_a_knocking_ring_outside_its_bounds_is_refused(self, block):
        with pytest.raises(ValueError):
            CalibrationTargetConfig(motion="ring_knock", ring_knock=block)

    def test_the_description_says_what_is_drawn(self):
        shrink = CalibrationTargetConfig(motion="ring_shrink")
        assert shrink.describe() == "standard target, with a ring shrinking 2.5-1x at 3 Hz"
        knock = CalibrationTargetConfig(motion="ring_knock")
        assert knock.describe() == (
            "standard target, with a ring out to 2x and back at 1 Hz and a knock, until fixated"
        )
        quiet = CalibrationTargetConfig(motion="ring_knock", ring_knock={"knock": False})
        assert quiet.describe().endswith("at 1 Hz and no knock, until fixated")

    def test_the_widest_ring_must_fit_the_screen(self):
        config = CalibrationTargetConfig(motion="ring_shrink", dot_size_px=40.0)
        line = ring_line_px(0.1, SCREEN)
        assert line == 4.0  # 0.1 deg at 40 px/deg: the 4 px line of a 1 deg target
        assert largest_extent_px(config, SCREEN) == 40.0 * 2.5 + line
        with pytest.raises(TrackerError, match="the ring's"):
            check_fits(config, SCREEN, 1.0)

    def test_a_thin_line_is_never_under_one_pixel(self):
        coarse = type(SCREEN)(width_px=320, height_px=240, px_per_deg=5.0)
        assert ring_line_px(0.02, coarse) == 1.0


class TestTheShrinkingRingOverTime:
    def test_it_starts_wide_and_closes_on_the_target_three_times_a_second(self):
        assert ring_shrink_scale(0.0, SHRINK) == 2.5
        assert ring_shrink_scale(1 / 6, SHRINK) == pytest.approx(1.75)
        assert ring_shrink_scale(1 / 3 - 1e-6, SHRINK) == pytest.approx(1.0, abs=1e-4)
        # ...and starts again.
        assert ring_shrink_scale(1 / 3 + 1e-9, SHRINK) == pytest.approx(2.5, abs=1e-4)
        assert ring_shrink_scale(1 / 3 + 1 / 6, SHRINK) == pytest.approx(1.75)

    def test_it_only_shrinks_within_a_cycle_and_stays_in_bounds(self):
        times = np.linspace(0.0, 1 / 3, 200, endpoint=False)
        sizes = [ring_shrink_scale(t, SHRINK) for t in times]
        assert all(a > b for a, b in zip(sizes, sizes[1:], strict=False))
        assert all(1.0 < s <= 2.5 for s in sizes)

    def test_before_onset_it_is_the_onset_size(self):
        assert ring_shrink_scale(-1.0, SHRINK) == 2.5

    def test_its_own_scales_and_rate(self):
        ring = CalibrationRingShrinkConfig(start_scale=4.0, end_scale=2.0, rate_hz=0.5)
        assert ring_shrink_scale(1.0, ring) == pytest.approx(3.0)

    @pytest.mark.parametrize("hz", [60.0, 120.0])
    def test_the_size_depends_on_time_not_on_frames(self, hz):
        # A frame at 0.25 s is the same size at any refresh rate.
        frames = round(0.25 * hz)
        assert ring_shrink_scale(frames / hz, SHRINK) == pytest.approx(
            ring_shrink_scale(0.25, SHRINK)
        )


class TestTheKnockingRingOverTime:
    def test_it_leaves_the_edge_reaches_its_widest_and_comes_back(self):
        assert ring_knock_scale(0.0, KNOCK) == 1.0
        assert ring_knock_scale(0.25, KNOCK) == pytest.approx(1.5)
        assert ring_knock_scale(0.5, KNOCK) == pytest.approx(2.0)
        assert ring_knock_scale(0.75, KNOCK) == pytest.approx(1.5)
        assert ring_knock_scale(1.0, KNOCK) == pytest.approx(1.0)
        assert ring_knock_scale(-3.0, KNOCK) == 1.0

    def test_it_grows_for_half_a_cycle_then_shrinks(self):
        out = [ring_knock_scale(t, KNOCK) for t in np.linspace(0.0, 0.5, 50)]
        back = [ring_knock_scale(t, KNOCK) for t in np.linspace(0.5, 1.0, 50)]
        assert all(a < b for a, b in zip(out, out[1:], strict=False))
        assert all(a > b for a, b in zip(back, back[1:], strict=False))

    def test_its_own_scale_and_rate(self):
        ring = CalibrationRingKnockConfig(max_scale=3.0, rate_hz=2.0)
        assert ring_knock_scale(0.25, ring) == pytest.approx(3.0)
        assert ring_knock_scale(0.5, ring) == pytest.approx(1.0)

    def test_a_knock_is_due_at_each_return_and_not_at_onset(self):
        assert [knocks_due(t, KNOCK) for t in (0.0, 0.5, 0.99, 1.0, 1.5, 2.0, 3.2)] == [
            0,
            0,
            0,
            1,
            1,
            2,
            3,
        ]
        assert knocks_due(-1.0, KNOCK) == 0
        assert knocks_due(1.0, CalibrationRingKnockConfig(rate_hz=2.0)) == 2


class TestTheKnock:
    def test_it_is_a_short_decaying_tap_generated_in_code(self):
        wave = knock_waveform()
        assert wave.dtype == np.float32 and wave.ndim == 1
        assert len(wave) == round(KNOCK_SAMPLE_RATE * KNOCK_SECONDS)
        assert 0.02 <= KNOCK_SECONDS <= 0.1  # tens of ms
        assert float(np.max(np.abs(wave))) == pytest.approx(1.0)
        assert wave[-1] == 0.0
        # Percussive: nearly all of its energy is in its first third.
        third = len(wave) // 3
        early, late = float(np.sum(wave[:third] ** 2)), float(np.sum(wave[third:] ** 2))
        assert early > 20 * late

    def test_it_is_the_same_every_time(self):
        assert np.array_equal(knock_waveform(), knock_waveform())

    def test_it_is_built_once_and_played_many_times(self):
        built = []

        class Sound:
            plays = 0

            def play(self):
                Sound.plays += 1

        def make(samples, volume):
            built.append((len(samples), volume))
            return Sound()

        knock = KnockSound(0.3, make)
        for _ in range(4):
            knock.play()
        assert built == [(len(knock_waveform()), 0.3)]
        assert Sound.plays == 4 and not knock.failed

    def test_no_audio_is_silent_with_one_log_line(self, caplog):
        def no_audio(samples, volume):
            raise RuntimeError("no sound device")

        with caplog.at_level(logging.WARNING):
            knock = KnockSound(0.5, no_audio)
            for _ in range(3):
                knock.play()
        assert knock.failed
        assert len([r for r in caplog.records if "knock is unavailable" in r.message]) == 1

    def test_a_sound_that_fails_to_play_goes_silent_with_one_log_line(self, caplog):
        class Broken:
            def play(self):
                raise RuntimeError("stream closed")

        with caplog.at_level(logging.WARNING):
            knock = KnockSound(0.5, lambda samples, volume: Broken())
            for _ in range(3):
                knock.play()
        assert knock.failed
        assert len([r for r in caplog.records if "knock is unavailable" in r.message]) == 1

    def test_only_a_knocking_target_builds_one(self):
        for config in (
            CalibrationTargetConfig(),
            CalibrationTargetConfig(motion="ring_shrink"),
            CalibrationTargetConfig(motion="ring_knock", ring_knock={"knock": False}),
            CalibrationTargetConfig(motion="ring_knock", ring_knock={"knock_volume": 0.0}),
        ):
            assert CalibrationTargets(config).knock is None


class Knocks:
    """Stands in for the knock: counts the plays."""

    def __init__(self) -> None:
        self.at: list[float] = []
        self.clock: FakeClock | None = None

    def play(self) -> None:
        self.at.append(round(self.clock.now(), 6))


def ringed(config: CalibrationTargetConfig, clock: FakeClock, recorder: Recorder):
    """A presenter for a ring target, with the knock stood in for."""
    targets = CalibrationTargets(config)
    targets.prepare(SCREEN, 0.6)
    knocks = Knocks()
    knocks.clock = clock
    targets.knock = knocks
    from test_calibration_targets import FakeWindow, fake_visual

    target = targets.presenter(fake_visual(recorder), FakeWindow(clock), SCREEN, clock.now)
    return targets, target, knocks


def frames(target, clock: FakeClock, seconds: float, hz: float = 60.0) -> None:
    for _ in range(round(seconds * hz)):
        target.draw()
        clock.advance(1.0 / hz)


class TestTheRingIsDrawn:
    def test_a_thin_outline_around_a_target_drawn_still(self):
        clock, recorder = FakeClock(), Recorder()
        _, target, _ = ringed(CalibrationTargetConfig(motion="ring_shrink"), clock, recorder)
        outer, inner, ring = recorder.made
        assert ring.kwargs["fillColor"] is None  # outline only
        assert ring.kwargs["lineWidth"] == 4.0
        target.show((300.0, -200.0))
        frames(target, clock, 1.0)
        # The target itself never changes size.
        assert outer.radius_sets == 0 and inner.radius_sets == 0
        assert {d[1] for d in recorder.draws} == {(300.0, -200.0)}
        radii = [d[2] for d in recorder.draws if d[2] not in (12.0, 4.0)]
        assert len(radii) == 60
        assert radii[0] == pytest.approx(12.0 * 2.5)
        assert min(radii) > 12.0 and max(radii) == pytest.approx(30.0)
        assert target.animated and not target.stops

    def test_the_shrinking_ring_does_not_stop(self):
        clock, recorder = FakeClock(), Recorder()
        targets, target, knocks = ringed(
            CalibrationTargetConfig(motion="ring_shrink"), clock, recorder
        )
        target.show((0.0, 0.0))
        assert target.stop_motion() is False
        frames(target, clock, 2.0)
        assert target.ring_scale() is not None and knocks.at == []
        assert targets.shown_since_begin()[0].motion_stopped_t is None

    def test_a_picture_is_ringed_at_its_own_size(self, named_pictures):  # noqa: F811
        clock, recorder = FakeClock(), Recorder()
        config = CalibrationTargetConfig(
            appearance="images", images=("food_1",), motion="ring_knock"
        )
        _, target, _ = ringed(config, clock, recorder)
        target.show((0.0, 0.0))
        clock.advance(0.5)
        target.draw()
        ring = [s for s in recorder.made if s.kind == "circle"][-1]
        # 2.5 deg at 40 px/deg is 100 px across; the ring at its widest is twice that.
        assert ring.radius == pytest.approx(100.0)

    def test_the_ring_knocks_each_time_it_is_back_on_the_target(self):
        clock, recorder = FakeClock(), Recorder()
        _, target, knocks = ringed(CalibrationTargetConfig(motion="ring_knock"), clock, recorder)
        target.show((0.0, 0.0))
        frames(target, clock, 3.5)
        assert len(knocks.at) == 3
        assert knocks.at == pytest.approx([1.0, 2.0, 3.0], abs=1 / 60 + 1e-6)

    def test_a_late_frame_knocks_once(self):
        clock, recorder = FakeClock(), Recorder()
        _, target, knocks = ringed(CalibrationTargetConfig(motion="ring_knock"), clock, recorder)
        target.show((0.0, 0.0))
        target.draw()
        clock.advance(2.4)  # two returns went by undrawn
        target.draw()
        target.draw()
        assert len(knocks.at) == 1

    def test_stopping_ends_the_ring_and_the_knock_and_keeps_the_time(self):
        clock, recorder = FakeClock(), Recorder()
        targets, target, knocks = ringed(
            CalibrationTargetConfig(motion="ring_knock"), clock, recorder
        )
        target.show((0.0, 0.0))
        frames(target, clock, 1.5)
        assert target.stops and target.ring_scale() is not None
        assert target.stop_motion() is True
        stopped_at = clock.now()
        before = len(recorder.draws)
        frames(target, clock, 3.0)
        drawn = recorder.draws[before:]
        assert {d[2] for d in drawn} == {12.0, 4.0}  # the target, and no ring
        assert len(knocks.at) == 1
        assert target.ring_scale() is None and not target.stops
        assert target.stop_motion() is False  # already stopped: the first time stands
        (shown,) = targets.shown_since_begin()
        assert shown.motion_stopped_t == pytest.approx(stopped_at)
        record = target_record(targets.style, targets.shown_since_begin())
        assert record["target_style"].endswith("until fixated")
        assert record["targets_shown"][0]["motion_stopped_t"] == pytest.approx(stopped_at)

    def test_the_next_target_has_its_ring_again(self):
        clock, recorder = FakeClock(), Recorder()
        targets, target, knocks = ringed(
            CalibrationTargetConfig(motion="ring_knock"), clock, recorder
        )
        target.show((0.0, 0.0))
        frames(target, clock, 0.5)
        target.stop_motion()
        target.show((100.0, 0.0))
        assert target.stops and target.ring_scale() == 1.0
        frames(target, clock, 1.2)
        assert len(knocks.at) == 1
        assert [s.motion_stopped_t is None for s in targets.shown_since_begin()] == [False, True]

    def test_a_target_without_a_knocking_ring_records_no_stop(self):
        clock, recorder = FakeClock(), Recorder()
        targets, target, _ = presenter(CalibrationTargetConfig(motion="pulse"), clock, recorder)
        target.show((0.0, 0.0))
        assert target.stop_motion() is False
        assert (
            "motion_stopped_t"
            not in target_record(targets.style, targets.shown_since_begin())["targets_shown"][0]
        )

    def test_the_size_is_the_clocks_at_any_refresh_rate(self):
        sizes = {}
        for hz in (60.0, 120.0):
            clock, recorder = FakeClock(), Recorder()
            _, target, _ = ringed(CalibrationTargetConfig(motion="ring_knock"), clock, recorder)
            target.show((0.0, 0.0))
            for _ in range(round(0.25 * hz)):
                target.draw()
                clock.advance(1.0 / hz)
            sizes[hz] = target.ring_scale()
        assert sizes[60.0] == pytest.approx(sizes[120.0])
        assert sizes[60.0] == pytest.approx(1.5)
        assert math.isfinite(sizes[60.0])
