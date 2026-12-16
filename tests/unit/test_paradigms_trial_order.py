"""Trial order and what each row records: where a retry goes, conditions
balanced over time, the other factors under an adaptive method, a random
recorded start for the method of adjustment, the scheduler's columns on the
row, a recycled trial paid once, and a ladder stage with no reward of its
own.

Every observer and every device here is synthetic.
"""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import yaml
from pydantic import ValidationError
from test_training_ladder import TASKS, write_ladder, write_params

from alhazen.config.models import FrameQAConfig, RewardPulses
from alhazen.core.engine import TrialResult
from alhazen.core.trial import (
    FAULT_TRACKER_STOPPED,
    SCHEDULER_RECORD_COLUMNS,
    TRIAL_RECORD_COLUMNS,
    Outcome,
)
from alhazen.errors import ConfigError
from alhazen.paradigms import AdjustmentTrials, ConstantStimuli, SimpleSequence
from alhazen.paradigms.base import Condition
from alhazen.paradigms.config import (
    AdjustmentConfig,
    QuestConfig,
    SchedulerConfig,
    StaircaseConfig,
    make_scheduler,
)
from alhazen.paradigms.factors import BalancedFactors
from alhazen.session.reward_payer import PAID_ON_RECYCLED_ATTEMPT, RewardPayer
from alhazen.task.plan import TrialPlan
from alhazen.task.reward_policy import RewardPolicy
from alhazen.testing import FakeClock, FakeDisplay, ScriptedReward
from alhazen.training.ladder import resolve_stage
from support import COMPLETED, FRAME_S, RunForFrames, SessionHarness

HIT = Outcome("HIT", completed=True, success=True)
MISS = Outcome("MISS", completed=True, success=False)
BROKE = Outcome("BROKE", completed=False)


def result(outcome: Outcome) -> TrialResult:
    return TrialResult(outcome=outcome, record={})


def cells(n: int) -> list[Condition]:
    return [Condition({"x": i}) for i in range(n)]


def serve(source, answer=lambda index, condition: HIT, limit=5000):
    """Run a scheduler to its end; the served conditions and their row states."""
    served, states = [], []
    for index in range(limit):
        condition = source.next()
        if condition is None:
            return served, states
        served.append(condition)
        state = getattr(source, "row_state", None)
        states.append(dict(state()) if callable(state) else {})
        source.record(condition, result(answer(index, condition)))
    raise AssertionError("scheduler never finished")


def fail_first(n: int):
    """BROKE on the first ``n`` trials served, HIT after."""
    return lambda index, condition: BROKE if index < n else HIT


class TestWhereARetryGoes:
    def test_by_default_it_goes_to_the_end_as_before(self):
        source = SimpleSequence(cells(6), shuffle=False)
        served, _ = serve(source, fail_first(1))
        assert [c.params["x"] for c in served] == [0, 1, 2, 3, 4, 5, 0]

    def test_random_later_puts_it_among_the_trials_left(self):
        positions = Counter()
        for seed in range(300):
            source = SimpleSequence(
                cells(8), shuffle=False, rng=np.random.default_rng(seed), retry="random_later"
            )
            served, _ = serve(source, fail_first(1))
            xs = [c.params["x"] for c in served]
            assert sorted(xs) == [0, 0, 1, 2, 3, 4, 5, 6, 7]
            positions[xs.index(0, 1)] += 1
        # Never sooner than two other trials later, and not only at the end.
        assert min(positions) == 3
        assert max(positions) == 8
        assert positions[8] < 150
        assert len(positions) == 6

    def test_the_minimum_distance_is_kept(self):
        for seed in range(100):
            source = SimpleSequence(
                cells(8),
                shuffle=False,
                rng=np.random.default_rng(seed),
                retry="random_later",
                retry_min_distance=5,
            )
            served, _ = serve(source, fail_first(1))
            assert [c.params["x"] for c in served].index(0, 1) >= 6

    def test_fewer_trials_left_than_the_distance_puts_it_last(self):
        source = SimpleSequence(
            cells(3),
            shuffle=False,
            rng=np.random.default_rng(0),
            retry="random_later",
            retry_min_distance=10,
        )
        served, _ = serve(source, lambda index, c: BROKE if index == 1 else HIT)
        assert [c.params["x"] for c in served] == [0, 1, 2, 1]

    def test_every_planned_trial_still_completes_once(self):
        rng = np.random.default_rng(3)
        source = ConstantStimuli({"x": [1, 2, 3]}, n_per_condition=4, rng=rng, retry="random_later")
        flaky = np.random.default_rng(9)
        serve(source, lambda index, c: BROKE if flaky.random() < 0.4 else HIT)
        assert list(source.summary()["n_completed"]) == [4, 4, 4]

    def test_it_needs_the_rng_and_a_sane_distance(self):
        with pytest.raises(ValueError, match="rng"):
            SimpleSequence(cells(2), shuffle=False, retry="random_later")
        with pytest.raises(ValueError, match="retry_min_distance"):
            SimpleSequence(cells(2), shuffle=False, retry_min_distance=-1)
        with pytest.raises(ValueError, match="retry"):
            SimpleSequence(cells(2), shuffle=False, retry="soon")  # type: ignore[arg-type]

    def test_a_config_asks_for_it(self):
        cfg = SchedulerConfig(kind="sequence", shuffle=False, retry="random_later")
        orders = set()
        for seed in range(40):
            source = make_scheduler(cfg, cells(8), np.random.default_rng(seed))
            served, _ = serve(source, fail_first(1))
            orders.add(tuple(c.params["x"] for c in served))
        assert len(orders) > 1
        assert SchedulerConfig().retry == "end"
        assert SchedulerConfig().retry_min_distance == 2

    def test_the_default_order_of_a_seed_is_unchanged(self):
        """The same draws as before the option existed: one permutation."""
        expected = [int(i) for i in np.random.default_rng(5).permutation(12)]
        planned = [c for c in cells(4) for _ in range(3)]
        source = SimpleSequence(cells(4), n_repeats=3, rng=np.random.default_rng(5))
        served, _ = serve(source)
        assert [c.params["x"] for c in served] == [planned[i].params["x"] for i in expected]

    def test_an_adaptive_kind_refuses_it(self):
        stair = StaircaseConfig(parameter="x", start=1.0, step=0.1, n_trials=5)
        with pytest.raises(ValidationError, match="retry"):
            SchedulerConfig(kind="staircase", staircase=stair, retry="random_later")


class TestBalancedOverTime:
    def test_every_cell_comes_once_before_any_comes_again(self):
        source = ConstantStimuli(
            {"x": [1, 2, 3, 4]}, n_per_condition=5, rng=np.random.default_rng(2), balanced=True
        )
        served, _ = serve(source)
        xs = [c.params["x"] for c in served]
        passes = [xs[i : i + 4] for i in range(0, 20, 4)]
        assert all(sorted(p) == [1, 2, 3, 4] for p in passes)
        assert len({tuple(p) for p in passes}) > 1

    def test_without_it_a_seed_can_bunch_a_cell(self):
        bunched = False
        for seed in range(20):
            source = ConstantStimuli(
                {"x": [1, 2, 3, 4]}, n_per_condition=5, rng=np.random.default_rng(seed)
            )
            served, _ = serve(source)
            xs = [c.params["x"] for c in served]
            bunched |= any(sorted(xs[i : i + 4]) != [1, 2, 3, 4] for i in range(0, 20, 4))
        assert bunched

    def test_unshuffled_it_is_the_cells_in_order_each_pass(self):
        source = SimpleSequence(cells(3), n_repeats=2, shuffle=False, balanced=True)
        served, _ = serve(source)
        assert [c.params["x"] for c in served] == [0, 1, 2, 0, 1, 2]

    def test_a_config_asks_for_it(self):
        cfg = SchedulerConfig(kind="constant", n_per_condition=3, balance_over_time=True)
        source = make_scheduler(cfg, cells(4), np.random.default_rng(0))
        served, _ = serve(source)
        xs = [c.params["x"] for c in served]
        assert all(sorted(xs[i : i + 4]) == [0, 1, 2, 3] for i in range(0, 12, 4))
        assert SchedulerConfig().balance_over_time is False

    def test_an_adaptive_kind_refuses_it(self):
        stair = StaircaseConfig(parameter="x", start=1.0, step=0.1, n_trials=5)
        with pytest.raises(ValidationError, match="balance_over_time"):
            SchedulerConfig(kind="staircase", staircase=stair, balance_over_time=True)


SIDES = [
    Condition({"start": level, "side": side, "colour": colour})
    for level in ("easy", "hard")
    for side in ("left", "right")
    for colour in ("red", "green")
]


def staircase_cfg(**fields: Any) -> SchedulerConfig:
    stair = StaircaseConfig(
        parameter="contrast", start=0.5, step=0.05, n_trials=16, interleave_by="start"
    )
    return SchedulerConfig(kind="staircase", staircase=stair, **fields)


class TestTheOtherFactorsUnderAnAdaptiveKind:
    def test_off_they_are_not_in_the_condition_as_before(self):
        source = make_scheduler(staircase_cfg(), SIDES, np.random.default_rng(0))
        served, _ = serve(source)
        assert all("side" not in c.params for c in served)

    def test_on_each_level_gets_every_combination_equally(self):
        source = make_scheduler(
            staircase_cfg(balance_other_factors=True), SIDES, np.random.default_rng(0)
        )
        served, _ = serve(source)
        counts = Counter((c.params["start"], c.params["side"], c.params["colour"]) for c in served)
        assert len(counts) == 8
        assert set(counts.values()) == {4}
        assert all("contrast" in c.params and "staircase" in c.params for c in served)

    def test_each_pass_of_a_level_holds_every_combination_once(self):
        source = make_scheduler(
            staircase_cfg(balance_other_factors=True), SIDES, np.random.default_rng(1)
        )
        served, _ = serve(source)
        easy = [
            (c.params["side"], c.params["colour"]) for c in served if c.params["start"] == "easy"
        ]
        assert all(len(set(easy[i : i + 4])) == 4 for i in range(0, 16, 4))

    def test_a_trial_that_did_not_complete_keeps_its_combination(self):
        source = make_scheduler(
            staircase_cfg(balance_other_factors=True), SIDES, np.random.default_rng(4)
        )
        flaky = np.random.default_rng(8)
        served, states = serve(source, lambda i, c: BROKE if flaky.random() < 0.3 else HIT)
        assert len(served) > 32
        assert {row["n_completed"] for row in source.factor_counts()} == {4}
        # The staircase's own summary is still the scheduler's summary.
        assert list(source.summary()["n_trials"]) == [16, 16]
        assert max(s["plan_attempt"] for s in states) > 1

    def test_quest_plus_without_interleaving(self):
        quest = QuestConfig(
            parameter="contrast",
            intensities=[0.1, 0.3, 0.5],
            thresholds=[0.2, 0.4],
            n_alternatives=2,
            n_trials=12,
        )
        cfg = SchedulerConfig(kind="questplus", quest=quest, balance_other_factors=True)
        conditions = [Condition({"side": side}) for side in ("left", "right")]
        source = make_scheduler(cfg, conditions, np.random.default_rng(0))
        served, _ = serve(source)
        assert Counter(c.params["side"] for c in served) == {"left": 6, "right": 6}

    def test_no_other_factor_leaves_the_scheduler_as_it_is(self):
        conditions = [Condition({"start": "easy"}), Condition({"start": "hard"})]
        source = make_scheduler(
            staircase_cfg(balance_other_factors=True), conditions, np.random.default_rng(0)
        )
        assert not isinstance(source, BalancedFactors)

    def test_a_level_with_no_other_factor_is_refused(self):
        conditions = [Condition({"start": "easy", "side": "left"}), Condition({"start": "hard"})]
        with pytest.raises(ConfigError, match="hard"):
            make_scheduler(
                staircase_cfg(balance_other_factors=True), conditions, np.random.default_rng(0)
            )

    def test_a_queued_kind_refuses_it(self):
        with pytest.raises(ValidationError, match="balance_other_factors"):
            SchedulerConfig(kind="constant", balance_other_factors=True)


class TestARandomRecordedStart:
    def test_each_trial_gets_a_start_in_the_range(self):
        source = AdjustmentTrials(
            40,
            rng=np.random.default_rng(0),
            start_parameter="start_contrast",
            start_range=(0.2, 0.8),
        )
        served, _ = serve(source)
        starts = [c.params["start_contrast"] for c in served]
        assert len(served) == 40
        assert all(0.2 <= s <= 0.8 for s in starts)
        assert len(set(starts)) == 40
        assert min(starts) < 0.35 and max(starts) > 0.65

    def test_a_seed_gives_the_same_starts(self):
        def starts(seed):
            source = AdjustmentTrials(
                5, rng=np.random.default_rng(seed), start_parameter="s", start_range=(0.0, 1.0)
            )
            return [c.params["s"] for c in serve(source)[0]]

        assert starts(1) == starts(1)
        assert starts(1) != starts(2)

    def test_a_retry_is_served_again_with_a_new_start(self):
        source = AdjustmentTrials(
            2, rng=np.random.default_rng(0), start_parameter="s", start_range=(0.0, 1.0)
        )
        served, states = serve(source, fail_first(1))
        assert len(served) == 3
        assert [s["plan_attempt"] for s in states] == [1, 1, 2]
        assert served[0].params["s"] != served[2].params["s"]
        assert source.summary().iloc[0]["n_completed"] == 2

    def test_without_it_nothing_is_added_and_no_rng_is_needed(self):
        served, _ = serve(AdjustmentTrials(3))
        assert [c.params for c in served] == [{}, {}, {}]

    def test_a_config_asks_for_it(self):
        cfg = SchedulerConfig(
            kind="adjustment",
            n_per_condition=4,
            adjustment=AdjustmentConfig(start_parameter="s", start_min=1.0, start_max=2.0),
        )
        conditions = [Condition({"side": "left"}), Condition({"side": "right"})]
        served, _ = serve(make_scheduler(cfg, conditions, np.random.default_rng(0)))
        assert len(served) == 8
        assert all(1.0 <= c.params["s"] <= 2.0 and "side" in c.params for c in served)

    def test_what_is_refused(self):
        with pytest.raises(ValidationError, match="start_min"):
            AdjustmentConfig(start_parameter="s", start_min=1.0, start_max=1.0)
        block = AdjustmentConfig(start_parameter="side", start_min=0.0, start_max=1.0)
        with pytest.raises(ValidationError, match="adjustment"):
            SchedulerConfig(kind="constant", adjustment=block)
        cfg = SchedulerConfig(kind="adjustment", adjustment=block)
        with pytest.raises(ConfigError, match="already a condition parameter"):
            make_scheduler(cfg, [Condition({"side": "left"})], np.random.default_rng(0))


class TestWhatASchedulerSaysAboutEachTrial:
    def test_a_queue_says_which_attempt_at_the_planned_trial(self):
        source = SimpleSequence(cells(1), n_repeats=3, shuffle=False)
        _, states = serve(source, lambda index, c: BROKE if index in (0, 3) else HIT)
        # The first planned trial takes three attempts; it went to the end.
        assert [s["plan_attempt"] for s in states] == [1, 1, 1, 2, 3]

    def test_a_staircase_says_its_state_before_the_trial(self):
        cfg = SchedulerConfig(
            kind="staircase",
            staircase=StaircaseConfig(parameter="x", start=5.0, step=1.0, n_down=1, n_trials=6),
        )
        source = make_scheduler(cfg, [], np.random.default_rng(0))
        answers = [HIT, BROKE, HIT, MISS, HIT, MISS, HIT]
        served, states = serve(source, lambda index, c: answers[index])
        assert [c.params["x"] for c in served] == [5.0, 4.0, 4.0, 3.0, 4.0, 3.0, 4.0]
        assert [s["staircase_trial"] for s in states] == [1, 2, 2, 3, 4, 5, 6]
        assert [s["plan_attempt"] for s in states] == [1, 1, 2, 1, 1, 1, 1]
        assert [s["staircase_n_reversals"] for s in states] == [0, 0, 0, 0, 1, 2, 3]
        assert [s["staircase_direction"] for s in states] == [0, -1, -1, -1, 1, -1, 1]

    def test_interleaved_staircases_say_the_state_of_the_one_served(self):
        cfg = staircase_cfg()
        source = make_scheduler(cfg, SIDES, np.random.default_rng(0))
        served, states = serve(source)
        for level in ("easy", "hard"):
            own = [
                s["staircase_trial"]
                for c, s in zip(served, states, strict=True)
                if c.params["start"] == level
            ]
            assert own == list(range(1, 17))

    def test_quest_plus_says_its_posterior_before_the_trial(self):
        quest = QuestConfig(
            parameter="x",
            intensities=[0.1, 0.3, 0.5, 0.7],
            thresholds=[0.2, 0.4, 0.6],
            n_alternatives=2,
            n_trials=8,
        )
        source = make_scheduler(
            SchedulerConfig(kind="questplus", quest=quest), [], np.random.default_rng(0)
        )
        _, states = serve(source, lambda index, c: BROKE if index == 2 else HIT)
        assert [s["quest_trial"] for s in states] == [1, 2, 3, 3, 4, 5, 6, 7, 8]
        assert [s["plan_attempt"] for s in states] == [1, 1, 1, 2, 1, 1, 1, 1, 1]
        # A flat prior over the three thresholds, before any answer.
        assert states[0]["quest_threshold_mean"] == pytest.approx(0.4)
        assert states[0]["quest_threshold_sd"] == pytest.approx(np.std([0.2, 0.4, 0.6]))
        # The retry is chosen from the same posterior as the trial it repeats.
        assert states[3]["quest_threshold_mean"] == states[2]["quest_threshold_mean"]
        assert states[-1]["quest_entropy"] < states[0]["quest_entropy"]

    def test_the_columns_are_named_where_a_reader_can_import_them(self):
        assert {"plan_trial", "plan_attempt"} <= set(TRIAL_RECORD_COLUMNS)
        quest = QuestConfig(
            parameter="x", intensities=[0.1, 0.5], thresholds=[0.2], n_alternatives=2, n_trials=1
        )
        stair = StaircaseConfig(parameter="x", start=1.0, step=0.1, n_trials=1)
        written = set()
        for cfg in (
            SchedulerConfig(kind="questplus", quest=quest),
            SchedulerConfig(kind="staircase", staircase=stair),
        ):
            _, states = serve(make_scheduler(cfg, [], np.random.default_rng(0)))
            written |= set(states[0])
        source = SimpleSequence(
            [Condition({"item": "item-a"})], shuffle=False, item_keys="item", min_item_distance=1
        )
        _, states = serve(source)
        written |= set(states[0])
        assert written - {"plan_trial", "plan_attempt"} == set(SCHEDULER_RECORD_COLUMNS)

    def test_blocks_pass_the_state_on(self):
        cfg = SchedulerConfig.model_validate(
            {"kind": "sequence", "shuffle": False, "blocks": {"n_blocks": 2, "breaks": False}}
        )
        source = make_scheduler(cfg, cells(2), np.random.default_rng(0))
        _, states = serve(source, lambda index, c: BROKE if index == 0 else HIT)
        assert [s["plan_attempt"] for s in states] == [1, 1, 2, 1, 1]


class TestTheRowOfASession:
    def run(self, tmp_path, source, outcomes):
        served = iter(outcomes)
        harness = SessionHarness(
            tmp_path,
            source=source,
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(2, next(served))]),
            declared_outcomes=(HIT, MISS, BROKE),
        )
        harness.runner.run()
        return harness.recorder.trials

    def test_a_staircase_session_writes_the_state_on_every_row(self, tmp_path):
        cfg = SchedulerConfig(
            kind="staircase",
            staircase=StaircaseConfig(parameter="x", start=5.0, step=1.0, n_down=1, n_trials=4),
        )
        source = make_scheduler(cfg, [], np.random.default_rng(0))
        rows = self.run(tmp_path, source, [HIT, BROKE, HIT, MISS, HIT])
        assert [row["x"] for row in rows] == [5.0, 4.0, 4.0, 3.0, 4.0]
        assert [row["staircase_trial"] for row in rows] == [1, 2, 2, 3, 4]
        assert [row["plan_attempt"] for row in rows] == [1, 1, 2, 1, 1]
        assert [row["staircase_n_reversals"] for row in rows] == [0, 0, 0, 0, 1]

    def test_plan_attempt_tells_a_retry_from_a_repeat(self, tmp_path):
        source = SimpleSequence(cells(1), n_repeats=3, shuffle=False)
        rows = self.run(tmp_path, source, [HIT, BROKE, HIT, HIT])
        # `attempt` counts every serving of the condition; `plan_attempt`
        # starts again with each planned trial.
        assert [row["attempt"] for row in rows] == [1, 2, 3, 4]
        assert [row["plan_attempt"] for row in rows] == [1, 1, 1, 2]
        assert [row["plan_trial"] for row in rows] == [1, 2, 3, 2]

    def test_a_scheduler_that_says_nothing_writes_the_row_it_always_did(self, tmp_path):
        class Bare:
            def __init__(self):
                self.left = 2

            def next(self):
                self.left -= 1
                return Condition({}) if self.left >= 0 else None

            def record(self, condition, result):
                pass

            def summary(self):
                return None

        rows = self.run(tmp_path, Bare(), [HIT, HIT])
        assert len(rows) == 2
        assert "plan_attempt" not in rows[0]

    def test_a_tasks_own_column_of_the_same_name_wins(self, tmp_path):
        source = SimpleSequence(cells(1), shuffle=False)
        harness = SessionHarness(
            tmp_path,
            source=source,
            build_trial=lambda setup: TrialPlan(
                phases=[RunForFrames(2, COMPLETED)], record={"plan_attempt": "mine"}
            ),
        )
        harness.runner.run()
        assert harness.recorder.trials[0]["plan_attempt"] == "mine"


PAID = RewardPulses(n_pulses=2, pulse_ms=40, inter_pulse_ms=60)


class Payer:
    def __init__(self, policy: RewardPolicy):
        self.device = ScriptedReward()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.payer = RewardPayer(
            self.device,
            policy,
            FakeDisplay(FakeClock(), 1 / 60),
            lambda ctx, name, payload: self.events.append((name, payload)),
        )

    def deliver(self, outcome: Outcome, plan: Any = 1, fault: str | None = None) -> dict:
        ctx = SimpleNamespace(record={}, trial_index=1)
        self.payer.deliver(ctx, outcome, fault=fault, plan_key=plan)
        return ctx.record


ONCE = RewardPolicy(by_outcome={"HIT": PAID}, pay_recycled_once=True)


class TestAPlannedTrialIsPaidOnce:
    def test_by_default_every_attempt_is_paid_as_before(self):
        payer = Payer(RewardPolicy(by_outcome={"HIT": PAID}))
        payer.deliver(HIT, plan=1)
        record = payer.deliver(HIT, plan=1)
        assert payer.device.deliveries == [PAID, PAID]
        assert "reward_withheld" not in record

    def test_with_the_option_a_later_attempt_at_it_is_not_paid_again(self):
        payer = Payer(ONCE)
        first = payer.deliver(HIT, plan=1)
        second = payer.deliver(HIT, plan=1)
        assert payer.device.deliveries == [PAID]
        assert first["rewarded"] is True
        assert second == {"reward_withheld": PAID_ON_RECYCLED_ATTEMPT}
        assert payer.events[-1] == (
            "NO_REWARD",
            {"outcome": "HIT", "reason": PAID_ON_RECYCLED_ATTEMPT},
        )

    def test_another_planned_trial_is_paid_whatever_comes_between(self):
        payer = Payer(ONCE)
        payer.deliver(HIT, plan=1)  # recycled, paid
        payer.deliver(HIT, plan=2)  # another planned trial: paid
        payer.deliver(HIT, plan=1)  # the repeat: not paid
        payer.deliver(HIT, plan=3)
        assert payer.device.deliveries == [PAID, PAID, PAID]

    def test_a_trial_recycled_twice_is_paid_once(self):
        payer = Payer(ONCE)
        for _ in range(3):  # recycled, recycled, clean
            payer.deliver(HIT, plan=1)
        assert payer.device.deliveries == [PAID]

    def test_an_attempt_that_paid_nothing_marks_nothing(self):
        payer = Payer(ONCE)
        payer.deliver(MISS, plan=1)  # a recycled wrong answer
        payer.deliver(BROKE, plan=1)
        payer.deliver(HIT, plan=1)
        assert payer.device.deliveries == [PAID]

    def test_the_fault_reward_is_outside_the_rule(self):
        fault_pay = RewardPulses(n_pulses=1, pulse_ms=30, inter_pulse_ms=0)
        payer = Payer(ONCE.model_copy(update={"on_fault": fault_pay}))
        aborted = Outcome("ABORTED", completed=False)
        payer.deliver(aborted, plan=1, fault=FAULT_TRACKER_STOPPED)
        payer.deliver(HIT, plan=1)
        payer.deliver(aborted, plan=1, fault=FAULT_TRACKER_STOPPED)
        assert payer.device.deliveries == [fault_pay, PAID, fault_pay]

    def test_without_a_key_every_trial_is_paid(self):
        payer = Payer(ONCE)
        payer.deliver(HIT, plan=None)
        payer.deliver(HIT, plan=None)
        assert payer.device.deliveries == [PAID, PAID]

    def session(self, tmp_path, policy, source, plan):
        box: dict[str, Any] = {}
        served = iter(plan)

        class Overruns(RunForFrames):
            def on_frame(self, ctx):
                box["harness"].display.next_flip_extra = FRAME_S
                return super().on_frame(ctx)

        def build(setup):
            item = next(served)
            if isinstance(item, tuple):
                return TrialPlan(phases=[Overruns(20, item[1])])
            return TrialPlan(phases=[RunForFrames(20, item)])

        harness = SessionHarness(
            tmp_path,
            source=source,
            build_trial=build,
            declared_outcomes=(HIT,),
            reward=ScriptedReward(),
            reward_policy=policy,
            frame_qa=FrameQAConfig(
                policy="recycle_trial", max_dropped_fraction=0.1, max_consecutive_recycles=50
            ),
        )
        box["harness"] = harness
        harness.runner.run()
        return harness.recorder.trials

    def test_two_repeats_of_one_condition_the_first_recycled(self, tmp_path):
        """One condition, two planned trials. The first is recycled and paid;
        the next completed trial of that condition is the OTHER planned
        trial, and it is paid; the repeat of the first is not."""
        source = SimpleSequence(cells(1), n_repeats=2, shuffle=False)
        rows = self.session(tmp_path, ONCE, source, [("slow", HIT), HIT, HIT])
        assert [row["outcome"] for row in rows] == ["DROPPED_FRAMES", "HIT", "HIT"]
        assert [row["plan_trial"] for row in rows] == [1, 2, 1]
        assert [row["plan_attempt"] for row in rows] == [1, 1, 2]
        assert [row.get("rewarded") for row in rows] == [True, True, None]
        assert [row.get("reward_withheld") for row in rows] == [
            None,
            None,
            PAID_ON_RECYCLED_ATTEMPT,
        ]

    def test_a_trial_recycled_twice_in_a_session_is_paid_once(self, tmp_path):
        source = SimpleSequence(cells(1), n_repeats=2, shuffle=False)
        plan = [("slow", HIT), HIT, ("slow", HIT), HIT]
        rows = self.session(tmp_path, ONCE, source, plan)
        assert [row["plan_trial"] for row in rows] == [1, 2, 1, 1]
        assert [row["plan_attempt"] for row in rows] == [1, 1, 2, 3]
        assert [row.get("rewarded") for row in rows] == [True, True, None, None]

    def test_with_retries_at_a_random_later_trial(self, tmp_path):
        """Whatever order the retries come back in, each planned trial is
        paid exactly once and only the repeats of recycled ones go unpaid."""
        for seed in range(12):
            source = SimpleSequence(
                cells(2),
                n_repeats=3,
                shuffle=False,
                rng=np.random.default_rng(seed),
                retry="random_later",
                retry_min_distance=1,
            )
            plan = [("slow", HIT), ("slow", HIT), HIT, ("slow", HIT), *[HIT] * 12]
            rows = self.session(tmp_path / str(seed), ONCE, source, plan)
            paid = Counter(row["plan_trial"] for row in rows if row.get("rewarded") is True)
            assert paid == dict.fromkeys(range(1, 7), 1)
            for row in rows:
                later = row["plan_attempt"] > 1
                assert (row.get("reward_withheld") == PAID_ON_RECYCLED_ATTEMPT) == later

    def test_blocks_number_their_own_plans(self, tmp_path):
        cfg = SchedulerConfig.model_validate(
            {"kind": "sequence", "shuffle": False, "blocks": {"n_blocks": 2, "breaks": False}}
        )
        source = make_scheduler(cfg, cells(1), np.random.default_rng(0))
        rows = self.session(tmp_path, ONCE, source, [("slow", HIT), HIT, HIT])
        # Block 2's planned trial 1 is not block 1's: it is paid.
        assert [(row["block"], row["plan_trial"]) for row in rows] == [(1, 1), (1, 1), (2, 1)]
        assert [row.get("rewarded") for row in rows] == [True, None, True]

    def test_a_staircases_planned_trial_is_its_next_completed_trial(self, tmp_path):
        cfg = SchedulerConfig(
            kind="staircase",
            staircase=StaircaseConfig(parameter="x", start=5.0, step=1.0, n_down=1, n_trials=3),
        )
        source = make_scheduler(cfg, [], np.random.default_rng(0))
        rows = self.session(tmp_path, ONCE, source, [HIT, ("slow", HIT), HIT, HIT])
        assert [row["plan_trial"] for row in rows] == [1, 2, 2, 3]
        assert [row["x"] for row in rows] == [5.0, 4.0, 4.0, 3.0]
        assert [row.get("rewarded") for row in rows] == [True, True, None, True]

    def test_a_session_without_the_option_pays_every_attempt(self, tmp_path):
        source = SimpleSequence(cells(1), n_repeats=2, shuffle=False)
        policy = RewardPolicy(by_outcome={"HIT": PAID})
        rows = self.session(tmp_path, policy, source, [("slow", HIT), HIT, HIT])
        assert [row.get("rewarded") for row in rows] == [True, True, True]
        assert all("reward_withheld" not in row for row in rows)

    def test_a_scheduler_with_no_planned_trials_is_refused(self, tmp_path):
        class Bare:
            def next(self):
                return None

            def record(self, condition, result):
                pass

            def summary(self):
                return None

        with pytest.raises(ConfigError, match="plan_key"):
            SessionHarness(tmp_path, source=Bare(), reward=ScriptedReward(), reward_policy=ONCE)
        # Without the option the same scheduler runs.
        SessionHarness(
            tmp_path / "off",
            source=Bare(),
            reward=ScriptedReward(),
            reward_policy=RewardPolicy(by_outcome={"HIT": PAID}),
        )

    def test_a_policy_written_before_the_key_reads_as_before(self):
        old = {"by_outcome": {"HIT": PAID.model_dump()}, "scale": 1.0}
        assert RewardPolicy.model_validate(old).pay_recycled_once is False


class TestALadderStageWithNoRewardOfItsOwn:
    def ladder(self, tmp_path, **stage):
        stages = [{"id": "reach", "title": "Reach", "success": "LANDED", **stage}]
        return write_ladder(tmp_path, stages=stages)

    def test_it_is_refused_rather_than_paid_another_outcomes_entry(self, tmp_path):
        with pytest.raises(ConfigError) as refused:
            resolve_stage(self.ladder(tmp_path), "reach", TASKS)
        message = str(refused.value)
        assert "LANDED" in message and "HELD" in message
        assert "reward.success" in message

    def test_its_own_delivery_is_taken(self, tmp_path):
        own = {"n_pulses": 3, "pulse_ms": 100, "inter_pulse_ms": 100}
        path = self.ladder(tmp_path, reward={"success": own})
        policy = resolve_stage(path, "reach", TASKS).params.reward
        assert policy.by_outcome["LANDED"].n_pulses == 3

    def test_the_files_entry_for_the_same_outcome_is_still_taken(self, tmp_path):
        path = write_ladder(tmp_path, stages=[{"id": "hold", "title": "Hold", "success": "HELD"}])
        policy = resolve_stage(path, "hold", TASKS).params.reward
        assert set(policy.by_outcome) == {"HELD"}

    def test_paying_once_is_carried_onto_the_stage(self, tmp_path):
        path = write_ladder(tmp_path, stages=[{"id": "hold", "title": "Hold", "success": "HELD"}])
        params = yaml.safe_load((tmp_path / "task-monkey.yaml").read_text(encoding="utf-8"))
        params["reward"]["pay_recycled_once"] = True
        write_params(tmp_path, "task-monkey.yaml", **params)
        assert resolve_stage(path, "hold", TASKS).params.reward.pay_recycled_once is True
