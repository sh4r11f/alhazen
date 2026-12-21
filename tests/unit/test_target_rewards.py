"""What a calibration or validation target is paid, and when.

- the policy: ``on_validation_target`` pays validation targets and falls
  back to ``on_calibration_target``; ``validation_pays`` chooses what is
  paid for; a drift correction's target is not paid;
- the walk: an accept the experimenter presses commits the stable fixation
  measured before it and is paid at the press, and takes and pays nothing
  when there is none; a target the routine takes is paid when it is
  measured; a stable fixation is paid whatever its error unless the task
  asks for ``within_limit``; a missed or skipped target is not paid; no
  target is paid twice in a walk;
- the two walk commands: skip (unpaid, recorded, a miss) and new picture.

A software contract with fakes; nothing here is evidence about a real rig.
"""

from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError
from test_eyetracker_procedures import FAST, FRAME_S, FollowingTracker, Rig

from alhazen.config.models import RewardPulses
from alhazen.devices.eyetracker.procedures import (
    DEFAULT_TIMING,
    NEW_PICTURE_KEY,
    SKIP_KEY,
    ProcedureTiming,
)
from alhazen.task.reward_policy import RewardPolicy
from alhazen.testing import FakeStimulus
from support import SCREEN

CAL = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=50)
VAL = RewardPulses(n_pulses=1, pulse_ms=60)
HIT = RewardPulses(n_pulses=3, pulse_ms=100, inter_pulse_ms=50)

# Twelve degrees off every target: stable, measured, and far outside any limit.
FAR_PX = (SCREEN.size2px(12.0), 0.0)


class TestThePolicy:
    def test_by_default_validation_pays_what_calibration_pays_for_a_fixation(self):
        policy = RewardPolicy(on_calibration_target=CAL)
        assert policy.on_validation_target is None
        assert policy.validation_pays == "fixation"
        assert policy.pulses_for_validation_target() == CAL
        for procedure in ("calibration", "validation"):
            assert policy.pulses_for_target(procedure) == CAL

    def test_its_own_amount_pays_validation_only(self):
        policy = RewardPolicy(on_calibration_target=CAL, on_validation_target=VAL)
        assert policy.pulses_for_target("calibration") == CAL
        assert policy.pulses_for_target("validation") == VAL
        assert policy.pulses_for_target("drift_correction") is None

    def test_validation_can_pay_with_calibration_unpaid(self):
        policy = RewardPolicy(on_validation_target=VAL)
        assert policy.pulses_for_target("calibration") is None
        assert policy.pulses_for_target("validation") == VAL
        assert policy.has_payable_reward() and policy.pays_only_targets()

    def test_nothing_set_pays_nothing(self):
        policy = RewardPolicy(by_outcome={"HIT": HIT})
        assert policy.pulses_for_target("validation") is None
        assert not policy.pays_only_targets()

    def test_the_scale_applies_to_it(self):
        policy = RewardPolicy(on_calibration_target=CAL, on_validation_target=VAL, scale=2.0)
        assert policy.pulses_for_validation_target().n_pulses == 2
        staged = policy.scaled_by(3.0)
        assert staged.pulses_for_validation_target().n_pulses == 6
        assert staged.validation_pays == "fixation"
        assert policy.scaled_by(0.0).pulses_for_validation_target() is None

    def test_the_dump_carries_both_fields(self):
        policy = RewardPolicy(
            on_calibration_target=CAL, on_validation_target=VAL, validation_pays="within_limit"
        )
        dumped = policy.model_dump(mode="json")
        assert dumped["on_validation_target"] == VAL.model_dump(mode="json")
        assert dumped["validation_pays"] == "within_limit"
        assert RewardPolicy.model_validate(dumped) == policy

    def test_the_session_can_distinguish_an_unset_mode_from_either_choice(self):
        assert RewardPolicy(on_calibration_target=CAL).accept_pays is None
        assert RewardPolicy.model_json_schema()["properties"]["accept_pays"]["default"] is None

    @pytest.mark.parametrize("mode", ["press", "measured"])
    def test_copies_keep_the_accept_payment_mode(self, mode):
        policy = RewardPolicy(on_calibration_target=CAL, accept_pays=mode, scale=2.0)
        dumped = policy.model_dump(mode="json")
        assert dumped["accept_pays"] == mode
        assert RewardPolicy.model_validate(dumped) == policy
        # Carried by every copy of the policy: a scale, a stage's, a volume's.
        assert policy.scaled_by(0.5).accept_pays == mode
        assert policy.model_copy(update={"scale": 3.0}).accept_pays == mode
        in_ul = RewardPolicy(
            on_calibration_target={"volume_ul": 40.0, "pulse_ms": 50}, accept_pays=mode
        )
        assert in_ul.in_pulses(lambda pulse_ms: 20.0).accept_pays == mode

    def test_another_rule_is_refused(self):
        with pytest.raises(ValidationError):
            RewardPolicy(validation_pays="always")
        with pytest.raises(ValidationError):
            RewardPolicy(accept_pays="always")

    def test_a_volume_is_asked_for_and_converted(self):
        policy = RewardPolicy(on_validation_target={"volume_ul": 40.0, "pulse_ms": 50})
        assert policy.asks_for_volume()
        converted = policy.in_pulses(lambda pulse_ms: 20.0)
        assert converted.on_validation_target.n_pulses == 2


def told(rig: Rig, **kwargs):
    """Validate, recording (index, how, targets shown so far, time) per payment."""
    paid: list[tuple[int, str, int, float]] = []

    def pay(index: int, how: str) -> None:
        paid.append((index, how, len(rig.subject.shown), rig.clock.now()))

    return rig.validate(on_target_accepted=pay, **kwargs), paid


def jumping(deg: float):
    """An eye that is never still: ``deg`` apart on every other read."""
    reads = [0]

    def perturb(t: float) -> tuple[float, float]:
        reads[0] += 1
        return (SCREEN.size2px(deg) * (reads[0] % 2), 0.0)

    return perturb


class TestValidationPaysForTheFixation:
    def test_a_stable_fixation_is_paid_whatever_its_error(self):
        rig = Rig(calibration_advance="auto")
        rig.subject.offset_px = FAR_PX
        result, paid = told(rig)
        assert [(index, how) for index, how, *_ in paid] == [(i, "auto") for i in range(1, 6)]
        # Each before the next target is shown.
        assert [shown for _, _, shown, _ in paid] == [1, 2, 3, 4, 5]
        # The error still decides the verdict, exactly as before.
        assert len(result.measured) == 5 and result.accepted is False
        assert min(t.error_deg for t in result.measured) > 10.0

    def test_within_limit_pays_only_a_target_inside_the_worst_target_limit(self):
        rig = Rig(calibration_advance="auto")
        rig.subject.offset_px = FAR_PX
        result, paid = told(rig, pays="within_limit")
        assert paid == [] and result.accepted is False

        rig = Rig(calibration_advance="auto")
        result, paid = told(rig, pays="within_limit")
        assert [(index, how) for index, how, *_ in paid] == [(i, "auto") for i in range(1, 6)]
        assert result.accepted is True

    def test_a_missed_target_is_not_paid(self):
        rig = Rig(calibration_advance="auto")
        rig.subject.blink = True
        result, paid = told(rig)
        assert paid == []
        assert result.n_missed == 5 and result.accepted is False

    def test_an_unstable_eye_is_not_paid(self):
        rig = Rig(calibration_advance="auto")
        # A jump of four degrees every frame: never a stable window.
        rig.subject.perturb = lambda t: (SCREEN.size2px(4.0) * (round(t * 60) % 2), 0.0)
        result, paid = told(rig)
        assert paid == [] and result.n_missed == 5


class TestAnAcceptIsPaidWhenMeasured:
    """``accept_pays: measured``: SPACE is taken on a stable
    fixation and pays nothing itself; the window after it is measured, and
    paid then."""

    def test_a_manual_walk_pays_each_target_after_its_window_not_at_the_press(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = FAR_PX
        rig.accept_each_target(5, every_s=0.6)
        result, paid = told(rig, accept_pays="measured")
        assert [(index, how) for index, how, *_ in paid] == [(i, "manual") for i in range(1, 6)]
        for (_, _, _, at), press in zip(paid, [0.3 + 0.6 * i for i in range(5)], strict=True):
            assert at == pytest.approx(press + FAST.sample_s, abs=0.04)
            assert at > press + FAST.sample_s / 2
        # Twelve degrees off: measured, paid, and a failed validation.
        assert len(result.measured) == 5 and result.accepted is False

    def test_within_limit_still_withholds_a_large_error(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = FAR_PX
        rig.accept_each_target(5, every_s=0.6)
        result, paid = told(rig, pays="within_limit", accept_pays="measured")
        assert paid == [] and len(result.measured) == 5

    def test_an_eye_lost_after_the_press_is_missed_and_not_paid(self):
        rig = Rig(calibration_advance="manual")
        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(1.2, "escape")
        blink_at = 0.32
        get_gaze = rig.tracker.get_gaze

        def lost():
            rig.subject.blink = rig.clock.now() >= blink_at
            return get_gaze()

        rig.tracker.get_gaze = lost
        result, paid = told(rig, accept_pays="measured")
        assert paid == []
        assert result.n_missed >= 1 and not result.measured

    def test_a_second_space_during_the_window_pays_nothing_more(self):
        rig = Rig(calibration_advance="manual")
        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(0.34, "space")
        rig.experimenter.press(0.36, "space")
        rig.experimenter.press(0.9, "escape")
        result, paid = told(rig, accept_pays="measured")
        assert [(index, how) for index, how, *_ in paid] == [(1, "manual")]
        assert len(result.measured) == 1

    def test_a_skipped_target_is_not_paid(self):
        rig = Rig(calibration_advance="manual")
        rig.experimenter.press(0.3, "s")
        rig.experimenter.press(0.6, "escape")
        result, paid = told(rig, accept_pays="measured")
        assert paid == [] and result.n_missed == 1

    def test_the_routine_pays_the_same_in_both(self):
        walks = []
        for mode in ("measured", "press"):
            rig = Rig(calibration_advance="auto")
            walks.append(told(rig, accept_pays=mode)[1])
        assert walks[0] == walks[1]
        assert [(index, how) for index, how, *_ in walks[0]] == [(i, "auto") for i in range(1, 6)]

    @pytest.mark.parametrize("mode", ["measured", "press"])
    def test_a_drift_correction_pays_nothing(self, mode):
        # It takes no payer at all, whichever the mode.
        rig = Rig(calibration_advance="manual")
        with pytest.raises(TypeError):
            rig.drift_correct(accept_pays=mode)


class TestAnAcceptIsPaidAtThePress:
    def test_a_manual_walk_pays_each_target_when_space_is_pressed(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = FAR_PX
        rig.accept_each_target(5)
        result, paid = told(rig, accept_pays="press")
        assert [(index, how) for index, how, *_ in paid] == [(i, "manual") for i in range(1, 6)]
        # At the press (0.3 s, then every 0.5 s): the fixation was measured
        # before it, so nothing is waited for.
        presses = [0.3 + 0.5 * i for i in range(5)]
        for (_, _, _, at), press in zip(paid, presses, strict=True):
            assert press <= at < press + 0.03
        # Twelve degrees off: measured, paid, and a failed validation.
        assert len(result.measured) == 5 and result.accepted is False
        assert all(t.error_deg == pytest.approx(12.0, abs=0.5) for t in result.targets)

    def test_the_measurement_is_committed_before_the_payment(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = FAR_PX
        seen: list[bool] = []

        class Watching(FollowingTracker):
            reads = 0

            def get_gaze(self):
                Watching.reads += 1
                return super().get_gaze()

        rig.tracker = Watching(rig.subject, rig.clock)
        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(0.5, "escape")

        def pay(index: int, how: str) -> None:
            # A full window of gaze on this target was read before the pay.
            seen.append(Watching.reads >= round(FAST.sample_s / FRAME_S))

        result = rig.validate(on_target_accepted=pay)
        assert seen == [True] and len(result.targets) == 1

    def test_an_accept_with_no_eye_is_not_taken_and_not_paid(self, caplog):
        rig = Rig(calibration_advance="manual")
        rig.subject.blink = True
        said: list[str] = []
        rig.experimenter.press(0.3, "space")
        rig.experimenter.press(0.6, "space")
        rig.experimenter.press(1.0, "escape")
        with caplog.at_level(logging.INFO):
            result, paid = told(rig, progress=lambda stage, detail: said.append(detail))
        assert paid == []
        # Still on the first target: nothing was taken.
        assert len(rig.subject.shown) == 1 and result.targets == ()
        assert caplog.text.count("accept not taken") == 2
        assert any("ACCEPT NOT TAKEN" in detail for detail in said)

    def test_an_accept_on_a_moving_eye_is_not_taken_and_the_next_is_paid_once(self, caplog):
        rig = Rig(calibration_advance="manual")
        # Jumping 4 deg every frame until 0.5 s, still (and far off) after.
        rig.subject.offset_px = FAR_PX
        jump = jumping(4.0)
        rig.subject.perturb = lambda t: jump(t) if t < 0.5 else (0.0, 0.0)
        rig.experimenter.press(0.3, "space")  # moving: not taken
        rig.experimenter.press(0.7, "space")  # still: taken and paid
        rig.experimenter.press(0.72, "space")  # the next target, too early
        rig.experimenter.press(0.9, "escape")
        with caplog.at_level(logging.INFO):
            result, paid = told(rig, accept_pays="press")
        assert "accept not taken (the eye is not holding still" in caplog.text
        assert [(index, how) for index, how, *_ in paid] == [(1, "manual")]
        assert paid[0][3] == pytest.approx(0.7, abs=0.03)
        assert result.targets[0].error_deg == pytest.approx(12.0, abs=0.5)

    def test_the_reward_key_is_not_an_accept(self):
        # R (the explicit manual Reward) is the session's, not the walk's:
        # it takes and pays no target here.
        rig = Rig(calibration_advance="manual")
        rig.experimenter.press(0.3, "r")
        rig.experimenter.press(0.5, "escape")
        result, paid = told(rig)
        assert paid == [] and result.targets == ()

    def test_space_in_an_automated_walk_on_a_still_eye_is_paid_once(self):
        # A still eye is taken by the routine or by SPACE, whichever comes
        # first, and paid once, far off as it is.
        rig = Rig(calibration_advance="auto")
        rig.subject.offset_px = FAR_PX
        for i in range(10):
            rig.experimenter.press(0.05 + 0.1 * i, "space")
        result, paid = told(rig)
        assert [index for index, *_ in paid] == [1, 2, 3, 4, 5]
        assert {how for _, how, *_ in paid} <= {"auto", "manual"}
        assert len(result.targets) == 5

    def test_space_in_an_automated_walk_on_a_moving_eye_is_not_paid(self):
        rig = Rig(calibration_advance="auto")
        rig.subject.perturb = jumping(4.0)
        for i in range(5):
            rig.experimenter.press(0.4 + 1.0 * i, "space")
        result, paid = told(rig)
        assert paid == [] and result.n_missed == 5

    def test_within_limit_in_an_automated_walk_takes_the_window_and_pays_by_its_error(self):
        rig = Rig(calibration_advance="auto")
        # Below, on, above: never still, and the median of a window is on.
        reads = [0]

        def jitter(t: float) -> tuple[float, float]:
            reads[0] += 1
            return (0.0, (reads[0] % 3 - 1) * SCREEN.deg2px(1.5))

        rig.subject.perturb = jitter
        for i in range(5):
            rig.experimenter.press(0.4 + 0.5 * i, "space")
        result, paid = told(rig, pays="within_limit")
        assert [(index, how) for index, how, *_ in paid] == [(i, "manual") for i in range(1, 6)]

    def test_a_target_measured_again_is_not_paid_again(self):
        rig = Rig(calibration_advance="manual")
        rig.accept_each_target(2)
        rig.experimenter.press(1.2, "backspace")
        for i in range(5):
            rig.experimenter.press(1.5 + 0.5 * i, "space")
        result, paid = told(rig)
        assert [index for index, *_ in paid] == [1, 2, 3, 4, 5]
        assert len(result.measured) == 5

    def test_within_limit_pays_an_accept_only_within_the_limit(self):
        rig = Rig(calibration_advance="manual")
        rig.accept_each_target(5)
        result, paid = told(rig, pays="within_limit")
        assert [index for index, *_ in paid] == [1, 2, 3, 4, 5]
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = FAR_PX
        rig.accept_each_target(5)
        result, paid = told(rig, pays="within_limit")
        # Taken (a stable fixation), and outside the limit: not paid.
        assert paid == [] and len(result.measured) == 5

    def test_a_payment_that_says_stop_ends_the_walk_at_the_press(self):
        rig = Rig(calibration_advance="manual")
        rig.accept_each_target(5)
        asked: list[int] = []

        def refuse(index: int, how: str) -> bool:
            asked.append(index)
            return index < 2

        result = rig.validate(on_target_accepted=refuse)
        assert asked == [1, 2]
        # The second was measured before it was paid: it is kept.
        assert result.aborted and len(result.measured) == 2
        assert len(rig.subject.shown) == 2

    def test_a_payment_that_says_stop_keeps_the_routines_measurement(self):
        rig = Rig(calibration_advance="auto")
        result = rig.validate(on_target_accepted=lambda index, how: False)
        assert result.aborted and len(result.measured) == 1

    def test_no_payer_is_the_walk_it_was(self):
        rig = Rig(calibration_advance="auto")
        result = rig.validate()
        assert result.accepted is True and not result.aborted


class TestDriftCorrectionPaysNoTarget:
    """A drift correction shows the calibration's target and takes its
    commands; its reward is what it was: the experimenter's, by hand."""

    def test_it_takes_no_payer(self):
        rig = Rig(calibration_advance="auto")
        with pytest.raises(TypeError):
            rig.drift_correct(on_target_accepted=lambda index, how: None)
        with pytest.raises(TypeError):
            rig.drift_correct(pays="fixation")

    def test_a_manual_accept_measures_the_window_after_it(self):
        rig = Rig(calibration_advance="manual", drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.size2px(0.5), 0.0)
        rig.experimenter.press(0.3, "space")
        result = rig.drift_correct()
        assert result.applied
        assert rig.clock.now() == pytest.approx(0.3 + FAST.sample_s, abs=0.04)

    def test_an_accept_with_no_eye_is_a_missed_fixation_as_before(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.blink = True
        rig.experimenter.press(0.3, "space")
        result = rig.drift_correct()
        assert not result.applied and result.offset_deg is None and not result.skipped


class PictureTarget(FakeStimulus):
    """A target that takes the walk's commands, as the calibration's does."""

    def __init__(self, log: list[str], picture: bool = True) -> None:
        super().__init__("target")
        self.log = log
        self.picture = picture

    def new_picture(self) -> bool:
        self.log.append("new_picture")
        return self.picture

    def skipped(self) -> None:
        self.log.append("skipped")

    def stop_motion(self, by: str = "accepted") -> bool:
        self.log.append("stopped")
        return True


class TestSkip:
    def test_a_skipped_target_is_left_unpaid_and_counts_as_missed(self):
        rig = Rig(calibration_advance="auto")
        rig.subject.blink = True  # nothing the routine could take first
        rig.experimenter.press(0.05, SKIP_KEY)

        def perturb(t: float):
            if len(rig.subject.shown) > 1:
                rig.subject.blink = False
            return (0.0, 0.0)

        rig.subject.perturb = perturb
        result, paid = told(rig)
        assert [index for index, *_ in paid] == [2, 3, 4, 5]
        first = result.targets[0]
        assert first.skipped and first.error_deg is None
        assert first.reason == "skipped by the experimenter"
        assert [t.skipped for t in result.targets[1:]] == [False] * 4
        # A miss, by choice: four good targets do not pass a five-target walk.
        assert result.n_missed == 1 and result.accepted is False
        assert result.payload()["targets"][0]["skipped"] is True
        assert "skipped" not in result.payload()["targets"][1]

    def test_it_moves_on_at_once_in_a_manual_walk(self):
        rig = Rig(calibration_advance="manual")
        rig.experimenter.press(0.3, SKIP_KEY)
        for i in range(4):
            rig.experimenter.press(0.8 + 0.5 * i, "space")
        result, paid = told(rig)
        assert [index for index, *_ in paid] == [2, 3, 4, 5]
        assert len(rig.subject.shown) == 5
        assert [t.skipped for t in result.targets] == [True, False, False, False, False]

    def test_the_target_is_told_it_was_skipped(self):
        rig = Rig(calibration_advance="manual")
        log: list[str] = []
        rig.experimenter.press(0.3, SKIP_KEY)
        rig.experimenter.press(0.6, "escape")
        rig.validate(make_target=lambda pos: PictureTarget(log))
        assert [said for said in log if said != "stopped"] == ["skipped"]

    def test_a_skipped_drift_correction_measures_nothing(self):
        rig = Rig(calibration_advance="manual")
        rig.experimenter.press(0.3, SKIP_KEY)
        result = rig.drift_correct()
        assert result.skipped and not result.applied and result.offset_deg is None
        assert "skipped by the experimenter" in result.note
        assert result.payload()["skipped"] is True


class TestNewPicture:
    def test_it_changes_the_picture_and_nothing_else(self):
        rig = Rig(calibration_advance="manual")
        log: list[str] = []
        rig.experimenter.press(0.2, NEW_PICTURE_KEY)
        rig.experimenter.press(0.25, NEW_PICTURE_KEY)
        rig.accept_each_target(5, first_at=0.5)
        targets: list[tuple[float, float]] = []

        def make(pos):
            targets.append(pos)
            return PictureTarget(log)

        paid: list[int] = []
        result = rig.validate(make_target=make, on_target_accepted=lambda i, how: paid.append(i))
        # Two new pictures on the first target: it did not move, was not
        # accepted and was not paid until its own SPACE.
        assert [said for said in log if said != "stopped"] == ["new_picture", "new_picture"]
        assert len(targets) == 5 and paid == [1, 2, 3, 4, 5]
        assert len(result.measured) == 5

    def test_a_target_that_is_not_a_picture_ignores_it(self, caplog):
        rig = Rig(calibration_advance="manual")
        rig.experimenter.press(0.2, NEW_PICTURE_KEY)
        rig.accept_each_target(5, first_at=0.5)
        with caplog.at_level("INFO"):
            result = rig.validate()
        assert len(result.measured) == 5
        assert "new picture ignored" in caplog.text


class RingTarget(PictureTarget):
    """A target whose ring stops once, recording when and why."""

    def __init__(self, rig: Rig, stops: list[tuple[int, float, str]]) -> None:
        super().__init__([])
        self.rig, self.stops, self.stopped = rig, stops, False

    def stop_motion(self, by: str = "accepted") -> bool:
        if self.stopped:
            return False
        self.stopped = True
        self.stops.append((len(self.rig.subject.shown), self.rig.clock.now(), by))
        return True


def ring_walk(rig: Rig, procedure: str = "validate", **kwargs):
    """A walk with a ring on every target: its result, what was paid as
    ``(index, how, time)``, and each ring's stop as ``(target, time, by)``."""
    stops: list[tuple[int, float, str]] = []
    paid: list[tuple[int, str, float]] = []
    if procedure == "validate":
        kwargs["on_target_accepted"] = lambda index, how: paid.append((index, how, rig.clock.now()))

    def make_target(position):
        rig.subject.make_target(position)  # the subject looks at it
        return RingTarget(rig, stops)

    result = getattr(rig, procedure)(make_target=make_target, **kwargs)
    return result, paid, stops


class TestTheRingStopsOnFixation:
    """The ring's own criterion — a stable window of gaze within
    ``cue_on_target_deg`` (4 deg) of the target — is apart from the reward
    and from the accuracy: an eye holding still elsewhere does not stop it,
    and it gates no acceptance, payment or error."""

    def test_the_tolerance_is_documented_and_forgiving(self):
        assert DEFAULT_TIMING.cue_on_target_deg == 4.0
        assert DEFAULT_TIMING.cue_on_target_deg > DEFAULT_TIMING.stable_deg

    def test_steady_on_target_gaze_stops_it_before_any_accept(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = (SCREEN.deg2px(1.5), 0.0)  # inside the tolerance
        rig.experimenter.press(0.9, "escape")
        _, paid, stops = ring_walk(rig)
        # Settle (0.1 s) and a full window (0.1 s) after the target appears.
        assert [(n, by) for n, _, by in stops] == [(1, "on_target")]
        assert stops[0][1] == pytest.approx(0.2, abs=0.04)
        assert paid == []  # seen on the target is not an accept

    def test_steady_off_target_gaze_before_space_does_not_silence_it(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = (SCREEN.deg2px(6.0), 0.0)  # still, and somewhere else
        rig.experimenter.press(0.9, "escape")
        result, paid, stops = ring_walk(rig)
        assert stops == [] and paid == []
        assert result.aborted

    def test_the_eye_coming_onto_the_target_then_stops_it(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.perturb = lambda t: (SCREEN.deg2px(6.0) if t < 0.5 else 0.0, 0.0)
        rig.experimenter.press(1.2, "escape")
        timing = ProcedureTiming(settle_s=0.1, sample_s=0.2, stable_deg=1.0, timeout_s=1.0)
        _, _, stops = ring_walk(rig, timing=timing)
        assert [(n, by) for n, _, by in stops] == [(1, "on_target")]
        # A full window (0.2 s) of on-target gaze after the eye arrived at 0.5 s.
        assert stops[0][1] == pytest.approx(0.7, abs=0.04)

    def test_a_large_error_stable_space_pays_at_the_press_stops_it_and_fails_accuracy(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.offset_px = (SCREEN.deg2px(6.0), 0.0)
        rig.accept_each_target(5, first_at=0.4)
        result, paid, stops = ring_walk(rig, accept_pays="press")
        presses = [0.4 + 0.5 * i for i in range(5)]
        # Each press is taken and paid in the same moment, once...
        assert [(index, how) for index, how, _ in paid] == [(i, "manual") for i in range(1, 6)]
        for (_, _, at), press in zip(paid, presses, strict=True):
            assert at == pytest.approx(press, abs=0.02)
        # ...and is what stops the ring, which the off-target gaze had not.
        assert [(n, by) for n, _, by in stops] == [(i, "accepted") for i in range(1, 6)]
        for (_, at, _), press in zip(stops, presses, strict=True):
            assert at == pytest.approx(press, abs=0.02)
        # The error stands as measured and decides the validation.
        assert len(result.measured) == 5 and not result.accepted
        assert all(t.error_deg == pytest.approx(6.0, abs=0.05) for t in result.targets)

    def test_a_small_error_fixation_passes_whichever_stopped_the_ring(self):
        rig = Rig(calibration_advance="manual")
        rig.accept_each_target(5, first_at=0.4)
        result, paid, stops = ring_walk(rig)
        assert result.accepted and len(paid) == 5
        # Seen on the target, or taken first: either way one stop a target,
        # and nothing in the result depends on which.
        assert [n for n, _, _ in stops] == [1, 2, 3, 4, 5]
        assert {by for _, _, by in stops} <= {"on_target", "accepted"}

    def test_the_routine_taking_an_on_target_fixation_stops_it_as_seen(self):
        rig = Rig(calibration_advance="auto")
        result, paid, stops = ring_walk(rig)
        assert len(result.measured) == 5 and [how for _, how, _ in paid] == ["auto"] * 5
        assert [(n, by) for n, _, by in stops] == [(i, "on_target") for i in range(1, 6)]
        assert stops[0][1] == pytest.approx(0.2, abs=0.04)

    def test_the_routine_taking_an_off_target_fixation_ends_it_as_accepted(self):
        rig = Rig(calibration_advance="auto")
        rig.subject.offset_px = (SCREEN.deg2px(6.0), 0.0)
        result, paid, stops = ring_walk(rig)
        # Taken and paid as before (fixation), failing on its error; the
        # ring is over with the target, not because gaze was seen on it.
        assert len(paid) == 5 and not result.accepted
        assert [by for _, _, by in stops] == ["accepted"] * 5

    def test_switching_to_the_routine_does_not_take_gaze_from_before_its_settle(self):
        # Manual until 0.3 s, with a short settle; the routine's is 0.6 s.
        # The eye is 6 deg off until 0.55 s, then on the target.
        rig = Rig(calibration_advance="manual")
        rig.subject.perturb = lambda t: (SCREEN.deg2px(6.0) if t < 0.55 else 0.0, 0.0)
        timing = ProcedureTiming(
            settle_s=0.1, sample_s=0.2, stable_deg=1.0, timeout_s=3.0, auto_settle_s=0.6
        )
        result, paid, _ = ring_walk(
            rig,
            targets=[(0.0, 0.0)],
            timing=timing,
            advance=lambda: "manual" if rig.clock.now() < 0.3 else "auto",
        )
        # Taken a full window after the routine's settle, on gaze from after it.
        assert [(index, how) for index, how, _ in paid] == [(1, "auto")]
        assert paid[0][2] >= 0.6 + 0.2 * 0.9
        assert result.targets[0].error_deg == pytest.approx(0.0, abs=0.05)

    def test_an_accept_that_is_not_taken_leaves_it_running(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.blink = True
        rig.experimenter.press(0.5, "space")
        rig.experimenter.press(0.9, "escape")
        _, paid, stops = ring_walk(rig)
        assert stops == [] and paid == []

    def test_a_drift_correction_stops_it_at_the_accept_when_the_eye_never_holds_still(self):
        rig = Rig(calibration_advance="manual")
        rig.subject.blink = True
        rig.experimenter.press(0.5, "space")
        _, _, stops = ring_walk(rig, "drift_correct")
        assert [(by, pytest.approx(at, abs=0.02)) for _, at, by in stops] == [("accepted", 0.5)]

    def test_a_drift_correction_is_not_silenced_by_steady_off_target_gaze(self):
        rig = Rig(calibration_advance="manual", drift_max_deg=10.0)
        rig.subject.offset_px = (SCREEN.deg2px(6.0), 0.0)
        rig.experimenter.press(0.6, "space")
        result, _, stops = ring_walk(rig, "drift_correct")
        # Nothing before the press; the press ends the cue and the offset
        # is measured and applied as always.
        assert [(by, pytest.approx(at, abs=0.02)) for _, at, by in stops] == [("accepted", 0.6)]
        assert result.applied and result.offset_deg == pytest.approx(6.0, abs=0.05)

    def test_a_drift_correction_stops_it_when_gaze_is_seen_on_the_target(self):
        rig = Rig(calibration_advance="manual", drift_max_deg=10.0)
        rig.subject.offset_px = (SCREEN.deg2px(1.0), 0.0)
        rig.experimenter.press(0.6, "space")
        _, _, stops = ring_walk(rig, "drift_correct")
        assert [by for _, _, by in stops] == ["on_target"]
        assert stops[0][1] < 0.6

    def test_an_eye_that_is_not_there_leaves_it_running(self):
        rig = Rig(calibration_advance="auto")
        rig.subject.blink = True
        log: list[str] = []
        rig.validate(make_target=lambda pos: PictureTarget(log))
        assert log == []
