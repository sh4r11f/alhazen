"""Validation and drift correction (devices/eyetracker/procedures.py).

The procedures are generic over the ``EyeTracker`` protocol, so they are
tested here against a subject who looks wherever the target is — plus a
chosen offset, a blink or two, some jitter — with a scripted experimenter
pressing keys at chosen session times. FakeDisplay's flips advance the
FakeClock one frame at a time, so every timing in the walk is exact.

Coordinates are checked deliberately: the walk converts screen-px gaze to
centered px the way the input provider does, and a mistake there would show
up as a validation that "passes" while every fixation window is off.
"""

from __future__ import annotations

import logging
import math

import pytest

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker.procedures import (
    ABORT_KEY,
    ACCEPT_KEYS,
    NEW_PICTURE_KEY,
    PROCEDURE_KEYS,
    PROCEDURE_TRIAL_INDEX,
    REDO_KEY,
    SKIP_KEY,
    DriftResult,
    GazeCorrection,
    ProcedureTiming,
    TargetError,
    ValidationResult,
    drift_correct,
    validate,
    validation_targets,
)
from alhazen.devices.eyetracker.protocol import EyeTracker, GazeSample
from alhazen.devices.eyetracker.scripted import ScriptedTracker
from alhazen.devices.eyetracker.viewpixx import calibration_targets
from alhazen.testing import FakeClock, FakeDisplay, FakeStimulus
from support import FRAME_S, SCREEN

# Short enough that a five-target walk is a few hundred frames; long enough
# that settle, sample and the frame period are clearly distinct.
FAST = ProcedureTiming(settle_s=0.1, sample_s=0.1, stable_deg=1.0, timeout_s=1.0)


class Subject:
    """Where the fake subject is looking: the target on screen, plus an
    offset in centered px, unless they are blinking. Shared between the
    target factory (which learns what is on screen) and the tracker."""

    def __init__(self) -> None:
        self.target = (0.0, 0.0)
        self.offset_px = (0.0, 0.0)
        self.blink = False
        # Called per read to perturb the position — jitter, a drifting eye.
        self.perturb = lambda t: (0.0, 0.0)
        self.shown: list[tuple[float, float]] = []

    def make_target(self, position: tuple[float, float]) -> FakeStimulus:
        self.target = position
        self.shown.append(position)
        return FakeStimulus("target")


class FollowingTracker(ScriptedTracker):
    """A tracker whose gaze is wherever the Subject looks, in SCREEN px, on
    the session clock — so the walk's conversion is exercised, not assumed."""

    def __init__(self, subject: Subject, clock: FakeClock) -> None:
        super().__init__([], clock)
        self.subject = subject

    def get_gaze(self) -> GazeSample | None:
        t = self._clock.now()
        # perturb() runs first: it is where a test scripts a blink by time.
        jx, jy = self.subject.perturb(t)
        if self.subject.blink:
            return None
        cx = self.subject.target[0] + self.subject.offset_px[0] + jx
        cy = self.subject.target[1] + self.subject.offset_px[1] + jy
        gx, gy = SCREEN.centered_to_screen(cx, cy)
        return GazeSample(gx=gx, gy=gy, t=t)


class Experimenter:
    """Keys pressed at session times: ``press(t, key)`` queues one, and the
    walk's poll sees it on the first frame at or after ``t``."""

    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self._pending: list[tuple[float, str]] = []
        self.polls = 0

    def press(self, t: float, key: str) -> None:
        self._pending.append((t, key))

    def poll(self) -> list[str]:
        self.polls += 1
        now = self._clock.now()
        due = [key for t, key in self._pending if t <= now]
        self._pending = [(t, key) for t, key in self._pending if t > now]
        return due


class Rig:
    """Everything one procedure call needs, built around one clock."""

    def __init__(self, **cfg_kwargs) -> None:
        self.clock = FakeClock()
        self.display = FakeDisplay(self.clock, FRAME_S)
        self.subject = Subject()
        self.tracker = FollowingTracker(self.subject, self.clock)
        self.experimenter = Experimenter(self.clock)
        self.cfg = EyeTrackerConfig(backend="scripted", **cfg_kwargs)
        self.correction = GazeCorrection()

    def validate(self, **kwargs) -> ValidationResult:
        kwargs.setdefault("timing", FAST)
        kwargs.setdefault("correction", self.correction)
        kwargs.setdefault("make_target", self.subject.make_target)
        return validate(
            self.tracker,
            self.display,
            SCREEN,
            self.clock,
            self.cfg,
            poll_keys=self.experimenter.poll,
            **kwargs,
        )

    def drift_correct(self, **kwargs) -> DriftResult:
        kwargs.setdefault("timing", FAST)
        kwargs.setdefault("make_target", self.subject.make_target)
        return drift_correct(
            self.tracker,
            self.display,
            SCREEN,
            self.clock,
            self.cfg,
            self.correction,
            poll_keys=self.experimenter.poll,
            **kwargs,
        )

    def accept_each_target(self, n: int, *, every_s: float = 0.5, first_at: float = 0.3) -> None:
        """A manual-mode experimenter who presses SPACE once per target."""
        for i in range(n):
            self.experimenter.press(first_at + i * every_s, "space")


class TestKeys:
    def test_the_three_roles_are_the_calibration_walks(self):
        assert "space" in ACCEPT_KEYS
        assert REDO_KEY == "backspace"
        assert ABORT_KEY == "escape"
        # ...and the two that leave a target or change its picture.
        assert (SKIP_KEY, NEW_PICTURE_KEY) == ("s", "n")
        assert set(PROCEDURE_KEYS) == {
            *ACCEPT_KEYS,
            REDO_KEY,
            ABORT_KEY,
            SKIP_KEY,
            NEW_PICTURE_KEY,
        }


class TestValidationTargets:
    def test_a_self_driven_layout_is_the_calibrations_own_grid(self):
        cfg = EyeTrackerConfig(backend="scripted", calibration_type="HV9", calibration_area=0.8)
        assert validation_targets(cfg, SCREEN) == calibration_targets("HV9", SCREEN, 0.8)

    def test_a_host_owned_layout_falls_back_to_hv5_and_says_so(self, caplog):
        cfg = EyeTrackerConfig(backend="eyelink", calibration_type="H3")
        with caplog.at_level(logging.INFO):
            targets = validation_targets(cfg, SCREEN)
        assert targets == calibration_targets("HV5", SCREEN, cfg.calibration_area)
        assert "validating over HV5" in caplog.text


class TestManualValidation:
    def test_a_perfect_subject_passes_with_zero_error(self):
        rig = Rig(calibration_type="HV5")
        rig.accept_each_target(5)
        result = rig.validate()
        assert not result.aborted
        assert len(result.targets) == 5
        assert result.n_missed == 0
        assert result.max_error_deg == pytest.approx(0.0)
        assert result.accepted
        assert result.advance == "manual"
        assert result.t == rig.clock.now()
        # Every target was shown, in the calibration's order.
        assert rig.subject.shown == validation_targets(rig.cfg, SCREEN)

    def test_the_error_is_the_offset_in_degrees(self):
        rig = Rig(calibration_type="HV5", accuracy_max_deg=1.0)
        rig.subject.offset_px = (SCREEN.deg2px(0.5), 0.0)  # half a degree right
        rig.accept_each_target(5)
        result = rig.validate()
        assert result.mean_error_deg == pytest.approx(0.5)
        assert result.max_error_deg == pytest.approx(0.5)
        assert result.accepted
        # The gaze reported is in centered px, beside the target it was on.
        first = result.targets[0]
        assert first.gaze_px == pytest.approx((SCREEN.deg2px(0.5), 0.0))
        assert first.n_samples > 0

    def test_an_error_over_the_threshold_fails(self, caplog):
        rig = Rig(calibration_type="HV5", accuracy_max_deg=1.0)
        rig.subject.offset_px = (0.0, SCREEN.deg2px(1.5))
        rig.accept_each_target(5)
        with caplog.at_level(logging.WARNING):
            result = rig.validate()
        assert not result.accepted
        assert "FAILED" in result.summary()
        assert "FAILED" in caplog.text  # loud, not just returned

    def test_the_worst_target_has_a_limit_of_its_own(self):
        """Four targets at 0.2° and one corner at 2.5° average to 0.66°,
        under a 1° limit — and the validation still FAILS, because the corner
        that target stands for is past the 2° worst-target limit."""
        rig = Rig(calibration_type="HV5", accuracy_max_deg=1.0)

        def off_on_the_last(position: tuple[float, float]) -> FakeStimulus:
            fifth = len(rig.subject.shown) == 4
            rig.subject.offset_px = (SCREEN.deg2px(2.5 if fifth else 0.2), 0.0)
            return rig.subject.make_target(position)

        rig.accept_each_target(5)
        result = rig.validate(make_target=off_on_the_last)
        assert result.n_missed == 0
        assert result.mean_error_deg == pytest.approx(0.66)
        assert result.max_error_deg == pytest.approx(2.5)
        assert result.mean_error_deg < result.threshold_deg
        assert result.max_error_deg > result.worst_limit_deg
        assert not result.accepted
        assert "FAILED" in result.summary() and "worst 2.50°" in result.summary()

    def test_within_limit_pays_only_accurate_targets_before_the_next_target(self):
        rig = Rig(calibration_type="HV5", accuracy_max_deg=1.0)
        accepted = []

        def mixed_gaze(position: tuple[float, float]) -> FakeStimulus:
            index = len(rig.subject.shown) + 1
            rig.subject.blink = index == 2
            rig.subject.offset_px = (SCREEN.deg2px(2.5) if index == 3 else 0.0, 0.0)
            return rig.subject.make_target(position)

        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(0.8, "space")  # no eye: not taken
        rig.experimenter.press(0.9, "s")
        for at in (1.4, 1.9, 2.4):
            rig.experimenter.press(at, "space")
        result = rig.validate(
            make_target=mixed_gaze,
            on_target_accepted=lambda index, how: accepted.append((index, len(rig.subject.shown))),
            pays="within_limit",
        )
        assert not result.accepted
        assert result.n_missed == 1 and result.targets[1].skipped
        # The third was measured and taken, and is over the limit: not paid.
        assert result.targets[2].error_deg == pytest.approx(2.5)
        assert accepted == [(1, 1), (4, 4), (5, 5)]

    def test_an_accept_while_the_eye_moves_is_not_taken_and_the_next_is(self, caplog):
        """SPACE as the subject moves takes nothing: the window before it
        has the move in it. The next SPACE, with the eye still, takes the
        fixation after the move and none of what came before."""
        rig = Rig(calibration_type="HV5")
        paid: list[tuple[int, str, float]] = []

        def move_late(t: float) -> tuple[float, float]:
            # 5° off until 0.25 s, on target from then on.
            return (SCREEN.deg2px(5.0), 0.0) if t < 0.25 else (0.0, 0.0)

        rig.subject.perturb = move_late
        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(0.45, "space")
        with caplog.at_level(logging.INFO):
            result = rig.validate(
                targets=[(0.0, 0.0)],
                on_target_accepted=lambda i, how: paid.append((i, how, rig.clock.now())),
                accept_pays="press",
            )
        assert "accept not taken (the eye is not holding still" in caplog.text
        assert result.targets[0].error_deg == pytest.approx(0.0)
        # Paid once, at the second press, and the walk went on there.
        assert [(i, how) for i, how, _ in paid] == [(1, "manual")]
        assert paid[0][2] == pytest.approx(0.45, abs=2 * FRAME_S)
        assert rig.clock.now() == pytest.approx(0.45, abs=2 * FRAME_S)

    def test_the_window_is_the_sample_before_the_accept(self):
        # The subject leaves the target as the experimenter accepts: what is
        # measured is the fixation they saw, before SPACE, and the walk does
        # not wait for anything after it.
        rig = Rig(calibration_type="HV5")

        def leave(t: float) -> tuple[float, float]:
            return (SCREEN.deg2px(3.0), 0.0) if t >= 0.32 else (0.0, 0.0)

        rig.subject.perturb = leave
        rig.experimenter.press(0.3, "space")
        result = rig.validate(targets=[(0.0, 0.0)])
        assert result.targets[0].error_deg == pytest.approx(0.0)
        assert rig.clock.now() == pytest.approx(0.3, abs=2 * FRAME_S)

    def test_paid_when_measured_the_window_is_the_sample_after_the_accept(self):
        # With accept_pays: measured, the accept is taken on the
        # fixation before it, and what is measured, and then paid, is the
        # window of gaze that follows it.
        rig = Rig(calibration_type="HV5")
        paid: list[tuple[int, str, float]] = []

        def leave(t: float) -> tuple[float, float]:
            return (SCREEN.deg2px(3.0), 0.0) if t >= 0.32 else (0.0, 0.0)

        rig.subject.perturb = leave
        rig.experimenter.press(0.3, "space")
        result = rig.validate(
            targets=[(0.0, 0.0)],
            on_target_accepted=lambda i, how: paid.append((i, how, rig.clock.now())),
            accept_pays="measured",
        )
        assert result.targets[0].error_deg == pytest.approx(3.0, abs=0.5)
        assert [(i, how) for i, how, _ in paid] == [(1, "manual")]
        # A full window (sample_s) after the press, not at it.
        assert paid[0][2] == pytest.approx(0.3 + FAST.sample_s, abs=3 * FRAME_S)

    def test_paid_when_measured_an_accept_while_the_eye_moves_is_still_not_taken(self, caplog):
        rig = Rig(calibration_type="HV5")
        paid: list[int] = []
        rig.subject.perturb = lambda t: (SCREEN.deg2px(5.0) if t < 0.25 else 0.0, 0.0)
        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(0.6, "escape")
        with caplog.at_level(logging.INFO):
            result = rig.validate(
                targets=[(0.0, 0.0)],
                on_target_accepted=lambda i, how: paid.append(i),
                accept_pays="measured",
            )
        assert "accept not taken (the eye is not holding still" in caplog.text
        assert paid == [] and result.aborted

    def test_an_accept_during_the_settle_is_not_taken(self, caplog):
        # SPACE the instant the target appears: there is no fixation on it
        # yet. The window starts only once the settle time has passed, so
        # the saccade is in no measurement.
        rig = Rig(calibration_type="HV5")

        def landing(t: float) -> tuple[float, float]:
            # Off by 5° until the settle ends, on target after.
            return (SCREEN.deg2px(5.0), 0.0) if t < FAST.settle_s else (0.0, 0.0)

        rig.subject.perturb = landing
        rig.experimenter.press(0.0, "space")
        rig.experimenter.press(0.3, "space")
        with caplog.at_level(logging.INFO):
            result = rig.validate(targets=[(0.0, 0.0)])
        assert "accept not taken (no full window of gaze on the target yet)" in caplog.text
        assert result.targets[0].error_deg == pytest.approx(0.0)
        # And the window is a full sample_s long.
        assert result.targets[0].n_samples >= round(FAST.sample_s / FRAME_S) - 1

    def test_a_blink_inside_the_window_is_dropped_not_fatal(self):
        rig = Rig(calibration_type="HV5")
        blink_frames = {"n": 0}

        def blink_once(t: float) -> tuple[float, float]:
            # One frame of no eye in the middle of the window.
            if 0.15 <= t < 0.15 + FRAME_S and blink_frames["n"] == 0:
                blink_frames["n"] += 1
                rig.subject.blink = True
            else:
                rig.subject.blink = False
            return (0.0, 0.0)

        rig.subject.perturb = blink_once
        rig.experimenter.press(0.22, "space")
        result = rig.validate(targets=[(0.0, 0.0)])
        assert result.targets[0].error_deg == pytest.approx(0.0)
        assert result.accepted

    def test_no_gaze_at_all_takes_no_accept_and_skipped_is_a_failed_validation(self, caplog):
        rig = Rig(calibration_type="HV5")
        rig.subject.blink = True
        paid: list[int] = []
        said: list[str] = []
        for i in range(5):
            rig.experimenter.press(0.3 + i * 0.5, "space")  # not taken
            rig.experimenter.press(0.4 + i * 0.5, "s")
        with caplog.at_level(logging.INFO):
            result = rig.validate(
                on_target_accepted=lambda index, how: paid.append(index),
                progress=lambda stage, detail: said.append(detail),
            )
        assert caplog.text.count("accept not taken (no new gaze sample in the window)") == 5
        assert any("ACCEPT NOT TAKEN: no new gaze sample in the window" in d for d in said)
        assert paid == []
        # Each target stayed up until it was skipped.
        assert len(rig.subject.shown) == 5
        assert result.n_missed == 5
        assert result.mean_error_deg is None
        assert not result.accepted
        assert "no target measured" in result.summary()
        assert all(t.gaze_px is None and t.n_samples == 0 for t in result.targets)

    def test_one_missed_target_fails_even_when_the_rest_are_perfect(self):
        rig = Rig(calibration_type="HV5")
        # The subject blinks through the whole of the third target.
        rig.subject.perturb = lambda t: (0.0, 0.0)

        def blink_third(position: tuple[float, float]) -> FakeStimulus:
            rig.subject.blink = len(rig.subject.shown) == 2
            return rig.subject.make_target(position)

        for at in (0.3, 0.8, 1.3, 1.9, 2.4):
            rig.experimenter.press(at, "space")  # the third: not taken
        rig.experimenter.press(1.4, "s")
        result = rig.validate(make_target=blink_third)
        assert result.n_missed == 1
        assert result.max_error_deg == pytest.approx(0.0)
        assert not result.accepted
        assert "1 target(s) missed" in result.summary()

    def test_escape_keeps_what_was_measured_and_gives_no_verdict(self, caplog):
        rig = Rig(calibration_type="HV5")
        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(0.8, "space")
        rig.experimenter.press(1.3, "escape")
        with caplog.at_level(logging.WARNING):
            result = rig.validate()
        assert result.aborted
        assert len(result.targets) == 2
        assert not result.accepted
        assert "aborted after 2 target(s)" in result.summary()
        assert "aborted by the experimenter at target 3" in caplog.text
        assert len(rig.subject.shown) == 3

    def test_backspace_remeasures_the_previous_target(self):
        rig = Rig(calibration_type="HV5")
        rig.experimenter.press(0.3, "space")  # target 1
        rig.experimenter.press(0.8, "space")  # target 2
        rig.experimenter.press(1.2, "backspace")  # on target 3: back to target 2
        rig.experimenter.press(1.5, "space")  # target 2 again
        rig.experimenter.press(2.0, "space")  # 3
        rig.experimenter.press(2.5, "space")  # 4
        rig.experimenter.press(3.0, "space")  # 5
        accepted = []
        result = rig.validate(on_target_accepted=lambda index, how: accepted.append(index))
        grid = validation_targets(rig.cfg, SCREEN)
        assert rig.subject.shown == [grid[0], grid[1], grid[2], grid[1], grid[2], grid[3], grid[4]]
        assert [t.target_px for t in result.targets] == grid
        assert result.accepted
        assert accepted == [1, 2, 3, 4, 5]

    def test_backspace_on_the_first_target_stays_on_it(self):
        rig = Rig(calibration_type="HV5")
        rig.experimenter.press(0.1, "backspace")
        rig.accept_each_target(5, first_at=0.4)
        result = rig.validate()
        grid = validation_targets(rig.cfg, SCREEN)
        assert rig.subject.shown[:2] == [grid[0], grid[0]]
        assert len(result.targets) == 5

    def test_keys_are_read_case_insensitively(self):
        rig = Rig(calibration_type="HV5")
        for i in range(5):
            rig.experimenter.press(0.3 + i * 0.5, "SPACE")
        assert rig.validate().accepted

    def test_return_accepts_too(self):
        rig = Rig(calibration_type="HV5")
        for i in range(5):
            rig.experimenter.press(0.3 + i * 0.5, "return")
        assert rig.validate().accepted


class TestAutoValidation:
    def test_a_steady_subject_is_measured_without_a_key(self):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        result = rig.validate()
        assert result.advance == "auto"
        assert len(result.targets) == 5
        assert result.accepted
        assert rig.experimenter.polls > 0  # keys were still being read

    def test_the_advance_can_be_overridden_per_call(self):
        rig = Rig(calibration_type="HV5", calibration_advance="manual")
        result = rig.validate(advance="auto")
        assert result.advance == "auto" and result.accepted

    def test_a_subject_who_never_settles_times_out_as_missed(self, caplog):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        # Two degrees of jitter, every frame: no window is ever stable.
        flip = {"sign": 1.0}

        def jitter(t: float) -> tuple[float, float]:
            flip["sign"] = -flip["sign"]
            return (flip["sign"] * SCREEN.deg2px(2.0), 0.0)

        rig.subject.perturb = jitter
        with caplog.at_level(logging.WARNING):
            result = rig.validate(targets=[(0.0, 0.0)])
        assert result.n_missed == 1
        assert not result.accepted
        assert "no stable fixation within 1.0 s" in caplog.text
        # It gave up at the timeout, not before and not much after.
        assert rig.clock.now() == pytest.approx(FAST.timeout_s, abs=2 * FRAME_S)

    def test_the_settle_is_respected_before_the_first_window(self):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        rig.validate(targets=[(0.0, 0.0)])
        assert rig.clock.now() >= FAST.settle_s + FAST.sample_s * 0.9

    def test_space_takes_the_window_as_it_stands_under_within_limit(self):
        """A subject who is usable but never still enough for auto (±1.5° of
        jitter, over the 1° stability rule) would time out as missed at 1 s;
        SPACE at 0.5 s takes the full window that is there, jitter and all,
        where the target is paid by its error (``within_limit``)."""
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        rig.subject.offset_px = (SCREEN.deg2px(2.0), 0.0)
        step = {"n": 0}

        def jitter(t: float) -> tuple[float, float]:
            # Below, on, above, below, ...: the median of any window is on.
            step["n"] += 1
            return (0.0, (step["n"] % 3 - 1) * SCREEN.deg2px(1.5))

        rig.subject.perturb = jitter
        rig.experimenter.press(0.5, "space")
        result = rig.validate(targets=[(0.0, 0.0)], pays="within_limit")
        assert result.n_missed == 0
        # Accepted when SPACE was pressed, not at the timeout.
        assert rig.clock.now() == pytest.approx(0.5, abs=2 * FRAME_S)
        # The median of the window: the 2° offset, with the jitter left out
        # to within a sample's worth.
        assert result.targets[0].error_deg == pytest.approx(2.0, abs=0.4)
        assert result.targets[0].n_samples >= round(FAST.sample_s / FRAME_S)

    def test_space_on_an_eye_that_is_not_still_takes_and_pays_nothing(self, caplog):
        """The same subject where a fixation is what is paid: SPACE is no
        fixation's evidence, so it takes nothing, pays nothing and says so;
        the target times out as missed."""
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        step = {"n": 0}
        paid: list[int] = []
        said: list[str] = []

        def jitter(t: float) -> tuple[float, float]:
            step["n"] += 1
            return (0.0, (step["n"] % 3 - 1) * SCREEN.deg2px(1.5))

        rig.subject.perturb = jitter
        rig.experimenter.press(0.5, "space")
        with caplog.at_level(logging.INFO):
            result = rig.validate(
                targets=[(0.0, 0.0)],
                on_target_accepted=lambda index, how: paid.append(index),
                progress=lambda stage, detail: said.append(detail),
            )
        assert "accept not taken (no stable fixation on the target yet)" in caplog.text
        assert any("ACCEPT NOT TAKEN" in d for d in said)
        assert result.n_missed == 1 and paid == []
        assert rig.clock.now() >= FAST.timeout_s

    def test_an_accept_before_a_full_window_is_ignored_and_says_so(self, caplog):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        rig.experimenter.press(0.0, "space")  # too early: no window yet
        with caplog.at_level(logging.INFO):
            result = rig.validate(targets=[(0.0, 0.0)])
        assert "accept not taken (no stable fixation on the target yet)" in caplog.text
        # The steady subject was then measured by auto mode as usual.
        assert result.accepted
        assert rig.clock.now() >= FAST.settle_s + FAST.sample_s * 0.9

    def test_a_blink_restarts_the_rolling_window(self):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        seen = {"blink_at": None}

        def blink_late(t: float) -> tuple[float, float]:
            # The eye vanishes just as the first window would have closed.
            if 0.18 <= t < 0.18 + FRAME_S:
                rig.subject.blink = True
                seen["blink_at"] = t
            else:
                rig.subject.blink = False
            return (0.0, 0.0)

        rig.subject.perturb = blink_late
        result = rig.validate(targets=[(0.0, 0.0)])
        assert seen["blink_at"] is not None
        assert result.accepted
        # Every sample in the accepted window came after the blink.
        assert rig.clock.now() > 0.18 + FAST.sample_s * 0.9

    def test_escape_aborts_auto_mode_too(self):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        rig.experimenter.press(0.05, "escape")
        result = rig.validate()
        assert result.aborted and result.targets == ()


class TestRecordingSegment:
    def test_a_procedure_opens_its_own_segment_under_trial_zero(self):
        rig = Rig(calibration_type="HV5")
        rig.accept_each_target(5)
        rig.validate()
        assert rig.tracker.trials_started == [(PROCEDURE_TRIAL_INDEX, "validation")]
        assert not rig.tracker.is_recording()  # closed again

    def test_a_segment_already_open_is_left_alone(self):
        rig = Rig(calibration_type="HV5")
        rig.tracker.start_trial(7, "ok")
        rig.accept_each_target(5)
        rig.validate()
        assert rig.tracker.trials_started == [(7, "ok")]
        assert rig.tracker.is_recording()  # not ours to close

    def test_the_screen_is_cleared_afterwards_even_on_abort(self):
        rig = Rig(calibration_type="HV5")
        rig.experimenter.press(0.05, "escape")
        flips_before = rig.display.flip_count
        rig.validate()
        assert rig.display.flip_count > flips_before
        assert not rig.tracker.is_recording()


class TestProgress:
    def test_the_hook_hears_every_target_at_most_twice_a_second(self):
        rig = Rig(calibration_type="HV5")
        reports: list[tuple[str, str]] = []
        rig.accept_each_target(5, every_s=1.0)
        rig.validate(progress=lambda stage, detail: reports.append((stage, detail)))
        stages = {stage for stage, _ in reports}
        assert stages == {"validating"}
        details = [detail for _, detail in reports]
        assert details[0] == "target 1 of 5"
        assert details[-1] == "target 5 of 5"
        assert len(reports) <= 2 * 5 * 1.0 + 5  # throttled: ~2 Hz per target


class TestGazeCorrection:
    def test_nothing_applied_is_the_identity(self):
        correction = GazeCorrection()
        assert not correction.active
        assert correction.apply((10.0, -5.0)) == (10.0, -5.0)
        assert correction.t is None

    def test_shifts_accumulate_and_reset(self):
        correction = GazeCorrection()
        correction.shift_by(3.0, -1.0, t=1.0)
        correction.shift_by(1.0, 1.0, t=2.0)
        assert correction.offset == (4.0, 0.0)
        assert correction.active
        assert correction.apply((0.0, 0.0)) == (4.0, 0.0)
        assert correction.t == 2.0
        correction.reset(t=3.0)
        assert correction.offset == (0.0, 0.0)
        assert not correction.active
        assert correction.t == 3.0


class TestDriftCorrection:
    def test_a_small_offset_is_applied(self, caplog):
        rig = Rig(drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.deg2px(1.0), -SCREEN.deg2px(0.5))
        rig.experimenter.press(0.3, "space")
        with caplog.at_level(logging.INFO):
            result = rig.drift_correct()
        assert result.applied
        assert result.offset_deg == pytest.approx(math.hypot(1.0, 0.5))
        # target − gaze: the shift that puts the reported gaze on the target.
        assert result.offset_px == pytest.approx((-SCREEN.deg2px(1.0), SCREEN.deg2px(0.5)))
        assert rig.correction.offset == pytest.approx(result.offset_px)
        assert rig.correction.t == result.t
        assert "applied" in caplog.text
        assert rig.subject.shown == [(0.0, 0.0)]

    def test_the_correction_is_measured_through_itself(self):
        # A second drift correction sees the residual, not the whole offset:
        # the walk reads gaze the way the input provider does, corrected.
        rig = Rig(drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.deg2px(1.0), 0.0)
        rig.experimenter.press(0.3, "space")
        rig.drift_correct()
        rig.experimenter.press(rig.clock.now() + 0.3, "space")
        second = rig.drift_correct()
        assert second.offset_deg == pytest.approx(0.0, abs=1e-9)
        assert rig.correction.offset == pytest.approx((-SCREEN.deg2px(1.0), 0.0))

    def test_a_validation_after_a_correction_sees_the_corrected_gaze(self):
        rig = Rig(calibration_type="HV5", drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.deg2px(1.0), 0.0)
        rig.experimenter.press(0.3, "space")
        rig.drift_correct()
        t0 = rig.clock.now()
        for i in range(5):
            rig.experimenter.press(t0 + 0.3 + i * 0.5, "space")
        result = rig.validate()
        assert result.max_error_deg == pytest.approx(0.0, abs=1e-9)
        assert result.accepted

    def test_an_offset_too_large_is_refused_and_leaves_the_correction_alone(self, caplog):
        rig = Rig(drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.deg2px(4.0), 0.0)
        rig.experimenter.press(0.3, "space")
        with caplog.at_level(logging.WARNING):
            result = rig.drift_correct()
        assert not result.applied
        assert result.offset_deg == pytest.approx(4.0)
        assert "recalibrate" in result.note
        assert "REFUSED" in result.summary()
        assert "REFUSED" in caplog.text
        assert not rig.correction.active

    def test_no_gaze_is_reported_not_applied(self):
        rig = Rig(drift_max_deg=3.0)
        rig.subject.blink = True
        rig.experimenter.press(0.3, "space")
        result = rig.drift_correct()
        assert not result.applied
        assert result.gaze_px is None and result.offset_deg is None
        assert "no gaze measured" in result.summary()
        assert not rig.correction.active

    def test_escape_aborts(self):
        rig = Rig(drift_max_deg=3.0)
        rig.experimenter.press(0.05, "escape")
        result = rig.drift_correct()
        assert not result.applied and result.note == "aborted"

    def test_backspace_measures_again(self):
        rig = Rig(drift_max_deg=3.0)
        rig.experimenter.press(0.05, "backspace")
        rig.experimenter.press(0.4, "space")
        result = rig.drift_correct()
        assert result.applied
        assert rig.subject.shown == [(0.0, 0.0), (0.0, 0.0)]

    def test_auto_mode_needs_no_key(self):
        rig = Rig(drift_max_deg=3.0, calibration_advance="auto")
        rig.subject.offset_px = (0.0, SCREEN.deg2px(0.5))
        result = rig.drift_correct()
        assert result.applied and result.offset_deg == pytest.approx(0.5)

    def test_the_payloads_are_json_shaped(self):
        rig = Rig(calibration_type="HV5", drift_max_deg=3.0)
        rig.experimenter.press(0.3, "space")
        drift = rig.drift_correct().payload()
        assert drift["applied"] is True
        assert drift["target_px"] == [0.0, 0.0]
        assert isinstance(drift["offset_px"], list)
        t0 = rig.clock.now()
        for i in range(5):
            rig.experimenter.press(t0 + 0.3 + i * 0.5, "space")
        validation = rig.validate().payload()
        assert validation["accepted"] is True
        assert validation["n_targets"] == 5
        assert len(validation["targets"]) == 5
        assert isinstance(validation["targets"][0]["target_px"], list)

    def test_a_segment_is_opened_for_the_measurement(self):
        rig = Rig(drift_max_deg=3.0)
        rig.experimenter.press(0.3, "space")
        rig.drift_correct()
        assert rig.tracker.trials_started == [(PROCEDURE_TRIAL_INDEX, "drift correction")]


class FrozenTracker(ScriptedTracker):
    """A stalled link: one sample, delivered once and handed back ever
    after with the time it had — what EyeLink's newest-sample read does
    when nothing new arrives (eyelink.py get_gaze)."""

    def __init__(self, clock: FakeClock, centered: tuple[float, float] = (0.0, 0.0)) -> None:
        gx, gy = SCREEN.centered_to_screen(*centered)
        super().__init__([(0.0, GazeSample(gx=gx, gy=gy, t=0.0))], clock)


class HeldTracker(FollowingTracker):
    """A tracker slower than the display, or briefly stalled: a new sample
    only every ``hold_s``, the last one handed back in between."""

    def __init__(self, subject: Subject, clock: FakeClock, hold_s: float) -> None:
        super().__init__(subject, clock)
        self.hold_s = hold_s
        self._held: GazeSample | None = None

    def get_gaze(self) -> GazeSample | None:
        new = super().get_gaze()
        if new is None:
            return None
        if self._held is None or new.t - self._held.t >= self.hold_s - 1e-9:
            self._held = new
        return self._held


class AnsweringTracker(ScriptedTracker):
    """A TRACKPixx3 that is alive on USB while its tracking has stopped: the
    position it last measured on every read, stamped with a new read time
    each time, under the one report number (viewpixx.py same_report)."""

    def __init__(self, clock: FakeClock, centered: tuple[float, float] = (0.0, 0.0)) -> None:
        super().__init__([], clock)
        self._at = SCREEN.centered_to_screen(*centered)

    def get_gaze(self) -> GazeSample | None:
        return GazeSample(gx=self._at[0], gy=self._at[1], t=self._clock.now(), seq=7)


# A window long enough that one read in it is 5% of it (21 frames at 60 Hz).
LONG = ProcedureTiming(settle_s=0.1, sample_s=0.35, stable_deg=1.0, timeout_s=2.0)


class TestOnlyFreshSamplesAreMeasurements:
    """B1-01: a read is not a sample. A position handed back again is not
    counted, a stream that stalled is a tracker fault, and a drift shift
    comes only from a fixation that was measured."""

    @pytest.mark.parametrize("advance", ["manual", "auto"])
    def test_one_frozen_sample_fails_validation_as_a_tracker_fault(self, advance, caplog):
        rig = Rig(calibration_type="HV5", calibration_advance=advance)
        rig.tracker = FrozenTracker(rig.clock)
        rig.experimenter.press(0.3, "space")
        result = rig.validate(targets=[(0.0, 0.0)])
        # On the target, on every frame — and one sample, read again and again.
        assert not result.accepted
        assert result.aborted and "same gaze sample" in result.fault
        assert "tracker fault" in result.summary()
        assert result.targets == ()
        assert result.payload()["fault"] == result.fault
        assert "tracker fault" in caplog.text

    @pytest.mark.parametrize("advance", ["manual", "auto"])
    def test_a_frozen_sample_never_applies_a_drift_shift(self, advance):
        rig = Rig(drift_max_deg=3.0, calibration_advance=advance)
        # Two degrees right of the target: a believable drift, if it were one.
        rig.tracker = FrozenTracker(rig.clock, (SCREEN.deg2px(2.0), 0.0))
        rig.experimenter.press(0.3, "space")
        result = rig.drift_correct()
        assert not result.applied
        assert result.offset_px is None and result.gaze_px is None
        assert "same gaze sample" in result.fault
        assert "tracker fault" in result.summary()
        assert not rig.correction.active
        assert rig.correction.offset == (0.0, 0.0)
        assert result.payload()["fault"] == result.fault

    @pytest.mark.parametrize("advance", ["manual", "auto"])
    def test_a_device_that_answers_with_one_report_is_a_stall_too(self, advance):
        # New read times, one report: the time a sample was read does not
        # make it a measurement.
        rig = Rig(calibration_type="HV5", calibration_advance=advance)
        rig.tracker = AnsweringTracker(rig.clock)
        rig.experimenter.press(0.3, "space")
        result = rig.validate(targets=[(0.0, 0.0)])
        assert not result.accepted
        assert result.aborted and "same gaze sample" in result.fault
        assert result.targets == ()

        rig = Rig(drift_max_deg=3.0, calibration_advance=advance)
        rig.tracker = AnsweringTracker(rig.clock, (SCREEN.deg2px(2.0), 0.0))
        rig.experimenter.press(0.3, "space")
        drift = rig.drift_correct()
        assert not drift.applied and drift.offset_px is None
        assert "same gaze sample" in drift.fault
        assert not rig.correction.active and rig.correction.offset == (0.0, 0.0)

    def test_a_frozen_sample_stops_the_walk_at_the_target_it_froze_on(self):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        fresh = rig.tracker
        frozen = FrozenTracker(rig.clock)

        class FreezesLater(FollowingTracker):
            def get_gaze(self) -> GazeSample | None:
                if self._clock.now() < 0.4:
                    return fresh.get_gaze()
                return frozen.get_gaze()

        rig.tracker = FreezesLater(rig.subject, rig.clock)
        result = rig.validate()
        # What was measured before the stall is kept; nothing after it is.
        assert result.fault and result.aborted and not result.accepted
        assert 1 <= len(result.targets) < 5
        assert all(t.error_deg == pytest.approx(0.0) for t in result.targets)

    def test_a_single_valid_sample_in_a_window_of_missing_data_is_a_miss(self, caplog):
        rig = Rig(calibration_type="HV5")
        seen = {"n": 0}

        def one_sample(t: float) -> tuple[float, float]:
            # No eye for the whole window, but for one read in the middle.
            window = 0.3 <= t <= 0.3 + LONG.sample_s + 2 * FRAME_S
            show = window and t >= 0.45 and seen["n"] == 0
            seen["n"] += show
            rig.subject.blink = window and not show
            return (0.0, 0.0)

        rig.subject.perturb = one_sample
        # The accept finds no fixation in the window before it and is not
        # taken; the experimenter skips the target.
        rig.experimenter.press(0.3 + LONG.sample_s, "space")
        rig.experimenter.press(0.3 + LONG.sample_s + FRAME_S, "s")
        with caplog.at_level(logging.INFO):
            result = rig.validate(targets=[(0.0, 0.0)], timing=LONG)
        target = result.targets[0]
        assert seen["n"] == 1
        assert "accept not taken (1 unique gaze sample(s)" in caplog.text
        # That one read was on the target exactly, and is not a measurement.
        assert target.error_deg is None and target.gaze_px is None and target.n_samples == 0
        assert target.n_unique == 1
        assert target.valid_fraction is not None and target.valid_fraction <= 0.05
        assert target.skipped
        assert result.n_missed == 1 and not result.accepted
        record = result.payload()["targets"][0]
        assert record["n_unique_samples"] == 1
        assert record["valid_fraction"] == target.valid_fraction
        assert record["miss_reason"] == target.reason

    def test_the_same_missing_window_applies_no_drift_shift(self):
        rig = Rig(drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.deg2px(1.0), 0.0)
        seen = {"n": 0}

        def one_sample(t: float) -> tuple[float, float]:
            window = 0.3 <= t <= 0.3 + LONG.sample_s + 2 * FRAME_S
            show = window and t >= 0.45 and seen["n"] == 0
            seen["n"] += show
            rig.subject.blink = window and not show
            return (0.0, 0.0)

        rig.subject.perturb = one_sample
        rig.experimenter.press(0.3, "space")
        result = rig.drift_correct(timing=LONG)
        assert not result.applied and not rig.correction.active
        assert result.n_unique == 1
        assert "no gaze measured" in result.summary() and "unique gaze sample" in result.note
        assert result.payload()["n_unique_samples"] == 1

    def test_enough_samples_with_too_little_coverage_is_a_miss(self, caplog):
        # Every other read missing: ten new samples, half the window empty.
        rig = Rig(calibration_type="HV5")
        frame = {"n": 0}

        def every_other(t: float) -> tuple[float, float]:
            frame["n"] += 1
            rig.subject.blink = frame["n"] % 2 == 0
            return (0.0, 0.0)

        rig.subject.perturb = every_other
        rig.experimenter.press(0.6, "space")  # not taken
        rig.experimenter.press(0.6 + FRAME_S, "s")
        with caplog.at_level(logging.INFO):
            result = rig.validate(targets=[(0.0, 0.0)], timing=LONG)
        target = result.targets[0]
        assert target.error_deg is None and target.skipped
        assert target.n_unique >= rig.cfg.validation_min_unique_samples
        assert target.valid_fraction == pytest.approx(0.5, abs=0.06)
        assert "accept not taken (gaze in" in caplog.text and "of the window" in caplog.text

    def test_both_limits_are_the_rigs_to_set(self):
        rig = Rig(
            calibration_type="HV5",
            validation_min_unique_samples=1,
            validation_min_valid_fraction=0.4,
        )
        frame = {"n": 0}

        def every_other(t: float) -> tuple[float, float]:
            frame["n"] += 1
            rig.subject.blink = frame["n"] % 2 == 0
            return (0.0, 0.0)

        rig.subject.perturb = every_other
        rig.experimenter.press(0.6, "space")
        result = rig.validate(targets=[(0.0, 0.0)], timing=LONG)
        assert result.targets[0].error_deg == pytest.approx(0.0)

    def test_a_fresh_stream_passes_and_says_what_it_was_measured_from(self):
        rig = Rig(calibration_type="HV5")
        rig.accept_each_target(5)
        result = rig.validate()
        assert result.accepted and not result.fault
        for target in result.targets:
            assert target.n_unique == target.n_samples >= rig.cfg.validation_min_unique_samples
            assert target.valid_fraction == 1.0
            assert target.sample_span is not None
            first, last = target.sample_span
            # The samples' own times: new on every frame, across the window.
            assert last - first == pytest.approx((target.n_unique - 1) * FRAME_S)
            assert target.reason == ""
        record = result.payload()["targets"][0]
        assert record["sample_t_span"] == list(result.targets[0].sample_span)
        assert record["miss_reason"] is None and result.payload()["fault"] is None

    def test_a_fresh_drift_fixation_is_applied_and_says_the_same(self):
        rig = Rig(drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.deg2px(1.0), 0.0)
        rig.experimenter.press(0.3, "space")
        result = rig.drift_correct()
        assert result.applied and not result.fault
        assert result.n_unique >= rig.cfg.validation_min_unique_samples
        assert result.valid_fraction == 1.0 and result.sample_span is not None
        payload = result.payload()
        assert payload["n_unique_samples"] == result.n_unique
        assert payload["valid_fraction"] == 1.0
        assert payload["sample_t_span"] == list(result.sample_span)

    def test_repeats_are_not_counted_but_a_slower_tracker_is_no_fault(self):
        # A 30 Hz stream read at 60 Hz: every sample is read twice. Half the
        # reads are measurements, and the stream is alive.
        rig = Rig(calibration_type="HV5")
        rig.tracker = HeldTracker(rig.subject, rig.clock, 2 * FRAME_S)
        rig.experimenter.press(0.6, "space")
        result = rig.validate(targets=[(0.0, 0.0)], timing=LONG)
        target = result.targets[0]
        assert result.accepted and not result.fault
        reads = round(LONG.sample_s / FRAME_S)
        assert target.n_unique == target.n_samples
        assert target.n_unique == pytest.approx(reads / 2, abs=1.5)
        assert target.valid_fraction == 1.0

    def test_a_stream_that_recovers_within_the_dropout_limit_goes_on(self):
        # Held for 80 ms at a time, under the 100 ms limit: slow, not stalled.
        rig = Rig(calibration_type="HV5", validation_min_unique_samples=3)
        rig.tracker = HeldTracker(rig.subject, rig.clock, 0.08)
        rig.experimenter.press(0.6, "space")
        result = rig.validate(targets=[(0.0, 0.0)], timing=LONG)
        assert not result.fault and result.accepted
        assert 3 <= result.targets[0].n_unique <= 6

    def test_a_recording_that_dies_mid_walk_is_a_tracker_fault(self):
        rig = Rig(calibration_type="HV5", calibration_advance="auto")
        tracker = rig.tracker

        def dies(t: float) -> tuple[float, float]:
            if t >= 0.4:
                tracker.stop_recording()
            return (0.0, 0.0)

        rig.subject.perturb = dies
        result = rig.validate()
        assert result.fault and "no recording open" in result.fault
        assert result.aborted and not result.accepted
        assert len(result.targets) < 5

    def test_the_backends_own_dropout_check_is_asked_every_frame(self):
        # recording_fault() is what a trial's health check asks (the
        # TRACKPixx3's stale-report check, the EyeLink's stale-sample one).
        rig = Rig(drift_max_deg=3.0, calibration_advance="auto")
        rig.subject.offset_px = (SCREEN.deg2px(1.0), 0.0)
        asked = {"n": 0}

        def recording_fault() -> str | None:
            asked["n"] += 1
            return "no new sample for 120 ms" if rig.clock.now() >= 0.1 else None

        rig.tracker.recording_fault = recording_fault  # type: ignore[attr-defined]
        result = rig.drift_correct()
        assert asked["n"] > 1
        assert not result.applied and result.fault == "no new sample for 120 ms"
        assert not rig.correction.active


class TestProtocol:
    def test_the_following_tracker_is_still_a_tracker(self):
        # The fake here must not have grown past the protocol: an experiment
        # package's own fake is held to the same shape.
        assert isinstance(FollowingTracker(Subject(), FakeClock()), EyeTracker)

    def test_a_target_error_records_a_miss_explicitly(self):
        miss = TargetError((0.0, 0.0), None, None, 0)
        assert miss.gaze_px is None and miss.error_deg is None


class TestThePassRule:
    """Mean within ``accuracy_max_deg``, worst within the wider worst limit."""

    @staticmethod
    def result(errors: list[float], worst_limit: float | None = 2.0) -> ValidationResult:
        return ValidationResult(
            targets=tuple(TargetError((0.0, 0.0), (0.0, 0.0), error, 10) for error in errors),
            threshold_deg=1.0,
            t=0.0,
            worst_threshold_deg=worst_limit,
        )

    def test_one_target_over_the_mean_limit_still_passes(self):
        result = self.result([0.3, 0.3, 0.3, 0.3, 1.5])
        assert result.accepted
        assert "limits: mean 1°, worst 2°" in result.summary()

    def test_a_target_over_the_worst_limit_fails(self):
        assert not self.result([0.1, 0.1, 0.1, 0.1, 2.5]).accepted

    def test_a_mean_over_its_limit_fails(self):
        assert not self.result([1.2, 1.2, 1.2, 1.2, 1.2]).accepted

    def test_without_a_worst_limit_the_worst_is_held_to_the_threshold(self):
        result = self.result([0.3, 0.3, 0.3, 0.3, 1.5], worst_limit=None)
        assert not result.accepted
        assert "(limit 1°)" in result.summary()

    def test_the_stricter_rule_is_the_worst_limit_set_to_the_mean_limit(self):
        # Finding B1-07's option: accuracy_worst_max_deg equal to accuracy_max_deg.
        cfg = EyeTrackerConfig(
            backend="mouse_sim", accuracy_max_deg=1.0, accuracy_worst_max_deg=1.0
        )
        result = self.result([0.3, 0.3, 0.3, 0.3, 1.5], worst_limit=cfg.accuracy_worst_limit_deg)
        assert not result.accepted
        assert "(limit 1°)" in result.summary()

    def test_the_rig_default_is_twice_the_mean_limit(self):
        cfg = EyeTrackerConfig(backend="mouse_sim", accuracy_max_deg=0.5)
        assert cfg.accuracy_worst_limit_deg == 1.0
        stated = EyeTrackerConfig(backend="mouse_sim", accuracy_worst_max_deg=1.2)
        assert stated.accuracy_worst_limit_deg == 1.2

    def test_a_validation_is_held_to_the_rigs_limits(self):
        rig = Rig(calibration_type="HV5", accuracy_max_deg=1.0)
        rig.accept_each_target(5)
        result = rig.validate()
        assert (result.threshold_deg, result.worst_limit_deg) == (1.0, 2.0)
