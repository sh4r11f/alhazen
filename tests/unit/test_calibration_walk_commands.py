"""The self-driven calibration walks (TRACKPixx3, mouse_sim) with a payer and
the two walk commands.

- an accept the experimenter presses is told to the target hook at the
  press, before the device samples the target, as ``manual``; one the
  automated routine takes when it is sampled, as ``auto``; once per target;
- S leaves the target unsampled, untold and marked skipped, and shows it
  again after the others (the device's fit needs every target);
- N puts the deck's next picture on the target where it is, recorded in
  ``targets_shown`` and decided by the session's stream;
- a knocking ring stops for a target when it is accepted.

PsychoPy and pypixxlib are stood in for (test_calibration_targets.py): a
software contract, not evidence about a real TRACKPixx3.
"""

from __future__ import annotations

import pytest
from test_calibration_targets import (  # noqa: F401
    SCREEN,
    WalkDisplay,
    named_pictures,
    walk_sdk,
)
from test_mouse_sim_calibration import mouse_cfg, mouse_sdk  # noqa: F401

from alhazen.config.models import EyeTrackerConfig
from alhazen.core.rng import named_stream
from alhazen.devices.eyetracker import ViewPixxTracker
from alhazen.devices.eyetracker.mouse_sim import MouseSimTracker
from alhazen.devices.eyetracker.procedures import target_record
from alhazen.testing import FakeClock

GUIDE = (0.05, "space")
# SPACE at the guide, then one per target.
KEYS = [GUIDE] + [(0.05 + 0.73 * (i + 1), "space") for i in range(5)]
AUTO_KEYS = [GUIDE, (60.0, "escape")]
PICTURES = {"appearance": "images", "images": ["food_1", "monkey_7", "tree_1"]}


class Knocks:
    def __init__(self) -> None:
        self.plays = 0

    def play(self) -> None:
        self.plays += 1


def run(sdk, backend: str, *, keys, advance="manual", rng=None, accept_pays="press", **target):
    """One calibration on ``backend`` with a target hook that records
    (index, how, targets the device had sampled, time). An accept is told
    at the press unless ``accept_pays`` says "measured" (the default of a
    backend, TestAnAcceptIsToldWhenMeasured's)."""
    clock = FakeClock()
    display = WalkDisplay(clock, 60.0)
    sdk.state.clock, sdk.state.window = clock, display.window
    sdk.state.schedule = list(keys)
    if backend == "viewpixx":
        cfg = EyeTrackerConfig(
            backend="viewpixx",
            calibration_type="HV5",
            calibration_advance=advance,
            calibration_target=target,
        )
        tracker = ViewPixxTracker(
            cfg, display, SCREEN, clock, background_gaze=False, calibration_rng=rng
        )
        tracker.connect()
    else:
        tracker = MouseSimTracker(
            display, SCREEN, clock, mouse_cfg(advance, **target), calibration_rng=rng
        )
    tracker.configure(SCREEN, clock)
    knocks = Knocks()
    if target.get("motion") == "ring_knock":
        tracker.calibration_targets.knock = knocks
    tracker.set_calibration_accept_pays(accept_pays)
    told: list[tuple[int, str, int, float]] = []
    sdk.device.calibration_points.clear()
    tracker.set_calibration_target_hook(
        lambda index, how: told.append(
            (index, how, len(sdk.device.calibration_points), clock.now())
        )
    )
    return tracker.calibrate(), told, knocks


@pytest.fixture(params=["viewpixx", "mouse_sim"])
def backend(request, mouse_sdk):  # noqa: F811
    return request.param


class TestAnAcceptIsToldAtThePress:
    def test_space_tells_each_target_as_manual_when_pressed(self, mouse_sdk, backend):  # noqa: F811
        result, told, _ = run(mouse_sdk, backend, keys=KEYS)
        assert not result.aborted
        assert [(index, how) for index, how, *_ in told] == [(i, "manual") for i in range(1, 6)]
        for (_, _, _, at), (press, _) in zip(told, KEYS[1:], strict=True):
            assert at == pytest.approx(press, abs=0.02)

    def test_the_trackpixx3_is_told_before_the_device_samples(self, mouse_sdk):  # noqa: F811
        result, told, _ = run(mouse_sdk, "viewpixx", keys=KEYS)
        assert result.ok
        # Target k is told with k-1 targets sampled: its own sample comes after.
        assert [sampled for _, _, sampled, _ in told] == [0, 1, 2, 3, 4]
        assert len(mouse_sdk.device.calibration_points) == 5

    def test_the_routine_tells_each_target_as_auto(self, mouse_sdk, backend):  # noqa: F811
        result, told, _ = run(mouse_sdk, backend, keys=AUTO_KEYS, advance="auto")
        assert not result.aborted
        assert [(index, how) for index, how, *_ in told] == [(i, "auto") for i in range(1, 6)]

    def test_the_trackpixx3s_routine_tells_a_target_once_it_is_sampled(self, mouse_sdk):  # noqa: F811
        _, told, _ = run(mouse_sdk, "viewpixx", keys=AUTO_KEYS, advance="auto")
        assert [sampled for _, _, sampled, _ in told] == [1, 2, 3, 4, 5]

    def test_a_target_accepted_again_after_back_is_told_once(self, mouse_sdk, backend):  # noqa: F811
        keys = [GUIDE, (0.8, "space"), (1.5, "space"), (2.2, "backspace")] + [
            (2.9 + 0.7 * i, "space") for i in range(4)
        ]
        result, told, _ = run(mouse_sdk, backend, keys=keys)
        assert not result.aborted
        assert [index for index, *_ in told] == [1, 2, 3, 4, 5]

    def test_no_hook_is_the_walk_it_was(self, mouse_sdk):  # noqa: F811
        clock = FakeClock()
        display = WalkDisplay(clock, 60.0)
        mouse_sdk.state.clock, mouse_sdk.state.window = clock, display.window
        mouse_sdk.state.schedule = list(KEYS)
        tracker = MouseSimTracker(display, SCREEN, clock, mouse_cfg())
        tracker.configure(SCREEN, clock)
        result = tracker.calibrate()
        assert not result.aborted and len(result.shown) == 5


class TestAnAcceptIsToldWhenMeasured:
    """``accept_pays: measured``, what a backend starts with: an accept is
    not told at the press."""

    def test_a_backend_starts_with_measured(self, mouse_sdk):  # noqa: F811
        clock = FakeClock()
        display = WalkDisplay(clock, 60.0)
        tracker = MouseSimTracker(display, SCREEN, clock, mouse_cfg())
        assert tracker._accept_pays == "measured"
        cfg = EyeTrackerConfig(backend="viewpixx", calibration_type="HV5")
        assert ViewPixxTracker(cfg, display, SCREEN, clock)._accept_pays == "measured"

    def test_the_trackpixx3_tells_an_accept_once_the_device_has_sampled_it(self, mouse_sdk):  # noqa: F811
        result, told, _ = run(mouse_sdk, "viewpixx", keys=KEYS, accept_pays="measured")
        assert result.ok
        assert [(index, how) for index, how, *_ in told] == [(i, "manual") for i in range(1, 6)]
        # Target k is told with k targets sampled, its own among them: after
        # the press, not at it.
        assert [sampled for _, _, sampled, _ in told] == [1, 2, 3, 4, 5]

    def test_the_trackpixx3_tells_a_target_accepted_again_after_back_once(self, mouse_sdk):  # noqa: F811
        keys = [GUIDE, (0.8, "space"), (1.5, "space"), (2.2, "backspace")] + [
            (2.9 + 0.7 * i, "space") for i in range(4)
        ]
        result, told, _ = run(mouse_sdk, "viewpixx", keys=keys, accept_pays="measured")
        assert not result.aborted
        assert [index for index, *_ in told] == [1, 2, 3, 4, 5]

    def test_the_mouse_stand_in_tells_no_accept(self, mouse_sdk):  # noqa: F811
        # Nothing is sampled there to tell it by: as before accepts were told.
        result, told, _ = run(mouse_sdk, "mouse_sim", keys=KEYS, accept_pays="measured")
        assert not result.aborted and len(result.shown) == 5
        assert told == []

    def test_the_routine_is_told_as_it_is_at_the_press(self, mouse_sdk, backend):  # noqa: F811
        at_press = run(mouse_sdk, backend, keys=AUTO_KEYS, advance="auto")[1]
        measured = run(mouse_sdk, backend, keys=AUTO_KEYS, advance="auto", accept_pays="measured")[
            1
        ]
        assert measured == at_press
        assert [(index, how) for index, how, *_ in measured] == [(i, "auto") for i in range(1, 6)]

    def test_a_skipped_target_is_not_told(self, mouse_sdk):  # noqa: F811
        keys = [GUIDE, (0.8, "space"), (1.5, "s")] + [(2.2 + 0.7 * i, "space") for i in range(4)]
        result, told, _ = run(mouse_sdk, "viewpixx", keys=keys, accept_pays="measured")
        assert not result.aborted
        # Five tellings for five targets: the skip itself tells nothing, and
        # the target that comes back is told once, when it is sampled.
        assert sorted(index for index, *_ in told) == [1, 2, 3, 4, 5]
        assert len(told) == 5


class TestSkip:
    def test_a_skipped_target_is_untold_and_comes_back_after_the_others(
        self,
        mouse_sdk,  # noqa: F811
        backend,
    ):
        # Skip the second target; accept the other four, then it.
        keys = [GUIDE, (0.8, "space"), (1.5, "s")] + [(2.2 + 0.7 * i, "space") for i in range(4)]
        result, told, _ = run(mouse_sdk, backend, keys=keys)
        assert not result.aborted
        assert [index for index, *_ in told] == [1, 3, 4, 5, 2]
        shown = [s.target_px for s in result.shown]
        assert len(shown) == 6 and shown[1] == shown[5]
        assert [s.skipped for s in result.shown] == [False, True, False, False, False, False]
        record = target_record(result.target_style, result.shown)
        assert record["targets_shown"][1]["skipped"] is True
        assert "skipped" not in record["targets_shown"][0]

    def test_the_trackpixx3_samples_every_target_once(self, mouse_sdk):  # noqa: F811
        keys = [GUIDE, (0.8, "s")] + [(1.5 + 0.7 * i, "space") for i in range(5)]
        result, told, _ = run(mouse_sdk, "viewpixx", keys=keys)
        assert result.ok
        points = [(x, y) for x, y, _ in mouse_sdk.device.calibration_points]
        assert len(points) == 5 and len(set(points)) == 5
        assert mouse_sdk.device.finished_calibration
        assert [index for index, *_ in told] == [2, 3, 4, 5, 1]

    def test_a_walk_stopped_after_a_skip_paid_nothing_for_it(self, mouse_sdk, backend):  # noqa: F811
        keys = [GUIDE, (0.8, "s"), (1.5, "escape")]
        result, told, _ = run(mouse_sdk, backend, keys=keys)
        assert result.aborted and told == []


class TestNewPicture:
    def test_the_next_picture_goes_on_the_target_where_it_is(
        self,
        mouse_sdk,  # noqa: F811
        named_pictures,  # noqa: F811
        backend,
    ):
        keys = [GUIDE, (0.4, "n"), (0.6, "n")] + [(1.3 + 0.7 * i, "space") for i in range(5)]
        result, told, _ = run(mouse_sdk, backend, keys=keys, **PICTURES)
        assert not result.aborted
        # Nothing was accepted or told by N; each target once, at its SPACE.
        assert [index for index, *_ in told] == [1, 2, 3, 4, 5]
        assert told[0][3] == pytest.approx(1.3, abs=0.02)
        shown = result.shown
        assert len(shown) == 7
        assert shown[0].target_px == shown[1].target_px == shown[2].target_px
        assert [s.new_picture for s in shown] == [False, True, True] + [False] * 4
        # The listed pictures go round in order, the new ones included.
        assert [s.image for s in shown] == [
            "food_1",
            "monkey_7",
            "tree_1",
            "food_1",
            "monkey_7",
            "tree_1",
            "food_1",
        ]
        record = target_record(result.target_style, shown)
        assert [row.get("new_picture", False) for row in record["targets_shown"]][:3] == [
            False,
            True,
            True,
        ]

    def test_the_session_seed_decides_the_new_picture(
        self,
        mouse_sdk,  # noqa: F811
        named_pictures,  # noqa: F811
        backend,
    ):
        keys = [GUIDE, (0.4, "n")] + [(1.3 + 0.7 * i, "space") for i in range(5)]

        def images(seed: int) -> list[str]:
            result, _, _ = run(
                mouse_sdk,
                backend,
                keys=keys,
                rng=named_stream(seed, "calibration_target"),
                appearance="random_images",
            )
            return [s.image for s in result.shown]

        first = images(11)
        assert len(first) == 6 and first[0] != first[1]
        assert images(11) == first
        assert images(12) != first

    def test_a_standard_target_ignores_it(self, mouse_sdk, backend, caplog):  # noqa: F811
        keys = [GUIDE, (0.4, "n")] + [(1.3 + 0.7 * i, "space") for i in range(5)]
        with caplog.at_level("INFO"):
            result, told, _ = run(mouse_sdk, backend, keys=keys)
        assert not result.aborted and len(result.shown) == 5
        assert "new picture ignored" in caplog.text


class TestTheKnockingRingStopsWhenTheTargetIsAccepted:
    def test_a_manual_accept_stops_it_and_the_time_is_recorded(self, mouse_sdk, backend):  # noqa: F811
        # Two seconds a target: one knock (at 1 s) before each SPACE.
        keys = [GUIDE] + [(0.05 + 2.0 * (i + 1), "space") for i in range(5)]
        result, told, knocks = run(mouse_sdk, backend, keys=keys, motion="ring_knock")
        assert not result.aborted
        assert result.target_style.endswith("until fixated")
        stops = [s.motion_stopped_t for s in result.shown]
        assert all(stop is not None for stop in stops)
        for stop, (press, _) in zip(stops, keys[1:], strict=True):
            # A calibration has no gaze position to see the eye on the target
            # by, on either tracker: the accept stops it. The TRACKPixx3's
            # fixation check passed long before (the eye was in the image and
            # still), and that is not gaze on the target.
            assert stop == pytest.approx(press, abs=0.05)
        assert [s.motion_stopped_by for s in result.shown] == ["accepted"] * 5
        assert knocks.plays == 5

    def test_the_routines_accept_stops_it(self, mouse_sdk, backend):  # noqa: F811
        result, told, _ = run(
            mouse_sdk, backend, keys=AUTO_KEYS, advance="auto", motion="ring_knock"
        )
        assert not result.aborted
        assert all(s.motion_stopped_t is not None for s in result.shown)
        assert [how for _, how, *_ in told] == ["auto"] * 5
        assert [s.motion_stopped_by for s in result.shown] == ["accepted"] * 5

    def test_a_shrinking_ring_runs_through_the_walk(self, mouse_sdk, backend):  # noqa: F811
        result, told, _ = run(mouse_sdk, backend, keys=KEYS, motion="ring_shrink")
        assert not result.aborted and len(told) == 5
        assert all(s.motion_stopped_t is None for s in result.shown)
        assert "ring shrinking 2.5-1x at 3 Hz" in result.target_style
