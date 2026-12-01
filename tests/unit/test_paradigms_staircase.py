"""Up-down staircases: what the threshold averages, weighted steps, a start
for each interleaved staircase, and what happens at a bound.

Every observer here is synthetic: scripted answers, or a seeded simulated
subject with a known psychometric function.
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from pydantic import ValidationError

from alhazen.core.engine import TrialResult
from alhazen.core.trial import Outcome
from alhazen.errors import ConfigError
from alhazen.paradigms import UpDownStaircase
from alhazen.paradigms.base import Condition
from alhazen.paradigms.config import SchedulerConfig, StaircaseConfig, make_scheduler
from alhazen.paradigms.staircase import convergence_point

HIT = Outcome("HIT", completed=True, success=True)
MISS = Outcome("MISS", completed=True, success=False)


def result(outcome: Outcome) -> TrialResult:
    return TrialResult(outcome=outcome, record={})


def play(staircase: UpDownStaircase, answers: str) -> None:
    """Answer the next trials: "h" is a success, "m" a failure."""
    for answer in answers:
        condition = staircase.next()
        assert condition is not None, "the staircase finished before the script did"
        staircase.record(condition, result(HIT if answer == "h" else MISS))


def one_up_one_down(**fields) -> UpDownStaircase:
    fields = {"start": 10.0, "step": 1.0, "n_up": 1, "n_down": 1, "n_trials": 500, **fields}
    return UpDownStaircase("x", **fields)


def block(**fields) -> StaircaseConfig:
    fields = {"parameter": "x", "start": 0.5, "step": 0.1, "n_trials": 20, **fields}
    return StaircaseConfig(**fields)


class TestTheThresholdLeavesOutTheFirstReversals:
    # 1-down-1-up from 10, one step per trial. "hhhh" walks down to 6, then
    # each change of answer is a reversal at the value it turned at.
    SCRIPT = "hhhh" + "m" + "h" + "mm" + "hh" + "m" + "h" + "m" + "h" + "mmm" + "h"
    REVERSALS = [6.0, 7.0, 6.0, 8.0, 6.0, 7.0, 6.0, 7.0, 6.0, 9.0]

    def test_the_script_makes_these_reversals(self):
        staircase = one_up_one_down()
        play(staircase, self.SCRIPT)
        assert staircase.reversals == self.REVERSALS

    def test_four_are_discarded_by_default(self):
        staircase = one_up_one_down()
        play(staircase, self.SCRIPT)
        row = staircase.summary_row()
        assert staircase.used_reversals() == self.REVERSALS[4:]
        assert row["threshold"] == pytest.approx(np.mean(self.REVERSALS[4:]))
        assert row["n_reversals_discarded"] == 4
        assert row["n_reversals_used"] == 6

    def test_the_number_discarded_is_set(self):
        staircase = one_up_one_down(discard_reversals=2)
        play(staircase, self.SCRIPT)
        row = staircase.summary_row()
        assert row["threshold"] == pytest.approx(np.mean(self.REVERSALS[2:]))
        assert (row["n_reversals_discarded"], row["n_reversals_used"]) == (2, 8)

    def test_an_even_count_is_kept_by_dropping_the_earliest(self):
        staircase = one_up_one_down(discard_reversals=3)
        play(staircase, self.SCRIPT)
        row = staircase.summary_row()
        # 7 are left after the first 3; the earliest of them goes.
        assert staircase.used_reversals() == self.REVERSALS[4:]
        assert row["n_reversals_used"] == 6
        assert row["n_reversals_discarded"] == 3

    def test_too_few_reversals_give_no_threshold_and_say_so(self):
        staircase = one_up_one_down()
        play(staircase, "hhhh" + "m" + "h" + "mm")  # three reversals
        row = staircase.summary_row()
        assert math.isnan(row["threshold"])
        assert row["n_reversals_used"] == 0
        assert row["n_reversals_discarded"] == 3

    def test_the_older_reversal_mean_is_unchanged(self):
        staircase = one_up_one_down()
        play(staircase, self.SCRIPT)
        row = staircase.summary_row()
        assert row["reversal_mean"] == pytest.approx(np.mean(self.REVERSALS))
        assert row["n_reversals"] == 10

    def test_stopping_still_counts_every_reversal(self):
        staircase = one_up_one_down(n_trials=None, n_reversals=8)
        play(staircase, self.SCRIPT[:-4])
        assert staircase.finished
        assert len(staircase.reversals) == 8
        assert staircase.summary_row()["n_reversals_used"] == 4

    def test_a_negative_number_is_refused(self):
        with pytest.raises(ValueError, match="discard_reversals"):
            one_up_one_down(discard_reversals=-1)
        with pytest.raises(ValidationError, match="discard_reversals"):
            block(discard_reversals=-1)

    def test_the_default_in_a_config_is_four(self):
        assert block().discard_reversals == 4


class TestWeightedSteps:
    def test_each_direction_takes_its_own_step(self):
        staircase = one_up_one_down(step_up=3.0, step_down=1.0)
        play(staircase, "h")
        assert staircase.value == 9.0
        play(staircase, "m")
        assert staircase.value == 12.0

    def test_unset_steps_are_the_step(self):
        staircase = one_up_one_down(step=2.0)
        play(staircase, "hm")
        assert staircase.value == 10.0
        row = staircase.summary_row()
        assert (row["step_up"], row["step_down"]) == (2.0, 2.0)

    def test_two_down_one_up_converges_on_70_7_percent(self):
        assert convergence_point(n_up=1, n_down=2) == pytest.approx(0.5**0.5)
        assert round(convergence_point(n_up=1, n_down=2), 3) == 0.707

    def test_the_other_rules(self):
        assert convergence_point(1, 1) == pytest.approx(0.5)
        assert convergence_point(1, 3) == pytest.approx(0.5 ** (1 / 3))
        assert convergence_point(1, 1, step_up=3.0, step_down=1.0) == pytest.approx(0.75)
        assert convergence_point(2, 1) == pytest.approx(1 - 0.5**0.5)
        assert convergence_point(2, 2) is None

    def test_the_summary_names_the_convergence_point(self):
        assert UpDownStaircase("x", 1.0, 0.1, n_trials=5).summary_row()[
            "converges_on"
        ] == pytest.approx(0.7071, abs=1e-4)
        weighted = one_up_one_down(step_up=3.0, step_down=1.0).summary_row()
        assert weighted["converges_on"] == pytest.approx(0.75)

    @pytest.mark.parametrize(
        ("fields", "target"),
        [
            ({"n_down": 2}, 0.5**0.5),
            ({"n_down": 1, "step_up": 0.06, "step_down": 0.02}, 0.75),
        ],
    )
    def test_a_simulated_observer_is_held_at_the_convergence_point(self, fields, target):
        """A known observer: p(correct) rises from 0.5 to 1 with intensity.
        Over a long run the proportion correct is the rule's convergence
        point, and the threshold is the intensity that gives it."""
        rng = np.random.default_rng(11)

        def p_correct(x: float) -> float:
            return 0.5 + 0.5 / (1.0 + math.exp(-(x - 0.5) / 0.08))

        staircase = UpDownStaircase(
            "x", **{"start": 0.9, "step": 0.02, "n_up": 1, "n_trials": 6000, **fields}
        )
        while (condition := staircase.next()) is not None:
            seen = rng.random() < p_correct(condition.params["x"])
            staircase.record(condition, result(HIT if seen else MISS))
        row = staircase.summary_row()
        assert row["converges_on"] == pytest.approx(target)
        late = [success for _, success in staircase.history[500:]]
        assert np.mean(late) == pytest.approx(target, abs=0.02)
        assert p_correct(row["threshold"]) == pytest.approx(target, abs=0.03)

    def test_a_step_of_zero_or_less_is_refused(self):
        with pytest.raises(ValueError, match="step_up"):
            one_up_one_down(step_up=0.0)
        with pytest.raises(ValidationError, match="step_down"):
            block(step_down=-0.1)

    def test_a_config_passes_the_steps_on(self):
        cfg = SchedulerConfig(kind="staircase", staircase=block(step_up=0.3, step_down=0.1))
        source = make_scheduler(cfg, [], np.random.default_rng(0))
        row = source.summary().iloc[0]
        assert (row["step_up"], row["step_down"]) == (0.3, 0.1)
        assert row["converges_on"] == pytest.approx(0.75**0.5)


class TestAStartForEachStaircase:
    CONDITIONS = [Condition({"start": "easy"}), Condition({"start": "hard"})]

    def build(self, **fields):
        cfg = SchedulerConfig(
            kind="staircase", staircase=block(interleave_by="start", n_trials=3, **fields)
        )
        return make_scheduler(cfg, self.CONDITIONS, np.random.default_rng(0))

    def first_values(self, source) -> dict[str, float]:
        first: dict[str, float] = {}
        while (condition := source.next()) is not None:
            first.setdefault(condition.params["start"], condition.params["x"])
            source.record(condition, result(HIT))
        return first

    def test_each_level_starts_where_it_is_told(self):
        source = self.build(starts={"easy": 0.9, "hard": 0.1})
        assert self.first_values(source) == {"easy": 0.9, "hard": 0.1}

    def test_a_level_not_named_starts_at_start(self):
        source = self.build(starts={"easy": 0.9})
        assert self.first_values(source) == {"easy": 0.9, "hard": 0.5}

    def test_without_starts_every_level_starts_at_start(self):
        assert self.first_values(self.build()) == {"easy": 0.5, "hard": 0.5}

    def test_a_name_that_is_not_a_level_is_refused(self):
        with pytest.raises(ConfigError, match="medium"):
            self.build(starts={"easy": 0.9, "medium": 0.4})

    def test_starts_without_interleaving_is_refused(self):
        with pytest.raises(ValidationError, match="interleave_by"):
            block(starts={"easy": 0.9})

    def test_a_start_outside_the_bounds_is_refused(self):
        with pytest.raises(ValidationError, match="outside"):
            block(interleave_by="start", min_value=0.0, max_value=1.0, starts={"easy": 1.5})

    def test_the_block_reads_back(self):
        cfg = block(interleave_by="start", starts={"easy": 0.9, "hard": 0.1})
        assert StaircaseConfig.model_validate(cfg.model_dump()) == cfg

    def test_a_block_written_before_these_keys_reads_as_before(self):
        old = {"parameter": "x", "start": 0.5, "step": 0.1, "n_reversals": 8}
        cfg = StaircaseConfig.model_validate(old)
        assert (cfg.step_up, cfg.step_down, cfg.starts) == (None, None, None)
        source = make_scheduler(
            SchedulerConfig(kind="staircase", staircase=cfg), [], np.random.default_rng(0)
        )
        play(source, "hh")
        assert source.value == pytest.approx(0.4)


class TestAtABound:
    def test_a_step_cut_short_is_counted(self):
        staircase = one_up_one_down(start=2.0, min_value=1.0, max_value=3.0)
        play(staircase, "hhh")  # 2 -> 1, then held at 1 twice
        assert staircase.value == 1.0
        assert (staircase.n_clamped_low, staircase.n_clamped_high) == (2, 0)
        play(staircase, "mmmm")  # 1 -> 2 -> 3, then held at 3 twice
        assert (staircase.n_clamped_low, staircase.n_clamped_high) == (2, 2)
        row = staircase.summary_row()
        assert (row["n_clamped_low"], row["n_clamped_high"]) == (2, 2)

    def test_a_step_that_lands_on_the_bound_is_not_a_clamp(self):
        staircase = one_up_one_down(start=2.0, min_value=1.0)
        play(staircase, "h")
        assert staircase.value == 1.0
        assert staircase.n_clamped_low == 0

    def test_no_bounds_no_clamps(self):
        staircase = one_up_one_down()
        play(staircase, "hhhhhhhhhhhhhhh")
        assert staircase.value == -5.0
        assert (staircase.n_clamped_low, staircase.n_clamped_high) == (0, 0)

    def test_a_reversal_at_a_bound_is_kept_out_of_the_threshold(self):
        staircase = one_up_one_down(start=3.0, min_value=1.0, discard_reversals=0)
        # Down to the floor, a turn there (1), a turn at 2, at the floor
        # again (1), then turns at 3 and 2.
        play(staircase, "hh" + "h" + "m" + "h" + "mm" + "h")
        assert staircase.reversals == [1.0, 2.0, 1.0, 3.0]
        assert staircase.reversal_at_bound == [True, False, True, False]
        row = staircase.summary_row()
        assert row["n_reversals_at_bound"] == 2
        assert row["n_reversals_used"] == 2
        assert row["threshold"] == pytest.approx(2.5)
        # The older figure still averages all four.
        assert row["reversal_mean"] == pytest.approx(1.75)

    def test_a_ceiling_counts_too(self):
        staircase = one_up_one_down(start=2.0, max_value=3.0, discard_reversals=0)
        play(staircase, "mm" + "h" + "m")
        assert staircase.reversals == [3.0, 2.0]
        assert staircase.reversal_at_bound == [True, False]

    def test_the_interleaved_summary_has_the_new_columns(self):
        cfg = SchedulerConfig(
            kind="staircase", staircase=block(interleave_by="side", min_value=0.0, n_trials=4)
        )
        conditions = [Condition({"side": "left"}), Condition({"side": "right"})]
        source = make_scheduler(cfg, conditions, np.random.default_rng(0))
        while (condition := source.next()) is not None:
            source.record(condition, result(HIT))
        summary = source.summary()
        old = ["staircase", "parameter", "final_value", "n_trials", "n_reversals"]
        old += ["reversal_mean", "finished"]
        assert list(summary.columns[: len(old)]) == old
        for column in ("threshold", "n_reversals_used", "n_reversals_discarded"):
            assert column in summary.columns
        for column in ("n_reversals_at_bound", "n_clamped_low", "n_clamped_high"):
            assert column in summary.columns
