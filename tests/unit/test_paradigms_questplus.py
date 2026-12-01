"""QUEST+ against the scientific review (D-01, D-02, D-18).

The guess rate is stated or derived from the number of alternatives, never
assumed; interleaved levels come in a random order; the posterior's spread
is reported beside its mean; a wider lapse grid can be asked for by name.
"""

from __future__ import annotations

import numpy as np
import pytest
from pydantic import ValidationError

from alhazen.core.engine import TrialResult
from alhazen.core.trial import Outcome
from alhazen.paradigms import QuestPlus, QuestPlusEstimator, weibull
from alhazen.paradigms.base import Condition
from alhazen.paradigms.config import QuestConfig, SchedulerConfig, make_scheduler
from alhazen.paradigms.questplus import LAPSE_GRIDS, guess_rates

HIT = Outcome("HIT", completed=True, success=True)
BROKE = Outcome("BROKE", completed=False)

GRID = [0.2, 0.5, 0.8]


def result(outcome: Outcome) -> TrialResult:
    return TrialResult(outcome=outcome, record={})


def drain(source, answer=lambda condition: HIT, limit=2000):
    served = []
    for _ in range(limit):
        condition = source.next()
        if condition is None:
            return served
        served.append(condition)
        source.record(condition, result(answer(condition)))
    raise AssertionError("scheduler never finished")


def quest_block(**fields) -> QuestConfig:
    return QuestConfig(parameter="contrast", intensities=GRID, thresholds=GRID, **fields)


class TestTheGuessRateIsStatedOrDerived:
    def test_an_estimator_with_no_guess_rate_is_refused(self):
        with pytest.raises(ValueError, match="guess rate"):
            QuestPlusEstimator(intensities=GRID, thresholds=GRID)

    def test_a_scheduler_with_no_guess_rate_is_refused(self):
        with pytest.raises(ValueError, match="guess rate"):
            QuestPlus("contrast", intensities=GRID, thresholds=GRID)

    @pytest.mark.parametrize(("n", "rate"), [(2, 0.5), (3, 1 / 3), (4, 0.25)])
    def test_it_is_one_over_the_number_of_alternatives(self, n, rate):
        estimator = QuestPlusEstimator(intensities=GRID, thresholds=GRID, n_alternatives=n)

        assert estimator.estimate()["lower_asymptote"] == pytest.approx(rate)

    def test_a_stated_rate_that_disagrees_with_the_alternatives_is_refused(self):
        with pytest.raises(ValueError, match="n_alternatives=2"):
            QuestPlusEstimator(
                intensities=GRID, thresholds=GRID, lower_asymptotes=[0.05], n_alternatives=2
            )

    def test_a_stated_rate_that_agrees_is_accepted(self):
        estimator = QuestPlusEstimator(
            intensities=GRID, thresholds=GRID, lower_asymptotes=[0.5], n_alternatives=2
        )

        assert estimator.estimate()["lower_asymptote"] == 0.5

    @pytest.mark.parametrize("n", [1, 0, -2, 2.5, True])
    def test_fewer_than_two_alternatives_is_refused(self, n):
        with pytest.raises(ValueError, match="n_alternatives"):
            guess_rates(None, n)

    @pytest.mark.parametrize("rates", [[], [-0.1], [1.0], [float("nan")]])
    def test_a_rate_that_is_not_a_probability_is_refused(self, rates):
        with pytest.raises(ValueError, match="lower_asymptotes"):
            guess_rates(rates, None)

    def test_a_detection_task_states_its_own_rate(self):
        assert guess_rates([0.0, 0.05], None) == (0.0, 0.05)

    def test_a_two_alternative_observer_is_recovered(self):
        """The reviewer's case: a 2AFC observer whose threshold a 5% guess
        rate put about 28% low. With the guess rate derived, the mean of
        many runs lands on the truth."""
        truth, estimates = 0.4, []
        levels = np.linspace(0.05, 1.0, 20)
        for seed in range(12):
            rng = np.random.default_rng(seed)
            estimator = QuestPlusEstimator(levels, levels, n_alternatives=2)
            for _ in range(120):
                x = estimator.next_intensity()
                estimator.add_response(x, bool(rng.random() < weibull(x, truth, 3.5, 0.5, 0.02)))
            estimates.append(estimator.estimate()["threshold"])

        assert np.mean(estimates) == pytest.approx(truth, rel=0.1)


class TestTheConfigBlock:
    def test_a_block_with_no_guess_rate_is_refused(self):
        with pytest.raises(ValidationError, match="n_alternatives"):
            quest_block()

    def test_the_alternatives_fill_in_the_rate_the_run_records(self):
        block = quest_block(n_alternatives=2)

        assert block.lower_asymptotes == [0.5]
        # What the run saves reads back to the same block.
        assert QuestConfig(**block.model_dump()) == block

    def test_a_mismatch_is_refused(self):
        with pytest.raises(ValidationError, match="n_alternatives=2"):
            quest_block(n_alternatives=2, lower_asymptotes=[0.05])

    def test_an_old_file_that_states_its_rate_still_reads_and_runs(self):
        old = {
            "kind": "questplus",
            "quest": {
                "parameter": "contrast",
                "intensities": GRID,
                "thresholds": GRID,
                "slopes": [3.5],
                "lower_asymptotes": [0.05],
                "lapse_rates": [0.02],
                "n_trials": 4,
                "scale": "linear",
                "interleave_by": None,
            },
        }
        cfg = SchedulerConfig(**old)
        source = make_scheduler(cfg, [], np.random.default_rng(0))

        assert cfg.quest.lower_asymptotes == [0.05]
        assert cfg.quest.lapse_rates == [0.02]
        assert len(drain(source)) == 4
        assert float(source.summary()["lower_asymptote"].iloc[0]) == pytest.approx(0.05)

    def test_the_scheduler_is_built_with_the_derived_rate(self):
        cfg = SchedulerConfig(kind="questplus", quest=quest_block(n_alternatives=4, n_trials=2))
        source = make_scheduler(cfg, [], np.random.default_rng(0))
        drain(source)

        assert float(source.summary()["lower_asymptote"].iloc[0]) == pytest.approx(0.25)


class TestTheLapseGrid:
    def test_the_default_is_unchanged(self):
        assert quest_block(n_alternatives=2).lapse_rates == [0.02]
        assert quest_block(n_alternatives=2).lapse_grid is None

    def test_the_monkey_grid_is_asked_for_by_name(self):
        block = quest_block(n_alternatives=2, lapse_grid="monkey")

        assert block.lapse_rates == list(LAPSE_GRIDS["monkey"])
        assert len(block.lapse_rates) > 1 and max(block.lapse_rates) >= 0.1
        assert QuestConfig(**block.model_dump()) == block

    def test_a_named_grid_beside_different_rates_is_refused(self):
        with pytest.raises(ValidationError, match="lapse_grid"):
            quest_block(n_alternatives=2, lapse_grid="monkey", lapse_rates=[0.02])

    def test_an_unknown_grid_is_refused(self):
        with pytest.raises(ValidationError):
            quest_block(n_alternatives=2, lapse_grid="mouse")

    def test_the_wider_grid_reaches_the_posterior(self):
        cfg = SchedulerConfig(
            kind="questplus", quest=quest_block(n_alternatives=2, lapse_grid="monkey", n_trials=1)
        )
        source = make_scheduler(cfg, [], np.random.default_rng(0))

        row = source.summary().iloc[0]
        assert row["lapse_rate"] == pytest.approx(np.mean(LAPSE_GRIDS["monkey"]))
        assert row["lapse_rate_sd"] > 0


def interleaved(rng=None, n_trials=20, **fields) -> QuestPlus:
    return QuestPlus(
        "contrast",
        intensities=GRID,
        thresholds=GRID,
        n_alternatives=2,
        n_trials=n_trials,
        interleave_by="speed",
        interleave_levels=[2.0, 8.0, 16.0],
        rng=rng,
        **fields,
    )


def speeds(source) -> list[float]:
    return [c.params["speed"] for c in drain(source)]


class TestInterleavedLevelsComeAtRandom:
    def test_the_order_is_not_a_cycle(self):
        order = speeds(interleaved(np.random.default_rng(1)))

        assert order[:9] != [2.0, 8.0, 16.0] * 3
        # A level follows itself sometimes: the next one cannot be told
        # from the last.
        assert any(a == b for a, b in zip(order, order[1:], strict=False))

    def test_every_level_still_gets_its_trials(self):
        order = speeds(interleaved(np.random.default_rng(1)))

        assert {level: order.count(level) for level in (2.0, 8.0, 16.0)} == {
            2.0: 20,
            8.0: 20,
            16.0: 20,
        }

    def test_a_seed_gives_the_same_order_and_another_seed_another(self):
        first = speeds(interleaved(np.random.default_rng(5)))

        assert speeds(interleaved(np.random.default_rng(5))) == first
        assert speeds(interleaved(np.random.default_rng(6))) != first

    def test_random_order_without_a_generator_is_refused(self):
        with pytest.raises(ValueError, match="rng"):
            interleaved(rng=None)

    def test_the_cycle_can_still_be_asked_for(self):
        order = speeds(interleaved(n_trials=2, interleave_order="round_robin"))

        assert order == [2.0, 8.0, 16.0, 2.0, 8.0, 16.0]

    def test_one_level_draws_nothing_from_the_generator(self):
        rng, untouched = np.random.default_rng(3), np.random.default_rng(3)
        source = QuestPlus(
            "contrast", intensities=GRID, thresholds=GRID, n_alternatives=2, n_trials=5, rng=rng
        )
        drain(source)

        assert rng.random() == untouched.random()

    def test_a_broken_trial_comes_back_unchanged_for_its_level(self):
        source = interleaved(np.random.default_rng(2), n_trials=3)
        first = source.next()
        source.record(first, result(BROKE))
        again = None
        for _ in range(200):
            condition = source.next()
            if condition.params["speed"] == first.params["speed"]:
                again = condition
                break
            source.record(condition, result(BROKE))

        assert again is not None and again.params == first.params
        assert int(source.summary()["n_trials"].sum()) == 0

    def test_a_config_interleaves_at_random_unless_told_otherwise(self):
        conditions = [Condition({"speed": s}) for s in (2.0, 8.0, 16.0)]

        def order(**fields):
            cfg = SchedulerConfig(
                kind="questplus",
                quest=quest_block(n_alternatives=2, n_trials=20, interleave_by="speed", **fields),
            )
            return speeds(make_scheduler(cfg, conditions, np.random.default_rng(4)))

        assert order()[:9] != [2.0, 8.0, 16.0] * 3
        assert order(interleave_order="round_robin")[:9] == [2.0, 8.0, 16.0] * 3


class TestTheSummaryReportsTheSpread:
    def test_every_parameter_has_its_sd_beside_its_mean(self):
        source = QuestPlus(
            "contrast", intensities=GRID, thresholds=GRID, n_alternatives=2, n_trials=3
        )
        columns = list(source.summary().columns)

        for name in ("threshold", "slope", "lower_asymptote", "lapse_rate"):
            assert columns.index(f"{name}_sd") == columns.index(name) + 1

    def test_the_sd_is_the_posteriors_own(self):
        estimator = QuestPlusEstimator(
            intensities=GRID, thresholds=GRID, slopes=[2.0, 4.0], n_alternatives=2
        )
        # Before any answer the posterior is the prior: flat over the grid.
        assert estimator.estimate_sd()["threshold"] == pytest.approx(np.std(GRID))
        assert estimator.estimate_sd()["slope"] == pytest.approx(1.0)
        assert estimator.estimate_sd()["lower_asymptote"] == 0.0

    def test_answers_narrow_it(self):
        levels = np.linspace(0.05, 1.0, 20)
        estimator = QuestPlusEstimator(levels, levels, n_alternatives=2)
        before = estimator.estimate_sd()["threshold"]
        rng = np.random.default_rng(0)
        for _ in range(80):
            x = estimator.next_intensity()
            estimator.add_response(x, bool(rng.random() < weibull(x, 0.4, 3.5, 0.5, 0.02)))

        assert 0 < estimator.estimate_sd()["threshold"] < before / 2

    def test_the_summary_names_the_prior_and_the_alternatives(self):
        source = QuestPlus(
            "contrast", intensities=GRID, thresholds=GRID, n_alternatives=2, n_trials=3
        )
        row = source.summary().iloc[0]

        assert row["prior"] == "uniform_over_grid"
        assert row["n_alternatives"] == 2
