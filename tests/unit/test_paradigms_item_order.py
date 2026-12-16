"""Item-spaced planned and served order, and balanced partner assignment."""

from __future__ import annotations

import csv
import json
import time
from collections import Counter
from itertools import permutations, product

import numpy as np
import pytest
from pydantic import ValidationError
from test_paradigms_trial_order import BROKE, serve

from alhazen import Model, RigConfig, Task, TrialPlan, outcomes
from alhazen.config.loader import load_params
from alhazen.core.commands import Command
from alhazen.core.events import EventSchema
from alhazen.data.journal import read_journal
from alhazen.devices.eyetracker import GazeSample
from alhazen.devices.eyetracker.scripted import ScriptedTracker
from alhazen.errors import ConfigError
from alhazen.modes import Mode
from alhazen.modes.rehearsal import shrink_params
from alhazen.modes.session import build_mode_session
from alhazen.modes.simulation import Simulation
from alhazen.paradigms import (
    BlockConfig,
    BlockPlan,
    Condition,
    ConstantStimuli,
    SchedulerConfig,
    SimpleSequence,
    balanced_partners,
    item_order,
    make_scheduler,
)
from alhazen.paradigms.item_order import retry_position
from alhazen.session.recover import recover_run
from alhazen.task import duration
from alhazen.testing import FakeClock
from support import COMPLETED, MONITOR, RunForFrames, ScriptedCommands, SessionHarness


def cells(items):
    return [Condition({"item": item}) for item in items]


def realistic_single_item_design():
    return [
        Condition({"item": f"img{i:02d}", "gap": gap})
        for i in range(12)
        for gap in (0.1, 0.2, 0.3, 0.5, 1)
    ]


def lag_distribution(orders):
    gaps = []
    full_windows = windows = 0
    for order in orders:
        last = {}
        for i, item in enumerate(order):
            if item in last:
                gaps.append(i - last[item])
            last[item] = i
        for i in range(0, len(order), 12):
            full_windows += len(set(order[i : i + 12])) == 12
            windows += 1
    return float(np.percentile(gaps, 95)), max(gaps), full_windows / windows


def constrained_swap_reference(rng, distance):
    # Symmetric within-repeat transpositions, rejected only for a spacing
    # violation. This is an independent reference, not a proof of mixing.
    order = rng.permutation(12).tolist() * 25
    for repeat, a, b in rng.integers([5, 60, 60], size=(5000, 3)).tolist():
        a += repeat * 60
        b += repeat * 60
        order[a], order[b] = order[b], order[a]
        if any(
            order[i] == order[j]
            for i in (a, b)
            for j in range(max(0, i - distance + 1), min(len(order), i + distance))
            if j != i
        ):
            order[a], order[b] = order[b], order[a]
    return order


def check_distances(conditions, states, minimum, used):
    last = {}
    for index, (condition, state) in enumerate(zip(conditions, states, strict=True)):
        items = used(condition)
        distances = [index - last[item] for item in items if item in last]
        gap = min(distances, default=None)
        assert state["item_distance"] == gap
        assert state["item_distance_shortfall"] == (gap is not None and gap < minimum)
        last.update(dict.fromkeys(items, index))


class TestItemPlans:
    @pytest.mark.parametrize("distance", [2, 4])
    def test_low_distances_preserve_lag_variation(self, distance):
        design = realistic_single_item_design()
        planned, reference, shuffled = [], [], []
        for seed in range(40):
            source = SimpleSequence(
                design,
                rng=np.random.default_rng(seed),
                balanced=True,
                n_repeats=5,
                item_keys="item",
                min_item_distance=distance,
            )
            assert not source.item_order_fallback
            trials, states = serve(source)
            assert not any(state["item_distance_shortfall"] for state in states)
            planned.append([int(c.params["item"][3:]) for c in trials])
            reference.append(constrained_swap_reference(np.random.default_rng(seed), distance))
            rng = np.random.default_rng(seed)
            shuffled.append([i for _ in range(5) for i in rng.permutation(60) // 5])
        for order in reference:
            assert all(
                order[i] != order[i + j] for j in range(1, distance) for i in range(len(order) - j)
            )
        actual = lag_distribution(planned)
        constrained = lag_distribution(reference)
        plain = lag_distribution(shuffled)
        print(f"d={distance} (p95, max, full-window fraction): {actual=}, {constrained=}, {plain=}")
        assert actual[0] > 24 and actual[1] > 48
        assert abs(actual[0] - constrained[0]) <= 3
        assert actual[2] < 0.05
        assert abs(actual[2] - constrained[2]) < 0.03
        assert plain[2] < 0.05

    @pytest.mark.parametrize("seed", [0, 1])
    @pytest.mark.parametrize("distance", [5, 9, 12, 13])
    def test_realistic_balanced_single_item_plan(self, seed, distance):
        design = realistic_single_item_design()

        def schedule():
            source = SimpleSequence(
                design,
                rng=np.random.default_rng(seed),
                balanced=True,
                n_repeats=5,
                item_keys="item",
                min_item_distance=distance,
            )
            return serve(source)

        start = time.perf_counter()
        if distance == 13:
            with pytest.raises(
                ValueError,
                match=r"13 is proven infeasible for 300 trials and 12 items; .*"
                r"largest feasible distance is 12; proven upper bound is 12 "
                r"\(25 occurrences need .*300 trials\)",
            ):
                schedule()
        else:
            trials, states = schedule()
            again, _ = schedule()
            assert [c.key() for c in trials] == [c.key() for c in again]
            assert len(trials) == 300
            expected = Counter(c.key() for c in design)
            for repeat in range(5):
                assert Counter(c.key() for c in trials[60 * repeat : 60 * (repeat + 1)]) == expected
            check_distances(trials, states, distance, lambda c: {c.params["item"]})
            assert not any(s["item_distance_shortfall"] for s in states)
        assert time.perf_counter() - start < 3.0

    @pytest.mark.parametrize("seed", range(6))
    @pytest.mark.parametrize("distance", [3, 4, 5, 6])
    def test_realistic_balanced_two_item_block(self, seed, distance):
        ids = [f"img{i:02d}" for i in range(10)]

        # At distance 5, every five trials must cover all ten items, so
        # sliding that window forces the same pair every five trials.
        def exclude(item, partner):
            return (ids.index(item) ^ 1) != ids.index(partner)

        partners = balanced_partners(
            ids, 12, np.random.default_rng(0), exclude=exclude if distance == 5 else None
        )
        conditions = [
            Condition({"item": item, "partner": partner})
            for item, row in partners.items()
            for partner in row
        ]
        start = time.perf_counter()

        def schedule():
            return BlockPlan(
                [
                    SimpleSequence(
                        conditions,
                        rng=np.random.default_rng(seed),
                        balanced=True,
                        item_keys=("item", "partner"),
                        min_item_distance=distance,
                    )
                ]
            )

        if distance == 6:
            with pytest.raises(
                ValueError, match=r"6 is proven infeasible.*proven upper bound is 5"
            ):
                schedule()
            assert time.perf_counter() - start < 3.0
            return
        trials, states = serve(schedule())
        assert len(trials) == 120
        assert Counter((c.params["item"], c.params["partner"]) for c in trials) == Counter(
            (c.params["item"], c.params["partner"]) for c in conditions
        )
        check_distances(trials, states, distance, lambda c: {c.params["item"], c.params["partner"]})
        assert not any(s["item_distance_shortfall"] for s in states)
        assert time.perf_counter() - start < 3.0

    def test_budget_exhaustion_reports_an_interval_not_infeasibility(self, monkeypatch):
        monkeypatch.setattr(item_order, "_SEARCH_WORK", 0)
        design = [Condition({"pair": pair}) for pair in ("ab", "ac", "xy", "uv")]
        with pytest.raises(
            ValueError,
            match=r"search budget exhausted \(not proven infeasible\).*"
            r"verified feasible distance is at least 1; proven upper bound is 3",
        ):
            SimpleSequence(
                design,
                rng=np.random.default_rng(1),
                item_keys=lambda c: tuple(c.params["pair"]),
                min_item_distance=3,
            )

    def test_large_count_bound_does_not_run_diagnostic_search(self, monkeypatch):
        def fail_on_search(*args):
            pytest.fail(
                "a large plan with a conclusive count bound must not search lower distances"
            )

        monkeypatch.setattr(item_order, "_find_order", fail_on_search)
        design = [Condition({"pair": pair}) for pair in ("ab", "xy") for _ in range(25)]
        with pytest.raises(
            ValueError,
            match=r"proven infeasible.*verified feasible distance is at least 1; "
            r"proven upper bound is 2",
        ):
            SimpleSequence(
                design,
                rng=np.random.default_rng(0),
                item_keys=lambda c: tuple(c.params["pair"]),
                min_item_distance=3,
            )

    @pytest.mark.parametrize("balanced", [False, True])
    def test_deterministic_multi_item_factorial_order_across_blocks(self, balanced):
        def plan(seed):
            cfg = SchedulerConfig(
                kind="constant",
                n_per_condition=3,
                balance_over_time=balanced,
                item_keys=["item", "partner"],
                min_item_distance=2,
                blocks=BlockConfig(n_blocks=3, breaks=False),
            )
            conditions = [Condition({"item": a, "partner": b}) for a, b in product("abc", "xyz")]
            source = make_scheduler(cfg, conditions, np.random.default_rng(seed))
            assert source.min_item_distance == 2
            trials, states = serve(source)
            check_distances(trials, states, 2, lambda c: {c.params["item"], c.params["partner"]})
            assert not any(s["item_distance_shortfall"] for s in states)
            if balanced:
                for i in range(0, len(trials), 9):
                    assert {c.key() for c in trials[i : i + 9]} == {
                        (("block", i // 27 + 1), *c.key()) for c in conditions
                    }
            return [c.key() for c in trials], states

        orders = set()
        for seed in range(12):
            order, states = plan(seed)
            assert (order, states) == plan(seed)
            orders.add(tuple(order))
        assert len(orders) > 1

    def test_block_shuffle_and_callable(self):
        for seed in range(10):
            rng = np.random.default_rng(seed)
            blocks = [
                SimpleSequence(
                    [Condition({"items": (a, a), "set": b}) for a in "abcd"],
                    rng=rng,
                    item_keys=lambda c: c.params["items"],
                    min_item_distance=4,
                )
                for b in range(4)
            ]
            source = BlockPlan(blocks, rng=rng, shuffle_blocks=True)
            trials, states = serve(source)
            check_distances(trials, states, 4, lambda c: set(c.params["items"]))
            assert not any(s["item_distance_shortfall"] for s in states)
            assert len({c.params["set"] for c in trials}) == 4

    def test_exact_infeasible_distance_for_overlapping_items(self):
        # Each item occurs only twice in four trials (individual bound 3).
        # Three two-item trials are pairwise conflicting, so they cannot even
        # all be non-adjacent with only one spacer.
        grids = [Condition({"pair": pair}) for pair in ("ab", "ac", "bc", "xy")]
        with pytest.raises(
            ValueError,
            match=r"4 trials and 5 items; trials per item: .*largest feasible distance is 1",
        ):
            SimpleSequence(
                grids,
                rng=np.random.default_rng(0),
                item_keys=lambda c: tuple(c.params["pair"]),
                min_item_distance=2,
            )

    def test_cross_block_infeasibility_with_fixed_order(self):
        a = SimpleSequence(cells("abc"), shuffle=False, item_keys="item", min_item_distance=2)
        b = SimpleSequence(cells("cde"), shuffle=False, item_keys="item", min_item_distance=2)
        with pytest.raises(ValueError, match="6 trials.*largest feasible distance is 1"):
            BlockPlan([a, b])


class TestItemRetries:
    def test_retry_uses_first_allowed_position_after_random_draw(self):
        # Seed 11 draws position 2 in the four remaining trials, which would
        # land immediately before the second a. The first legal position
        # after that is at the tail (two trials after the second a).
        source = SimpleSequence(
            cells("abcad"),
            rng=np.random.default_rng(11),
            shuffle=False,
            item_keys="item",
            min_item_distance=2,
            retry="random_later",
            retry_min_distance=2,
        )
        trials, states = serve(source, lambda index, _: BROKE if index == 0 else COMPLETED)
        assert [c.params["item"] for c in trials] == list("abcada")
        assert [s["plan_attempt"] for s in states] == [1, 1, 1, 1, 1, 2]
        check_distances(trials, states, 2, lambda c: {c.params["item"]})
        assert not any(s["item_distance_shortfall"] for s in states)

    def test_multiple_failures_across_blocks_and_best_effort(self):
        blocks = [
            SimpleSequence(cells("abc"), shuffle=False, item_keys="item", min_item_distance=3)
            for _ in range(3)
        ]
        source = BlockPlan(blocks, breaks=False)
        trials, states = serve(source, lambda i, _: BROKE if i in (0, 8) else COMPLETED)
        assert [c.params["block"] for c in trials] == [1] * 4 + [2] * 3 + [3] * 4
        check_distances(trials, states, 3, lambda c: {c.params["item"]})
        assert states[3]["plan_attempt"] == 2
        assert states[3]["item_distance"] == 3
        assert states[3]["item_retry_best_effort"]
        assert states[4]["item_distance_shortfall"]  # retry before next block's first trial
        assert states[-1]["plan_attempt"] == 2
        assert states[-1]["item_distance_shortfall"]

    def test_repeated_failures_eventually_finish_when_trials_complete(self):
        source = ConstantStimuli(
            {"item": ["a"]}, shuffle=False, item_keys="item", min_item_distance=10
        )
        trials, states = serve(source, lambda i, _: BROKE if i < 5 else COMPLETED)
        assert len(trials) == 6
        assert [s["item_distance"] for s in states] == [None, 1, 1, 1, 1, 1]
        assert [s["plan_attempt"] for s in states] == list(range(1, 7))

    def test_placement_matches_exhaustive_scoring(self):
        a, b = frozenset("a"), frozenset("b")
        for flags in product([a, b], repeat=6):
            queued, future = flags[:4], flags[4:]
            indexes = [i for i, items in enumerate(flags, start=1) if items == a]
            for previous, normal, minimum in product(range(1, 4), range(5), range(2, 5)):

                def gap(pos, indexes=indexes, previous=previous):
                    return min(
                        [pos + previous] + [pos + 1 - i if i <= pos else i - pos for i in indexes]
                    )

                expected = max(range(normal, 5), key=lambda pos: (min(gap(pos), minimum), -pos))
                assert retry_position(a, previous, queued, future, normal, 4, minimum) == (
                    expected,
                    gap(expected) < minimum,
                )


class ItemParams(Model):
    paradigm: SchedulerConfig


class ItemTask(Task):
    name = "item-task"
    events = EventSchema(())
    outcomes = outcomes(DONE=dict(completed=True, success=True))
    params_model = ItemParams

    def conditions(self, rng):
        return cells("abc")

    def build_trial(self, setup):
        return TrialPlan(phases=[RunForFrames(1, self.outcomes["DONE"])])

    def simulation(self, seed):
        gaze = GazeSample(gx=MONITOR.width_px / 2, gy=MONITOR.height_px / 2, t=0.0)
        return Simulation(tracker=ScriptedTracker([(0.0, gaze)], FakeClock()))


class TestItemRecordsAndConfig:
    def test_structured_fallback_is_recorded_for_the_served_block_plan(self, monkeypatch, tmp_path):
        monkeypatch.setattr(item_order, "_SEARCH_WORK", 0)
        source = BlockPlan(
            [
                SimpleSequence(
                    cells("abcdabcd"),
                    rng=np.random.default_rng(seed),
                    item_keys="item",
                    min_item_distance=4,
                )
                for seed in (4, 5)
            ]
        )
        assert source.item_order_fallback
        harness = SessionHarness(tmp_path, source=source)
        harness.runner.run()
        card = json.loads(harness.paths.session_json_path.read_text(encoding="utf-8"))
        assert card["min_item_distance"] == 4
        assert card["item_order_fallback"] is True
        assert "WARNING" in harness.paths.log_path.read_text(encoding="utf-8")
        assert "item spacing used the structured round-based fallback" in (
            harness.paths.log_path.read_text(encoding="utf-8")
        )
        assert len(harness.recorder.trials) == 16
        assert not any(row["item_distance_shortfall"] for row in harness.recorder.trials)

    def test_config_load_and_off_serialization(self, tmp_path):
        assert not {"item_keys", "min_item_distance"} & SchedulerConfig().model_dump().keys()
        path = tmp_path / "params.yaml"
        path.write_text("paradigm: {item_keys: item}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="item_keys and a positive min_item_distance"):
            load_params(path, ItemParams)
        with pytest.raises(ValidationError, match="requires kind 'sequence' or 'constant'"):
            SchedulerConfig(kind="adjustment", item_keys=["item"], min_item_distance=2)
        with pytest.raises(ValidationError, match="incompatible with correction_trials"):
            SchedulerConfig(item_keys="item", min_item_distance=2, correction_trials={})
        with pytest.raises(ValidationError, match="one or more non-empty condition keys"):
            SchedulerConfig(item_keys=[], min_item_distance=2)
        with pytest.raises(ValidationError, match="min_item_distance must be 0 or more"):
            SchedulerConfig(min_item_distance=-1)
        cfg = SchedulerConfig(item_keys="missing", min_item_distance=2)
        with pytest.raises(
            ConfigError, match="paradigm sequence:.*missing condition key 'missing'"
        ):
            make_scheduler(cfg, cells("abc"), np.random.default_rng(0))

    def test_the_duration_drain_and_headless_simulation(self, tmp_path):
        cfg = SchedulerConfig(
            item_keys="item",
            min_item_distance=3,
            balance_over_time=True,
            n_per_condition=2,
            blocks=BlockConfig(n_blocks=2),
        )
        params = ItemParams(paradigm=cfg)
        task = ItemTask(params)
        schedule = duration.default_schedule(task, params, duration.scratch_rng())
        assert [len(block) for block in schedule.blocks] == [6, 6]
        assert schedule.breaks == 1

        built = build_mode_session(
            Mode.SIMULATE,
            rig=RigConfig(monitor=MONITOR, data_root=tmp_path),
            task=task,
            subject="participant",
            session=1,
            headless=True,
            clock=FakeClock(),
        )
        built.runner.run()
        (path,) = built.data_root.rglob("*_trials.csv")
        with path.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 12
        assert [row["item_distance"] for row in rows] == ["", "", ""] + ["3"] * 9
        (card,) = built.data_root.rglob("session.json")
        assert json.loads(card.read_text(encoding="utf-8"))["min_item_distance"] == 3

    def test_rehearsal_cannot_shorten_a_plan_that_needs_its_spacers(self):
        # Three branches can only be separated by x. With one copy of x
        # they cannot all be joined; with two copies, abab-x-cdcd-x-efef works.
        branches = ("ab", "cd", "ef")
        used = {
            a: tuple(
                "".join(sorted((a, b))) for branch in branches if a not in branch for b in branch
            )
            for a in "abcdef"
        } | {"x": ()}
        conditions = [Condition({"items": v, "name": k}) for k, v in used.items()]

        def item_keys(condition):
            return condition.params["items"]

        with pytest.raises(ValueError, match="largest feasible distance is 1"):
            SimpleSequence(
                conditions, rng=np.random.default_rng(0), item_keys=item_keys, min_item_distance=2
            )
        SimpleSequence(
            conditions,
            n_repeats=2,
            rng=np.random.default_rng(0),
            item_keys=item_keys,
            min_item_distance=2,
        )
        params = ItemParams(
            paradigm=SchedulerConfig(item_keys="item", min_item_distance=2, n_per_condition=2)
        )
        assert shrink_params(params) == (params, [])

    def test_paused_attempt_counts_and_is_recorded_only_when_enabled(self, tmp_path):
        for minimum in (0, 2):
            source = SimpleSequence(
                cells("a"),
                shuffle=False,
                item_keys="item" if minimum else None,
                min_item_distance=minimum,
            )
            harness = SessionHarness(
                tmp_path / str(minimum), source=source, commands=ScriptedCommands([[Command.PAUSE]])
            )
            harness.runner.run()
            rows = harness.recorder.trials
            assert source.remaining() == 0
            card = json.loads(harness.paths.session_json_path.read_text(encoding="utf-8"))
            if minimum:
                assert [row["outcome"] for row in rows] == ["PAUSED", "COMPLETED"]
                assert [row["item_distance"] for row in rows] == [None, 1]
                assert rows[-1]["item_distance_shortfall"]
                assert [row["plan_attempt"] for row in rows] == [1, 2]
                assert card["min_item_distance"] == minimum
                assert card["item_order_fallback"] is False
                assert "trial 1 attempt 1: PAUSED — not completed, condition queued for retry" in (
                    harness.paths.log_path.read_text(encoding="utf-8")
                )
            else:
                assert len(rows) == 1
                assert "item_distance" not in rows[0]
                assert "min_item_distance" not in card
                assert "item_order_fallback" not in card
            self.check_journal_replay(harness)

    def test_quitting_mid_trial_keeps_the_attempt_row(self, tmp_path):
        source = SimpleSequence(cells("ab"), shuffle=False, item_keys="item", min_item_distance=2)
        harness = SessionHarness(
            tmp_path,
            source=source,
            commands=ScriptedCommands([[Command.QUIT]]),
            score=lambda row: pytest.fail("quit must not score"),
        )
        harness.runner.run()
        (row,) = harness.recorder.trials
        assert row["outcome"] == "ABORTED" and not row["completed"]
        assert row["item_distance"] is None
        assert source.remaining() == 2
        assert "TRIAL_END" not in harness.collector.names()
        card = json.loads(harness.paths.session_json_path.read_text(encoding="utf-8"))
        assert card["status"] == "stopped"
        assert card["status_reason"] == "operator quit during trial 1"
        log = harness.paths.log_path.read_text(encoding="utf-8")
        assert "trial 1 attempt 1: ABORTED — not completed, condition queued for retry" in log
        assert (
            "session end: stopped (operator quit during trial 1) — "
            "1 trials served, 1 rows recorded (ABORTED 1)"
        ) in log
        with harness.paths.trials_path.open(newline="", encoding="utf-8") as handle:
            (saved,) = csv.DictReader(handle)
        assert saved["item_distance"] == ""
        self.check_journal_replay(harness)

    @staticmethod
    def check_journal_replay(harness):
        paths = harness.paths
        files = (paths.trials_path, paths.events_path, paths.frames_path)
        before = [path.read_bytes() for path in files]
        journal = read_journal(paths.journal_path)
        assert journal.trials == harness.recorder.trials
        recovered = recover_run(paths.run_dir, force=True)
        assert not recovered.problems
        assert [path.read_bytes() for path in files] == before


class TestBalancedPartners:
    def test_pair_and_partner_counts_over_seeds(self):
        for size, uses, seed in product(range(2, 7), range(1, 9), range(5)):
            items = list("abcdef")[:size]
            partners = balanced_partners(items, uses, np.random.default_rng(seed))
            assert partners == balanced_partners(items, uses, np.random.default_rng(seed))
            assert Counter(p for row in partners.values() for p in row) == dict.fromkeys(
                items, uses
            )
            for item, row in partners.items():
                counts = Counter(row)
                assert item not in counts
                assert {counts[p] for p in items if p != item} <= {
                    uses // (size - 1),
                    (uses + size - 2) // (size - 1),
                }

    def test_exclusions_balance_eligible_pairs(self):
        for seed in range(10):
            partners = balanced_partners(
                list("abxy"),
                5,
                np.random.default_rng(seed),
                exclude=lambda a, b: (a in "ab") == (b in "ab"),
            )
            assert Counter(p for row in partners.values() for p in row) == dict.fromkeys("abxy", 5)
            for item, row in partners.items():
                assert set(row).isdisjoint("ab" if item in "ab" else "xy")
                assert sorted(Counter(row).values()) == [2, 3]

    def test_asymmetric_exclusions_minimize_pair_imbalance(self):
        items = "abcd"
        permitted = {"ab", "ac", "ad", "ba", "bc", "ca", "cd", "da", "db", "dc"}
        matches = [
            [a + b for a, b in zip(items, assignment, strict=True)]
            for assignment in permutations(items)
            if all(a + b in permitted for a, b in zip(items, assignment, strict=True))
        ]
        for uses in range(1, 5):
            optimum = min(
                sum(n * n for n in Counter(p for matching in choice for p in matching).values())
                for choice in product(matches, repeat=uses)
            )
            partners = balanced_partners(
                list(items), uses, np.random.default_rng(0), lambda a, b: a + b not in permitted
            )
            assert Counter(p for row in partners.values() for p in row) == dict.fromkeys(
                items, uses
            )
            pair_counts = Counter(a + b for a, row in partners.items() for b in row)
            assert pair_counts.keys() <= permitted
            assert sum(n * n for n in pair_counts.values()) == optimum

    def test_exclusions_without_perfect_matching_refuse(self):
        # Every item has incoming and outgoing edges, but a and b both
        # need c and cannot take c simultaneously.
        with pytest.raises(ValueError, match="no perfect matching"):
            balanced_partners(
                list("abcd"),
                3,
                np.random.default_rng(0),
                exclude=lambda a, b: a + b not in {"ac", "bc", "ca", "cb", "cd", "dc"},
            )
        with pytest.raises(ValueError, match="no eligible partner"):
            balanced_partners(list("ab"), 1, np.random.default_rng(0), exclude=lambda a, b: True)
        with pytest.raises(ValueError, match="at least two"):
            balanced_partners(["a"], 1, np.random.default_rng(0))
        assert balanced_partners(["a"], 0, np.random.default_rng(0)) == {"a": []}
