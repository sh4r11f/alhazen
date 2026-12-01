"""Training criteria that check balance and bias, correction trials, a
reference observer with a known psychometric function, and where the
staircase example's automated mode writes.

Every subject here is simulated.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError
from test_training import DemoTask

from alhazen.core.engine import TrialResult
from alhazen.core.trial import Outcome
from alhazen.paradigms import SimpleSequence
from alhazen.paradigms.base import Condition
from alhazen.paradigms.config import (
    CorrectionConfig,
    QuestConfig,
    SchedulerConfig,
    StaircaseConfig,
    make_scheduler,
)
from alhazen.paradigms.correction import CorrectionTrials
from alhazen.task.plan import TrialPlan
from alhazen.testing.observer import (
    OBSERVER_FAILURE,
    OBSERVER_NO_ANSWER,
    OBSERVER_SUCCESS,
    ReferenceObserver,
    run_observer,
)
from alhazen.training.criteria import balance_report, decide
from alhazen.training.history import recommendation, stage_window
from alhazen.training.stages import BalanceCheck, Curriculum, Stage, StageCriteria
from alhazen.training.state import TrainingState
from alhazen.training.supervisor import TrainingSupervisor
from support import RunForFrames, SessionHarness

HIT = Outcome("HIT", completed=True, success=True)
MISS = Outcome("MISS", completed=True, success=False)
BROKE = Outcome("BROKE", completed=False)
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "staircase_detection"


def trial(side: str, success: bool, answer: str | None = None, **more: Any) -> dict[str, Any]:
    if answer is None:
        answer = side if success else ("right" if side == "left" else "left")
    return {
        "outcome": "HIT" if success else "MISS",
        "completed": True,
        "success": success,
        "rt_ms": None,
        "stage": "s",
        "side": side,
        "answer": answer,
        **more,
    }


def criteria(**balance: Any) -> StageCriteria:
    return StageCriteria(
        window=20,
        min_trials=10,
        promote_when={"success_rate": 0.8},
        balance=BalanceCheck(**{"keys": ["side"], **balance}),
    )


BALANCED = [trial(side, True) for side in ("left", "right")] * 6
# 11 of 12 on the left, every one answered "left": 92% correct by answering
# one side.
ONE_SIDED = [trial("left", True)] * 11 + [trial("right", False)]


class TestBalanceAndBias:
    def test_without_a_balance_block_a_one_sided_window_promotes_as_before(self):
        plain = StageCriteria(window=20, min_trials=10, promote_when={"success_rate": 0.8})
        assert decide(plain, ONE_SIDED) == "promote"

    def test_a_balanced_window_promotes(self):
        assert decide(criteria(), BALANCED) == "promote"

    def test_a_one_sided_window_does_not(self):
        assert decide(criteria(), ONE_SIDED) is None
        report = balance_report(criteria().balance, ONE_SIDED)
        assert not report["ok"]
        assert "side is unbalanced" in report["problems"][0]
        assert report["levels"]["side"]["left"]["n"] == 11
        assert report["levels"]["side"]["right"]["share"] == pytest.approx(1 / 12)

    def test_only_one_side_in_the_window_does_not(self):
        window = [trial("left", True)] * 12
        assert decide(criteria(), window) is None
        assert "one value only" in balance_report(criteria().balance, window)["problems"][0]

    def test_the_allowed_difference_is_the_blocks(self):
        window = [trial("left", True)] * 7 + [trial("right", True)] * 5  # 58% and 42%
        assert decide(criteria(max_imbalance=0.2), window) == "promote"
        assert decide(criteria(max_imbalance=0.1), window) is None

    def test_right_on_one_side_only_is_not_promoted(self):
        # Balanced presentation, 10 of 12 correct, both misses on the right.
        window = (
            [trial("left", True)] * 6 + [trial("right", True)] * 4 + [trial("right", False)] * 2
        )
        assert decide(criteria(), window) == "promote"
        strict = criteria(min_success_rate=0.75)
        assert decide(strict, window) is None
        assert (
            "success on side = right is 67%"
            in balance_report(strict.balance, window)["problems"][0]
        )

    def test_a_response_bias_is_detected(self):
        # Shown half and half; the subject answers left on 9 of 12.
        window = (
            [trial("left", True)] * 6 + [trial("right", True)] * 3 + [trial("right", False)] * 3
        )
        biased = criteria(response_key="answer", max_response_bias=0.2)
        report = balance_report(biased.balance, window)
        assert report["response_bias"] == pytest.approx({"left": 0.25, "right": -0.25})
        assert "answers lean to side = left" in report["problems"][-1]
        relaxed = criteria(response_key="answer", max_response_bias=0.3)
        assert balance_report(relaxed.balance, window)["ok"]

    def test_an_unbiased_subject_shows_no_bias(self):
        report = balance_report(criteria(response_key="answer").balance, BALANCED)
        assert report["ok"]
        assert report["response_bias"] == pytest.approx({"left": 0.0, "right": 0.0})

    def test_conditions_are_balanced_too(self):
        rows = [trial("left", True, colour="red"), trial("right", True, colour="red")] * 5
        rows += [trial("left", True, colour="green"), trial("right", True, colour="green")]
        both = criteria(keys=["side", "colour"])
        assert decide(both, rows) is None
        assert "colour is unbalanced" in balance_report(both.balance, rows)["problems"][0]

    def test_trials_that_did_not_complete_are_not_counted(self):
        broke = {**trial("left", False), "completed": False, "success": None, "outcome": "BROKE"}
        report = balance_report(criteria().balance, [*BALANCED, *[broke] * 8])
        assert report["levels"]["side"]["left"]["n"] == 6
        assert report["ok"]

    def test_too_few_trials_of_a_level(self):
        report = balance_report(criteria(min_per_level=8).balance, BALANCED)
        assert "fewer than 8" in report["problems"][0]

    def test_it_never_demotes_and_never_stops_a_demotion(self):
        falling = StageCriteria(
            window=20,
            min_trials=10,
            promote_when={"success_rate": 0.8},
            demote_when={"success_rate": 0.3},
            balance=BalanceCheck(keys=["side"]),
        )
        window = [trial("left", False)] * 12
        assert decide(falling, window) == "demote"

    def test_what_a_block_may_not_say(self):
        with pytest.raises(ValidationError, match="keys"):
            BalanceCheck(keys=[])
        with pytest.raises(ValidationError, match="response_of"):
            BalanceCheck(keys=["side"], response_key="answer", response_of="colour")
        with pytest.raises(ValidationError, match="built-in window keys"):
            BalanceCheck(keys=["success"])
        with pytest.raises(ValidationError, match="max_imbalance"):
            BalanceCheck(keys=["side"], max_imbalance=1.5)

    def test_criteria_written_before_the_block_read_as_before(self):
        old = {"window": 20, "min_trials": 10, "promote_when": {"success_rate": 0.8}}
        assert StageCriteria.model_validate(old).balance is None


class TestMissingValuesFailTheCheck:
    """Near-total missingness is not proof of balance or of no bias."""

    BLANK = {**trial("left", True), "side": None, "answer": None}

    def test_two_usable_rows_of_a_hundred_do_not_pass(self):
        window = [self.BLANK] * 98 + [trial("left", True), trial("right", True)]
        wide = StageCriteria(
            window=100,
            min_trials=50,
            promote_when={"success_rate": 0.8},
            balance=BalanceCheck(keys=["side"], response_key="answer"),
        )
        report = balance_report(wide.balance, window)
        assert not report["ok"]
        assert decide(wide, window) is None
        assert report["completed"] == 100
        assert report["coverage"]["side"] == {"n": 2, "of": 100, "share": 0.02}
        assert report["response"] == {"n": 2, "of": 100, "share": 0.02}
        assert "side is recorded on 2 of 100 completed trials" in report["problems"][0]
        assert any("answer and side are both recorded on 2 of 100" in p for p in report["problems"])
        # Without the block the same window promotes, as before.
        assert decide(wide.model_copy(update={"balance": None}), window) == "promote"

    def test_one_missing_factor_value_fails_by_default(self):
        window = [*BALANCED, {**trial("left", True), "side": None}]
        report = balance_report(criteria().balance, window)
        assert not report["ok"] and "12 of 13" in report["problems"][0]
        assert balance_report(criteria(min_coverage=0.9).balance, window)["ok"]

    @pytest.mark.parametrize("blank", [None, "", "  ", float("nan"), "nan"])
    def test_what_counts_as_missing(self, blank):
        window = [*BALANCED, {**trial("left", True), "side": blank}]
        assert balance_report(criteria().balance, window)["coverage"]["side"]["n"] == 12

    def test_a_missing_answer_fails_the_bias_check_by_default(self):
        window = [*BALANCED, {**trial("left", True), "answer": None}]
        report = balance_report(criteria(response_key="answer").balance, window)
        assert not report["ok"]
        assert report["response"]["n"] == 12 and report["response"]["of"] == 13
        # The factor itself is fully recorded: only the answer is short.
        assert report["coverage"]["side"]["n"] == 13

    def test_no_answer_as_a_completed_outcome_is_an_explicit_policy(self):
        # A third of the completed trials have no answer (a completed
        # no-response outcome). With the share stated, the bias is taken
        # over the trials that have one, and the counts are reported.
        silent = {**trial("left", False), "answer": None}
        silent_right = {**trial("right", False), "answer": None}
        window = [*BALANCED, *[silent, silent_right] * 3]
        allowed = criteria(response_key="answer", min_response_coverage=0.6)
        report = balance_report(allowed.balance, window)
        assert report["ok"], report["problems"]
        assert report["response"] == {"n": 12, "of": 18, "share": pytest.approx(12 / 18)}
        assert report["response_bias"] == {"left": 0.0, "right": 0.0}
        # Below the stated share it fails again.
        strict = criteria(response_key="answer", min_response_coverage=0.7)
        assert not balance_report(strict.balance, window)["ok"]

    def test_a_window_with_no_completed_trial_fails(self):
        broke = {**trial("left", False), "completed": False, "success": None}
        report = balance_report(criteria(response_key="answer").balance, [broke] * 12)
        assert not report["ok"] and report["completed"] == 0

    def test_answers_must_be_in_the_shown_values(self):
        window = [trial("left", True, "L"), trial("right", True, "R")] * 6
        report = balance_report(criteria(response_key="answer").balance, window)
        assert not report["ok"]
        assert "response_labels" in report["problems"][0]
        assert report["response_bias"] == {}

    def test_or_be_mapped_to_them(self):
        labels = {"L": "left", "R": "right"}
        mapped = criteria(response_key="answer", response_labels=labels)
        window = [trial("left", True, "L"), trial("right", True, "R")] * 6
        report = balance_report(mapped.balance, window)
        assert report["ok"] and report["response_bias"] == {"left": 0.0, "right": 0.0}
        leaning = [trial("left", True, "L")] * 6 + [trial("right", False, "L")] * 6
        report = balance_report(mapped.balance, leaning)
        assert report["response_bias"]["left"] == pytest.approx(0.5)
        assert "answers lean to side = left" in report["problems"][-1]

    def test_a_mapping_that_misses_an_answer_fails(self):
        mapped = criteria(response_key="answer", response_labels={"L": "left"})
        window = [trial("left", True, "L"), trial("right", True, "R")] * 6
        assert not balance_report(mapped.balance, window)["ok"]

    def test_what_the_new_fields_may_not_say(self):
        with pytest.raises(ValidationError, match="min_coverage"):
            BalanceCheck(keys=["side"], min_coverage=0.0)
        with pytest.raises(ValidationError, match="response_key"):
            BalanceCheck(keys=["side"], response_labels={"L": "left"})
        with pytest.raises(ValidationError, match="response_key"):
            BalanceCheck(keys=["side"], min_response_coverage=0.5)
        with pytest.raises(ValidationError, match="empty"):
            BalanceCheck(keys=["side"], response_key="answer", response_labels={})


class TestLiveAndHistoryJudgeAlike:
    """The supervisor's window (record values) and the ladder history's
    (trials.csv text) give the same report for the same trials."""

    BALANCE = BalanceCheck(keys=["side", "level"], response_key="answer")
    # side, level, answer as the live record holds them.
    TRIALS = [
        ("left", 1.0, "left"),
        ("right", 2.0, "right"),
        ("left", 2, "left"),
        ("right", 1, "left"),
        ("left", 1.0, None),
        (None, 2.0, "right"),
    ] * 2

    def reports(self, tmp_path):
        curriculum = Curriculum(
            stages=[
                Stage(
                    name="easy",
                    criteria=StageCriteria(
                        window=20,
                        min_trials=20,
                        promote_when={"success_rate": 0.9},
                        balance=self.BALANCE,
                    ),
                )
            ]
        )
        supervisor = TrainingSupervisor(
            curriculum=curriculum,
            state=TrainingState(stage="easy"),
            task=DemoTask(),
            data_root=tmp_path,
            subject="m01",
            session_id="ses-001_run-01",
        )
        rows = []
        for side, level, answer in self.TRIALS:
            success = answer is not None and answer == side
            outcome = HIT if success else MISS
            supervisor.observe(outcome, {"side": side, "level": level, "answer": answer})
            # As trials.csv reads back: text, an empty cell for None.
            rows.append(
                {
                    "outcome": outcome.name,
                    "completed": "True",
                    "side": "" if side is None else side,
                    "level": str(level),
                    "answer": "" if answer is None else answer,
                }
            )
        live = balance_report(self.BALANCE, supervisor.state.window)
        table = balance_report(
            self.BALANCE, stage_window(rows, "HIT", "easy", self.BALANCE.fields())
        )
        return live, table

    def test_the_two_reports_are_equal(self, tmp_path):
        live, table = self.reports(tmp_path)
        assert live == table
        assert set(live["levels"]["level"]) == {"1", "2"}
        assert live["coverage"]["side"] == {"n": 10, "of": 12, "share": pytest.approx(10 / 12)}
        assert live["response"]["n"] == 8
        assert not live["ok"]


class TestTheSupervisorKeepsWhatTheCheckNeeds:
    def supervisor(self, tmp_path, balance):
        curriculum = Curriculum(
            stages=[
                Stage(
                    name="easy",
                    criteria=StageCriteria(
                        window=12,
                        min_trials=12,
                        promote_when={"success_rate": 0.8},
                        balance=balance,
                    ),
                ),
                Stage(name="real", criteria=StageCriteria(window=4, min_trials=2)),
            ]
        )
        return TrainingSupervisor(
            curriculum=curriculum,
            state=TrainingState(stage="easy"),
            task=DemoTask(),
            data_root=tmp_path,
            subject="m01",
            session_id="ses-001_run-01",
        )

    def feed(self, supervisor, rows):
        for side, success, extra in rows:
            answer = side if success else ("right" if side == "left" else "left")
            supervisor.observe(HIT if success else MISS, {"side": side, "answer": answer, **extra})

    def test_a_subject_answering_one_side_is_not_promoted(self, tmp_path):
        supervisor = self.supervisor(tmp_path, BalanceCheck(keys=["side"], response_key="answer"))
        self.feed(supervisor, [("left", True, {})] * 11 + [("right", False, {})])
        assert supervisor.transition() is None
        assert supervisor.stage.name == "easy"

    def test_the_same_trials_promote_without_the_block(self, tmp_path):
        supervisor = self.supervisor(tmp_path, None)
        self.feed(supervisor, [("left", True, {})] * 11 + [("right", False, {})])
        change = supervisor.transition()
        assert change is not None and supervisor.stage.name == "real"

    def test_a_balanced_subject_is_promoted(self, tmp_path):
        supervisor = self.supervisor(tmp_path, BalanceCheck(keys=["side"], response_key="answer"))
        self.feed(supervisor, [("left", True, {}), ("right", True, {})] * 6)
        assert supervisor.transition() is not None

    def test_correction_trials_stay_out_of_the_window(self, tmp_path):
        supervisor = self.supervisor(tmp_path, BalanceCheck(keys=["side"]))
        self.feed(supervisor, [("left", True, {}), ("right", True, {})] * 5)
        # Ten corrections on the left would tilt the window if they counted.
        self.feed(supervisor, [("left", True, {"correction_trial": True})] * 10)
        self.feed(supervisor, [("left", True, {"correction_trial": False}), ("right", True, {})])
        assert supervisor.transition() is not None

    def test_the_ladders_recommendation_waits_too(self):
        rows = [
            {"outcome": "HIT", "completed": "True", "side": "left", "correction_trial": "False"}
        ] * 11
        rows.append({"outcome": "MISS", "completed": "True", "side": "right"})
        rows.append(
            {"outcome": "HIT", "completed": "True", "side": "left", "correction_trial": "True"}
        )
        criterion = criteria()
        window = stage_window(rows, "HIT", "s", criterion.balance.fields())
        assert len(window) == 12
        told = recommendation(criterion, window)
        assert told["verdict"] == "stay"
        assert not told["balance"]["ok"]
        plain = criterion.model_copy(update={"balance": None})
        assert recommendation(plain, stage_window(rows, "HIT", "s"))["verdict"] == "advance"
        assert "balance" not in recommendation(plain, window)


def result(outcome: Outcome) -> TrialResult:
    return TrialResult(outcome=outcome, record={})


def play(source, outcomes):
    served, states = [], []
    for outcome in outcomes:
        condition = source.next()
        if condition is None:
            break
        served.append(condition)
        states.append(source.row_state())
        source.record(condition, result(outcome))
    return served, states


class TestCorrectionTrials:
    def source(self, **fields):
        cells = [Condition({"side": "left"}), Condition({"side": "right"})]
        return CorrectionTrials(SimpleSequence(cells, n_repeats=2, shuffle=False), **fields)

    def test_a_miss_comes_straight_back_until_it_is_right(self):
        source = self.source()
        served, states = play(source, [MISS, MISS, HIT, HIT, HIT, HIT])
        assert [c.params["side"] for c in served] == [
            "left",
            "left",
            "left",
            "left",
            "right",
            "right",
        ]
        assert [s["correction_trial"] for s in states] == [False, True, True, False, False, False]
        assert [s.get("correction_repeat") for s in states[1:3]] == [1, 2]
        assert source.next() is None
        assert source.n_correction_trials == 2

    def test_it_stops_after_the_most_repeats(self):
        source = self.source(max_repeats=2)
        served, states = play(source, [MISS, MISS, MISS, HIT])
        assert [s["correction_trial"] for s in states] == [False, True, True, False]

    def test_a_correction_with_no_answer_is_given_again_and_not_counted(self):
        source = self.source(max_repeats=1)
        _, states = play(source, [MISS, BROKE, BROKE, MISS, HIT])
        assert [s["correction_trial"] for s in states] == [False, True, True, True, False]
        assert source.n_correction_trials == 1

    def test_the_plan_underneath_is_not_used_up(self):
        source = self.source()
        served, states = play(source, [MISS, HIT, MISS, HIT, HIT, HIT])
        planned = [c for c, s in zip(served, states, strict=True) if not s["correction_trial"]]
        assert [c.params["side"] for c in planned] == ["left", "left", "right", "right"]
        assert [s["plan_trial"] for s in states if not s["correction_trial"]] == [1, 2, 3, 4]

    def test_a_trial_that_did_not_complete_is_the_schedulers_retry_not_a_correction(self):
        source = self.source()
        _, states = play(source, [BROKE, HIT, HIT, HIT, HIT])
        assert not any(s["correction_trial"] for s in states)
        assert [s["plan_attempt"] for s in states] == [1, 1, 1, 1, 2]

    def test_an_outcome_with_no_success_never_triggers_one(self):
        done = Outcome("DONE", completed=True)
        _, states = play(self.source(), [done] * 4)
        assert not any(s["correction_trial"] for s in states)

    def test_a_staircase_does_not_hear_the_corrections(self):
        cfg = SchedulerConfig(
            kind="staircase",
            staircase=StaircaseConfig(parameter="x", start=5.0, step=1.0, n_down=1, n_trials=3),
            correction_trials=CorrectionConfig(max_repeats=3),
        )
        source = make_scheduler(cfg, [], np.random.default_rng(0))
        served, states = play(source, [MISS, MISS, HIT, HIT, HIT])
        # The miss steps up once; its two corrections are at the value missed.
        assert [c.params["x"] for c in served] == [5.0, 5.0, 5.0, 6.0, 5.0]
        assert list(source.summary()["n_trials"]) == [3]

    def test_the_tasks_scorer_decides_what_a_miss_is(self):
        cfg = SchedulerConfig(kind="sequence", correction_trials=CorrectionConfig())
        slow = make_scheduler(
            cfg, [Condition({})], np.random.default_rng(0), score=lambda result: False
        )
        _, states = play(slow, [HIT, HIT, HIT, HIT])
        assert [s["correction_trial"] for s in states] == [False, True, True, True]

    def test_blocks_do_not_count_them(self):
        cfg = SchedulerConfig.model_validate(
            {
                "kind": "sequence",
                "shuffle": False,
                "correction_trials": {"max_repeats": 2},
                "blocks": {"n_blocks": 2, "breaks": False},
            }
        )
        source = make_scheduler(cfg, [Condition({"side": "left"})], np.random.default_rng(0))
        served, states = play(source, [MISS, HIT, HIT])
        assert [c.params["block"] for c in served] == [1, 1, 2]
        assert [s["correction_trial"] for s in states] == [False, True, False]
        assert list(source.summary()["n_completed"]) == [1, 1]

    def test_off_by_default_and_refused_below_one(self):
        cfg = SchedulerConfig(kind="sequence")
        assert cfg.correction_trials is None
        source = make_scheduler(cfg, [Condition({})], np.random.default_rng(0))
        assert not isinstance(source, CorrectionTrials)
        assert "correction_trial" not in play(source, [MISS])[1][0]
        with pytest.raises(ValidationError, match="max_repeats"):
            CorrectionConfig(max_repeats=0)

    def test_a_session_marks_them_on_the_row(self, tmp_path):
        outcomes = iter([MISS, HIT, HIT])
        harness = SessionHarness(
            tmp_path,
            source=CorrectionTrials(
                SimpleSequence([Condition({"side": "left"})] * 2, shuffle=False)
            ),
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(2, next(outcomes))]),
            declared_outcomes=(HIT, MISS),
        )
        harness.runner.run()
        rows = harness.recorder.trials
        assert [row["correction_trial"] for row in rows] == [False, True, False]
        assert rows[1]["correction_repeat"] == 1
        assert "plan_trial" not in rows[1]


class TestACorrectionDoesNotCrossAStageChange:
    def test_dropping_the_owed_correction(self):
        cells = [Condition({"side": "left"}), Condition({"side": "right"})]
        source = CorrectionTrials(SimpleSequence(cells, shuffle=False))
        first = source.next()
        source.record(first, result(MISS))
        assert source.drop_pending() is True
        assert source.drop_pending() is False
        served, states = play(source, [HIT])
        assert served[0].params["side"] == "right"
        assert states[0]["correction_trial"] is False
        assert source.n_correction_trials == 0

    def session(self, tmp_path, promote_at: float):
        curriculum = Curriculum(
            stages=[
                Stage(
                    name="easy",
                    criteria=StageCriteria(
                        window=2, min_trials=2, promote_when={"success_rate": promote_at}
                    ),
                ),
                Stage(name="real", criteria=StageCriteria(window=100, min_trials=100)),
            ]
        )
        supervisor = TrainingSupervisor(
            curriculum=curriculum,
            state=TrainingState(stage="easy"),
            task=DemoTask(),
            data_root=tmp_path,
            subject="t01",
            session_id="ses-001_run-01",
        )
        outcomes = iter([HIT, MISS, HIT, HIT, HIT])
        cells = [Condition({"side": side}) for side in ("a", "b", "c")]
        harness = SessionHarness(
            tmp_path,
            source=CorrectionTrials(SimpleSequence(cells, shuffle=False)),
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(2, next(outcomes))]),
            declared_outcomes=(HIT, MISS),
            training=supervisor,
        )
        harness.runner.run()
        return harness.recorder.trials

    def test_a_miss_that_changes_the_stage_is_not_corrected_at_the_new_one(self, tmp_path):
        # HIT, MISS: half right over two trials promotes, on the miss.
        rows = self.session(tmp_path, promote_at=0.5)
        assert [(row["stage"], row["side"], row["correction_trial"]) for row in rows] == [
            ("easy", "a", False),
            ("easy", "b", False),
            ("real", "c", False),
        ]

    def test_with_no_stage_change_the_miss_is_corrected(self, tmp_path):
        rows = self.session(tmp_path, promote_at=1.0)
        assert [(row["stage"], row["side"], row["correction_trial"]) for row in rows] == [
            ("easy", "a", False),
            ("easy", "b", False),
            ("easy", "b", True),
            ("easy", "c", False),
        ]


def observer(seed: int, **fields: Any) -> ReferenceObserver:
    fields = {"guess_rate": 0.5, **fields}
    return ReferenceObserver(0.30, rng=np.random.default_rng(seed), **fields)


class TestTheReferenceObserver:
    def test_its_function_is_the_one_quest_plus_fits(self):
        subject = observer(0, slope=3.5, lapse_rate=0.02)
        assert subject.p_success(0.0) == pytest.approx(0.5)
        assert subject.p_success(10.0) == pytest.approx(0.98)
        # At the Weibull's threshold: g + (1 - g - l)(1 - 1/e).
        assert subject.p_success(0.30) == pytest.approx(0.5 + 0.48 * (1 - np.exp(-1)))

    @pytest.mark.parametrize("scale", ["linear", "log10", "dB"])
    def test_intensity_for_is_its_inverse(self, scale):
        subject = ReferenceObserver(
            0.30 if scale == "linear" else -10.0,
            guess_rate=0.25,
            scale=scale,
            rng=np.random.default_rng(0),
        )
        for p in (0.3, 0.5, 0.707, 0.9):
            assert subject.p_success(subject.intensity_for(p)) == pytest.approx(p)
        with pytest.raises(ValueError, match="between"):
            subject.intensity_for(0.2)

    def test_its_answers_follow_the_function(self):
        subject = observer(3)
        x = subject.intensity_for(0.75)
        wins = sum(subject.respond(x) is OBSERVER_SUCCESS for _ in range(20000))
        assert wins / 20000 == pytest.approx(0.75, abs=0.01)

    def test_a_seed_reproduces_it(self):
        first = observer(5)
        second = observer(5)
        assert [first.respond(0.3) for _ in range(50)] == [second.respond(0.3) for _ in range(50)]

    def test_no_answers_come_at_their_rate_and_are_served_again(self):
        subject = observer(1, no_answer_rate=0.2)
        source = SimpleSequence([Condition({"c": 0.9})], n_repeats=200, shuffle=False)
        trials = run_observer(source, subject, "c")
        blanks = sum(t["outcome"] == OBSERVER_NO_ANSWER.name for t in trials)
        assert len(trials) - blanks == 200
        assert blanks / len(trials) == pytest.approx(0.2, abs=0.06)

    def test_what_it_refuses(self):
        rng = np.random.default_rng(0)
        with pytest.raises(TypeError):
            ReferenceObserver(0.3, rng=rng)  # type: ignore[call-arg]
        with pytest.raises(ValueError, match="lapse_rate"):
            ReferenceObserver(0.3, guess_rate=0.5, lapse_rate=0.6, rng=rng)
        with pytest.raises(ValueError, match="threshold"):
            ReferenceObserver(0.0, guess_rate=0.5, rng=rng)
        assert OBSERVER_FAILURE.success is False


# The tolerances the recovery tests state. Intensity units; the observer's
# threshold is 0.30. Over 20 seeded sessions the mean estimate is within
# MEAN_TOLERANCE of the true value, and every session within
# SESSION_TOLERANCE.
SEEDS = range(20)
MEAN_TOLERANCE = 0.02
SESSION_TOLERANCE = 0.06


class TestAdaptiveProceduresRecoverTheObserver:
    def quest(self, seed: int) -> float:
        cfg = QuestConfig(
            parameter="c",
            intensities=[round(float(x), 3) for x in np.linspace(0.05, 0.8, 31)],
            thresholds=[round(float(x), 3) for x in np.linspace(0.1, 0.6, 51)],
            n_alternatives=2,
            n_trials=200,
        )
        source = make_scheduler(
            SchedulerConfig(kind="questplus", quest=cfg), [], np.random.default_rng(seed)
        )
        run_observer(source, observer(1000 + seed), "c")
        return float(source.summary().iloc[0]["threshold"])

    def staircase(self, seed: int, **fields: Any) -> tuple[float, float, float]:
        cfg = StaircaseConfig(
            **{
                "parameter": "c",
                "start": 0.8,
                "step": 0.02,
                "n_reversals": 44,
                "min_value": 0.01,
                "max_value": 1.0,
                **fields,
            }
        )
        source = make_scheduler(
            SchedulerConfig(kind="staircase", staircase=cfg), [], np.random.default_rng(seed)
        )
        subject = observer(2000 + seed)
        run_observer(source, subject, "c")
        row = source.summary().iloc[0]
        true = subject.intensity_for(float(row["converges_on"]))
        return float(row["threshold"]), true, float(row["reversal_mean"])

    def test_quest_plus_recovers_the_threshold(self):
        estimates = np.array([self.quest(seed) for seed in SEEDS])
        assert abs(estimates.mean() - 0.30) <= MEAN_TOLERANCE
        assert np.abs(estimates - 0.30).max() <= SESSION_TOLERANCE

    def test_a_wrong_guess_rate_does_not(self):
        """The same observer under a QUEST+ told there are four alternatives:
        the estimate is off by more than the tolerance, which is what the
        tolerance is for."""
        cfg = QuestConfig(
            parameter="c",
            intensities=[round(float(x), 3) for x in np.linspace(0.05, 0.8, 31)],
            thresholds=[round(float(x), 3) for x in np.linspace(0.1, 0.6, 51)],
            n_alternatives=4,
            n_trials=200,
        )
        estimates = []
        for seed in SEEDS:
            source = make_scheduler(
                SchedulerConfig(kind="questplus", quest=cfg), [], np.random.default_rng(seed)
            )
            run_observer(source, observer(1000 + seed), "c")
            estimates.append(float(source.summary().iloc[0]["threshold"]))
        assert abs(np.mean(estimates) - 0.30) > MEAN_TOLERANCE

    @pytest.mark.parametrize(
        ("fields", "target"),
        [
            ({}, 0.5**0.5),
            ({"n_down": 1, "step_up": 0.03, "step_down": 0.01}, 0.75),
        ],
    )
    def test_a_staircase_recovers_the_intensity_at_its_convergence_point(self, fields, target):
        runs = [self.staircase(seed, **fields) for seed in SEEDS]
        estimates = np.array([run[0] for run in runs])
        true = runs[0][1]
        assert true == pytest.approx(observer(0).intensity_for(target))
        assert abs(estimates.mean() - true) <= MEAN_TOLERANCE
        assert np.abs(estimates - true).max() <= SESSION_TOLERANCE
        # The threshold (first reversals left out) is nearer than the mean
        # of every reversal, which the approach from the start pulls up.
        every_reversal = np.mean([run[2] for run in runs])
        assert abs(estimates.mean() - true) < abs(every_reversal - true)

    def test_interleaved_staircases_from_easy_and_hard_starts_agree(self):
        cfg = StaircaseConfig(
            parameter="c",
            start=0.5,
            step=0.02,
            n_reversals=44,
            min_value=0.01,
            max_value=1.0,
            interleave_by="start",
            starts={"easy": 0.9, "hard": 0.05},
        )
        conditions = [Condition({"start": "easy"}), Condition({"start": "hard"})]
        easy, hard = [], []
        for seed in SEEDS:
            source = make_scheduler(
                SchedulerConfig(kind="staircase", staircase=cfg),
                conditions,
                np.random.default_rng(seed),
            )
            run_observer(source, observer(3000 + seed), "c")
            summary = source.summary().set_index("staircase")["threshold"]
            easy.append(summary["easy"])
            hard.append(summary["hard"])
        true = observer(0).intensity_for(0.5**0.5)
        assert abs(np.mean(easy) - true) <= MEAN_TOLERANCE
        assert abs(np.mean(hard) - true) <= MEAN_TOLERANCE


class TestTheStaircaseExamplesAutomatedMode:
    def run_module(self, monkeypatch):
        monkeypatch.syspath_prepend(str(EXAMPLE))
        monkeypatch.delitem(sys.modules, "task", raising=False)
        spec = importlib.util.spec_from_file_location("staircase_example_run", EXAMPLE / "run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        monkeypatch.delitem(sys.modules, "task", raising=False)
        return module

    def args(self, **given):
        return argparse.Namespace(**{"data_root": None, "auto": False, **given})

    def test_an_automated_run_goes_to_the_rehearsal_root(self, monkeypatch, tmp_path):
        run = self.run_module(monkeypatch)
        rig_root = tmp_path / "data"
        assert run.session_data_root(rig_root, self.args(auto=True)) == tmp_path / "data-rehearsal"
        given = self.args(auto=True, data_root=str(tmp_path / "elsewhere"))
        assert run.session_data_root(rig_root, given) == tmp_path / "elsewhere-rehearsal"

    def test_a_run_with_a_subject_goes_to_the_data_root(self, monkeypatch, tmp_path):
        run = self.run_module(monkeypatch)
        rig_root = tmp_path / "data"
        assert run.session_data_root(rig_root, self.args()) == rig_root
        given = self.args(data_root=str(tmp_path / "elsewhere"))
        assert run.session_data_root(rig_root, given) == tmp_path / "elsewhere"

    def test_main_builds_the_session_on_that_root(self, monkeypatch, tmp_path):
        run = self.run_module(monkeypatch)
        built: dict[str, Any] = {}

        class Runner:
            def run(self):
                built["ran"] = True

        def build_session(**kwargs):
            built.update(kwargs)
            return Runner()

        monkeypatch.setattr(run, "build_session", build_session)
        monkeypatch.setattr(run, "_next_run", lambda data_root: 1)
        monkeypatch.setattr(
            sys, "argv", ["run.py", "--auto", "--data-root", str(tmp_path / "data")]
        )
        run.main()
        assert built["ran"]
        assert built["rig"].data_root == tmp_path / "data-rehearsal"
        assert built["response"] is not None
