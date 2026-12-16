"""Declaring a paradigm in a config file, and building it.

A task's params model carries a ``paradigm: SchedulerConfig`` field, and
``Task.make_source`` turns it into a scheduler. That is what lets the choice
between "every condition twice" and "a QUEST+ staircase per speed" be a config
edit rather than a code edit — which is the difference between an experimenter
changing a design and an experimenter needing a programmer.

Each kind reads its own nested block, so a config that names ``questplus``
without a ``quest`` block fails at load with that said plainly, instead of
building something with silent defaults.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, Literal

import numpy as np
from pydantic import (
    BaseModel,
    ConfigDict,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from alhazen.config.models import Model
from alhazen.config.sections import section
from alhazen.core.engine import TrialResult
from alhazen.errors import ConfigError
from alhazen.paradigms.adjustment import AdjustmentTrials
from alhazen.paradigms.base import Condition, RetryPlacement, SimpleSequence, TrialSource
from alhazen.paradigms.blocks import BlockPlan
from alhazen.paradigms.constant import ConstantStimuli
from alhazen.paradigms.correction import CorrectionTrials
from alhazen.paradigms.factors import BalancedFactors
from alhazen.paradigms.item_order import condition_keys
from alhazen.paradigms.questplus import (
    LAPSE_GRIDS,
    InterleaveOrder,
    QuestPlus,
    StimScale,
    guess_rates,
)
from alhazen.paradigms.staircase import InterleavedStaircases, UpDownStaircase


class StaircaseConfig(Model):
    """A transformed up-down staircase over one condition parameter."""

    parameter: str
    start: float
    step: float
    n_up: int = 1
    n_down: int = 2  # 2-down-1-up converges on 70.7% correct
    # Weighted up-down: a step up or down that differs from `step`. Unset
    # is `step`. Unequal steps move the convergence point
    # (staircase.convergence_point).
    step_up: float | None = None
    step_down: float | None = None
    # How many of the first reversals the threshold estimate leaves out.
    discard_reversals: int = 4
    n_reversals: int | None = None
    n_trials: int | None = None
    min_value: float | None = None
    max_value: float | None = None
    # One independent staircase per level of this condition key, interleaved.
    interleave_by: str | None = None
    # A start for each interleaved level, by the level's name:
    # {easy: 0.9, hard: 0.1}. A level not named starts at `start`.
    starts: dict[str, float] | None = None

    @model_validator(mode="after")
    def _valid(self) -> StaircaseConfig:
        if self.step <= 0:
            raise ValueError("step must be > 0")
        for name in ("step_up", "step_down"):
            given = getattr(self, name)
            if given is not None and given <= 0:
                raise ValueError(f"{name} must be > 0")
        if self.discard_reversals < 0:
            raise ValueError("discard_reversals must be 0 or more")
        if self.starts is not None:
            if self.interleave_by is None:
                raise ValueError(
                    "starts gives a start to each interleaved staircase, so it needs "
                    "interleave_by. One staircase starts at start"
                )
            for level, value in self.starts.items():
                low, high = self.min_value, self.max_value
                if (low is not None and value < low) or (high is not None and value > high):
                    raise ValueError(
                        f"starts: {level!r} starts at {value}, outside min_value and "
                        f"max_value ({low} to {high})"
                    )
        if self.n_reversals is None and self.n_trials is None:
            raise ValueError("give n_reversals, n_trials, or both — a staircase must stop")
        return self


class QuestConfig(Model):
    """A QUEST+ staircase: the grids its posterior lives on.

    The prior is uniform over every combination of the four grids
    (``paradigms/questplus.py``).
    """

    parameter: str
    intensities: list[float]
    thresholds: list[float]
    slopes: list[float] = [3.5]
    # The guess rate has no default. Give n_alternatives (the rate is then
    # 1/n and is filled in here, so the run's saved config states it) or
    # lower_asymptotes (a task with no forced choice). Both are accepted
    # only when they agree; neither is refused.
    lower_asymptotes: list[float] | None = None
    n_alternatives: int | None = None
    lapse_rates: list[float] = [0.02]
    # A named lapse grid (questplus.LAPSE_GRIDS) in place of lapse_rates:
    # "monkey" is 0 to 20%. Unset keeps lapse_rates as written.
    lapse_grid: Literal["monkey"] | None = None
    n_trials: int = 60
    scale: StimScale = "linear"
    interleave_by: str | None = None
    # How the next interleaved level is chosen: drawn at random among the
    # levels with trials left, or "round_robin", the fixed cycle of earlier
    # versions.
    interleave_order: InterleaveOrder = "random"

    @model_validator(mode="after")
    def _valid(self) -> QuestConfig:
        if not self.intensities or not self.thresholds:
            raise ValueError("intensities and thresholds must both be non-empty")
        if self.n_trials < 1:
            raise ValueError("n_trials must be >= 1")
        # The model is frozen, so the two derived grids are set past it. A
        # saved config then holds both the request and what it came to, and
        # reads back to the same block.
        rates = guess_rates(self.lower_asymptotes, self.n_alternatives)
        object.__setattr__(self, "lower_asymptotes", list(rates))
        if self.lapse_grid is not None:
            grid = list(LAPSE_GRIDS[self.lapse_grid])
            if "lapse_rates" in self.model_fields_set and self.lapse_rates != grid:
                raise ValueError(
                    f"lapse_grid: {self.lapse_grid} is the lapse rates {grid}, but "
                    f"lapse_rates gives {self.lapse_rates}. Give one of the two"
                )
            object.__setattr__(self, "lapse_rates", grid)
        return self


class BlockConfig(Model):
    """Runs and blocks wrapped around whichever scheduler was chosen."""

    n_blocks: int = 1
    # Where a block ends, in COMPLETED trials. It is the block length of an
    # adaptive kind, which shares one estimator across blocks and has no
    # plan of its own to end on. A queue-based kind already ends each block
    # when that block's plan (cells x n_per_condition) is done, so here it may
    # not be smaller than the plan — make_scheduler refuses a bound that
    # could only abandon planned trials.
    trials_per_block: int | None = None
    # Whether the session pauses for a rest between blocks (BlockPlan). Off
    # for a design whose blocks are analysis structure only.
    breaks: bool = True
    # Whether the eye tracker's calibration is validated again at the end of
    # every break, before the next block's first trial. SPACE on the rest
    # screen (or the live monitor's Resume) runs the same validation the pause
    # menu's V runs; the next block starts once it passes, or once the
    # experimenter resumes on one that did not from its amber heading. A
    # validation the experimenter already ran during the break counts
    # (docs/eye-tracker.md, "Validation at block breaks"). It needs breaks —
    # refused below without them — and a session with an eye tracker, which
    # the session refuses to start without. Off unless a design asks for it.
    validate_after_break: bool = False

    @model_validator(mode="after")
    def _valid(self) -> BlockConfig:
        if self.n_blocks < 1:
            raise ValueError("n_blocks must be >= 1")
        if self.trials_per_block is not None and self.trials_per_block < 1:
            raise ValueError("trials_per_block must be >= 1")
        if self.validate_after_break and not self.breaks:
            # Refused rather than ignored: a config that says the calibration
            # is checked between blocks, on a design with no breaks for the
            # check to happen in, would run every block unchecked while
            # reading as if it were not.
            raise ValueError(
                "validate_after_break: true needs breaks: true — the validation runs at the "
                "end of each break between blocks, and with breaks: false there is no break "
                "to run it after. Turn breaks on, or validate_after_break off"
            )
        return self


class AdjustmentConfig(Model):
    """Method of adjustment: where each trial's stimulus starts.

    Every trial gets ``start_parameter`` as a condition parameter, drawn
    uniformly between ``start_min`` and ``start_max``. The task reads it as
    it reads any condition parameter and starts the stimulus there, and it
    is on the trial's row.
    """

    start_parameter: str
    start_min: float
    start_max: float

    @model_validator(mode="after")
    def _valid(self) -> AdjustmentConfig:
        if not self.start_parameter.strip():
            raise ValueError("start_parameter names the condition parameter that holds the start")
        if not self.start_min < self.start_max:
            raise ValueError("start_min must be below start_max")
        return self


class CorrectionConfig(Model):
    """Correction trials: a completed trial that failed is served again,
    straight away, until it is answered correctly or ``max_repeats``
    corrections have been given (``paradigms/correction.py``)."""

    max_repeats: int = 3

    @model_validator(mode="after")
    def _valid(self) -> CorrectionConfig:
        if self.max_repeats < 1:
            raise ValueError("max_repeats must be 1 or more")
        return self


class SchedulerConfig(Model):
    """Which paradigm serves this task's trials. Shown under Session on the
    Run page (``section``)."""

    model_config = ConfigDict(json_schema_extra=section("session"))

    kind: Literal["sequence", "constant", "staircase", "questplus", "adjustment"] = "sequence"
    # sequence / constant / adjustment: how many presentations of each cell.
    n_per_condition: int = 1
    shuffle: bool = True
    # sequence / constant / adjustment: where a trial that did not complete
    # goes back in the queue. "end" is after everything still queued;
    # "random_later" is a random later position, with at least
    # retry_min_distance other trials before it (fewer only when fewer are
    # left).
    retry: RetryPlacement = "end"
    retry_min_distance: int = 2
    # sequence / constant / adjustment: shuffle each repeat of the conditions
    # on its own, so every condition is served once before any comes again.
    balance_over_time: bool = False
    item_keys: str | tuple[str, ...] | None = None
    min_item_distance: int = 0
    # staircase / questplus: serve the task's other condition factors beside
    # the value the method chooses, each combination once per shuffled pass
    # (within each interleaved level). Off, the task's other factors are not
    # in the trial's condition at all.
    balance_other_factors: bool = False
    staircase: StaircaseConfig | None = None
    quest: QuestConfig | None = None
    # adjustment: a random recorded start for each trial. Unset, the start
    # is the task's own.
    adjustment: AdjustmentConfig | None = None
    # Any kind: repeat a missed trial until it is answered correctly. The
    # repeats are extra trials, marked on their rows, that the method does
    # not count. Unset, a missed trial is not repeated.
    correction_trials: CorrectionConfig | None = None
    blocks: BlockConfig | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.min_item_distance == 0:
            data.pop("item_keys", None)
            data.pop("min_item_distance", None)
        return data

    @model_validator(mode="after")
    def _has_its_own_block(self) -> SchedulerConfig:
        if self.kind == "staircase" and self.staircase is None:
            raise ValueError("paradigm kind 'staircase' needs a 'staircase' block")
        if self.kind == "questplus" and self.quest is None:
            raise ValueError("paradigm kind 'questplus' needs a 'quest' block")
        if self.n_per_condition < 1:
            raise ValueError("n_per_condition must be >= 1")
        if self.retry_min_distance < 0:
            raise ValueError("retry_min_distance must be 0 or more")
        if self.min_item_distance < 0:
            raise ValueError("min_item_distance must be 0 or more")
        if (self.item_keys is None) != (self.min_item_distance == 0):
            raise ValueError("item_keys and a positive min_item_distance must be set together")
        if self.item_keys is not None:
            condition_keys(self.item_keys)
            if self.kind not in ("sequence", "constant"):
                raise ValueError("min_item_distance requires kind 'sequence' or 'constant'")
            if self.correction_trials is not None:
                raise ValueError(
                    "min_item_distance is incompatible with correction_trials, "
                    "which repeat immediately"
                )
        adaptive = self.kind in ("staircase", "questplus")
        if adaptive and self.retry != "end":
            raise ValueError(
                f"retry: {self.retry} places a retry in a queue, and kind {self.kind!r} has "
                f"none: it serves the trial again from its own state. Leave retry out"
            )
        if adaptive and self.balance_over_time:
            raise ValueError(
                f"balance_over_time orders a fixed plan, and kind {self.kind!r} has none. "
                f"balance_other_factors is the one for this kind"
            )
        if not adaptive and self.balance_other_factors:
            raise ValueError(
                f"balance_other_factors is for kind 'staircase' or 'questplus'; kind "
                f"{self.kind!r} already serves every condition. balance_over_time is the one "
                f"for this kind"
            )
        if self.adjustment is not None and self.kind != "adjustment":
            raise ValueError(
                f"the adjustment block is for kind 'adjustment', and this is {self.kind!r}"
            )
        return self


# The kinds whose state has to carry across a block boundary. A staircase's
# whole point is that it remembers; a fresh one per block would throw away
# everything the subject just told it.
ADAPTIVE_KINDS = frozenset({"staircase", "questplus"})


def make_scheduler(
    cfg: SchedulerConfig,
    conditions: list[Condition],
    rng: np.random.Generator,
    score: Callable[[TrialResult], bool] | None = None,
    task_name: str | None = None,
) -> TrialSource:
    """Build the scheduler a config names, over the task's conditions.

    ``conditions`` are the task's own cells. The adaptive kinds take their
    varying parameter from their own config block instead, and read the task's
    conditions only for the levels they interleave over — so a task can move
    from constant stimuli to a staircase without rewriting ``conditions()``.

    ``score`` is what the task counts as a success — ``Task.make_source``
    passes ``Task.score_trial`` — and **every** adaptive kind is built with
    it: the up-down staircases (each one, when interleaved) and QUEST+. A
    kind left on ``outcome.success`` would titrate accuracy for a task that
    asked for something else. ``None`` means ``outcome.success``. The
    queue-based kinds never ask whether a trial succeeded, only whether it
    completed, so they take no scorer.

    With a ``blocks`` block, a **queue-based** kind gets one scheduler per
    block. That is not a style choice: sharing one queue across blocks means a
    failed condition re-queues at the end of the *whole remaining* queue and
    comes back in the final block instead of its own — and because the block
    number is part of the condition key, the runner records that retry as
    attempt 1 of a different condition. One queue per block puts the retry
    back where it belongs, which is what "end-of-block recycling" means.
    Each of those blocks ends when its plan is done, so a ``trials_per_block``
    below the plan is refused: it could only abandon planned trials, retries
    first.

    An **adaptive** kind shares one scheduler across every block, because its
    estimate must be continuous. It therefore needs ``trials_per_block`` to
    say where a block ends, and BlockPlan says so if it is missing. The
    blocks must also last as long as the estimator: ``n_blocks x
    trials_per_block`` below its ``n_trials`` is refused, because the last
    block would end the session with the estimate unfinished.

    Either way the ``blocks`` block's ``breaks`` and ``validate_after_break``
    go to the BlockPlan, which leaves the breaks for the session to take and
    says whether each one ends with a validation of the eye tracker.
    """
    try:
        source = _make_planned(cfg, conditions, rng, score, task_name)
    except ValueError as error:
        if not cfg.min_item_distance:
            raise
        raise ConfigError(f"paradigm {cfg.kind}: {error}") from error
    if cfg.correction_trials is None:
        return source
    # Outermost, so a correction trial is counted by nothing underneath:
    # not a block's completed trials, not a plan, not an estimator.
    return CorrectionTrials(source, cfg.correction_trials.max_repeats, score)


def _make_planned(
    cfg: SchedulerConfig,
    conditions: list[Condition],
    rng: np.random.Generator,
    score: Callable[[TrialResult], bool] | None,
    task_name: str | None,
) -> TrialSource:
    """The scheduler without correction trials (``make_scheduler``)."""
    if cfg.blocks is None:
        return _make_inner(cfg, conditions, rng, score, task_name)
    if cfg.kind in ADAPTIVE_KINDS:
        inner = _make_inner(cfg, conditions, rng, score, task_name)
        # After the build, so a bad interleave key is refused by _levels for
        # what it is before its level count is used here.
        _refuse_blocks_shorter_than_the_estimator(cfg, conditions, task_name)
        return BlockPlan(
            inner,
            n_blocks=cfg.blocks.n_blocks,
            trials_per_block=cfg.blocks.trials_per_block,
            rng=rng,
            breaks=cfg.blocks.breaks,
            validate_after_break=cfg.blocks.validate_after_break,
        )
    sources = [
        _make_inner(cfg, conditions, rng, score, task_name) for _ in range(cfg.blocks.n_blocks)
    ]
    # Checked after the sources are built, so a `constant` condition list that
    # is not a full factorial is refused by _grids for what it is, before its
    # cell count is used here as the size of a plan.
    _refuse_a_bound_below_the_plan(cfg, conditions, task_name)
    return BlockPlan(
        sources,
        trials_per_block=cfg.blocks.trials_per_block,
        rng=rng,
        breaks=cfg.blocks.breaks,
        validate_after_break=cfg.blocks.validate_after_break,
    )


def validate_after_break_paths(params: BaseModel) -> list[str]:
    """Where a params model asks for the calibration to be validated after
    every break: the dotted path of each ``BlockConfig`` in it whose
    ``validate_after_break`` is on (``"paradigm.blocks"``), in field order.

    Found by type, at any depth — nested models, lists and dict values — the
    way test mode finds the schedulers it shortens (modes/rehearsal.py),
    because experiments do not agree on the field's name. The session builder
    holds this against the scheduler the task actually built, so a task whose
    own ``make_source`` drops the request is refused instead of running
    breaks that validate nothing (session/builder.py).
    """
    found: list[str] = []

    def walk(value: Any, path: str) -> None:
        # BlockConfig first: it is a BaseModel too, and the one kind whose
        # fields are the answer rather than more places to look.
        if isinstance(value, BlockConfig):
            if value.validate_after_break:
                found.append(path)
        elif isinstance(value, BaseModel):
            for name, item in value:
                walk(item, f"{path}.{name}" if path else name)
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(item, f"{path}.{index}")
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}")

    walk(params, "")
    return found


def _refuse_a_bound_below_the_plan(
    cfg: SchedulerConfig, conditions: list[Condition], task_name: str | None
) -> None:
    """Refuse a queue-based ``trials_per_block`` that is smaller than the plan
    each block is given.

    Every queue-based kind (sequence, constant, adjustment) plans each cell
    ``n_per_condition`` times, and a planned trial leaves its queue only by
    completing — a non-completed one goes back on the end. So a block's
    completed count reaches the plan size exactly when its queue empties,
    and never passes it. A bound at or above the plan therefore ends the
    block only once the plan is done; a bound below it ends the block with
    trials still queued, and that block's scheduler is never asked again.
    Those trials are lost, and the ones at the tail of the queue are the
    retries — so the cells that failed most end the block furthest short,
    and the session can end with the uneven counts ConstantStimuli exists to
    prevent. Refused at build time, before any trial, like every other
    config error.

    A bound above the plan is allowed: it cuts nothing, and test mode lowers
    ``n_per_condition`` without touching block structure, so a bound that
    matched the full plan must still build against the rehearsal's smaller
    one.
    """
    assert cfg.blocks is not None
    bound = cfg.blocks.trials_per_block
    if bound is None:
        return
    # An empty condition list is one nameless cell for sequence and
    # adjustment (constant refuses it in _grids), and constant's cell count
    # is the list's length because _grids has already refused a list that
    # is not the full factorial it would build.
    n_cells = max(len(conditions), 1)
    planned = n_cells * cfg.n_per_condition
    if bound >= planned:
        return
    who = f"task {task_name!r}" if task_name else "this task"
    raise ConfigError(
        f"paradigm blocks.trials_per_block={bound} is smaller than the {planned} trials "
        f"each block of kind {cfg.kind!r} plans for {who} ({n_cells} condition(s) x "
        f"n_per_condition={cfg.n_per_condition}). Every block is given that whole plan, "
        f"so ending it after {bound} completed trials would never serve the other "
        f"{planned - bound} planned trials — retries first, since they re-queue at the "
        f"end — and the conditions can end with uneven counts. Omit trials_per_block "
        f"(a block of this kind ends when its plan is done), or set n_per_condition so "
        f"that one block's plan is the block length you want."
    )


def _refuse_blocks_shorter_than_the_estimator(
    cfg: SchedulerConfig, conditions: list[Condition], task_name: str | None
) -> None:
    """Refuse adaptive blocks that end before the estimator has its trials.

    An adaptive kind shares one estimator across its blocks, and the blocks
    end on completed trials: ``n_blocks x trials_per_block`` in all. The
    estimator stops on its own ``n_trials`` completed trials — per staircase
    when interleaved, per level for QUEST+. If the blocks' total is smaller,
    the last block ends the session with the staircase or QUEST+ unfinished:
    fewer trials than the config asked for, a threshold from a run cut short,
    and nothing in the log to say so. Refused at build time, like every other
    config error.

    A refusal rather than a warning: no design needs a trial count its blocks
    can never reach. A session meant to stop after the blocks' total should
    say so with that ``n_trials``, and the numbers in the config then mean
    what they say. The other direction (blocks longer than the estimator) is
    fine: the estimator finishes, and the blocks after it are empty.

    Not checked: a staircase stopped by ``n_reversals`` alone, whose trial
    count is unknowable in advance, and blocks with no ``trials_per_block``
    (then there is one block, and it ends when the estimator does —
    BlockPlan refuses more than one without a bound).
    """
    assert cfg.blocks is not None
    bound = cfg.blocks.trials_per_block
    if bound is None:
        return
    if cfg.kind == "staircase":
        assert cfg.staircase is not None
        n_trials, interleave_by, what = (
            cfg.staircase.n_trials,
            cfg.staircase.interleave_by,
            "staircase",
        )
    else:
        assert cfg.quest is not None
        n_trials, interleave_by, what = cfg.quest.n_trials, cfg.quest.interleave_by, "QUEST+ level"
    if n_trials is None:
        return
    # _make_inner has already built the estimators from these same levels,
    # so this cannot raise here; it only counts them.
    n_estimators = len(_levels(conditions, interleave_by)) if interleave_by is not None else 1
    needed = n_trials * n_estimators
    total = cfg.blocks.n_blocks * bound
    if total >= needed:
        return
    who = f"task {task_name!r}" if task_name else "this task"
    each = (
        f"n_trials={n_trials} for each of its {n_estimators} interleaved {what}s"
        if n_estimators > 1
        else f"n_trials={n_trials}"
    )
    raise ConfigError(
        f"paradigm blocks give {who} n_blocks={cfg.blocks.n_blocks} x "
        f"trials_per_block={bound} = {total} completed trials, but its {cfg.kind!r} "
        f"paradigm needs {needed} to finish ({each}). The blocks share one estimator and "
        f"end the session after {total}, so it would stop {needed - total} trials short "
        f"with the estimate unfinished. Raise n_blocks or trials_per_block so the blocks "
        f"cover {needed} completed trials, or lower n_trials to what the blocks hold."
    )


def _make_inner(
    cfg: SchedulerConfig,
    conditions: list[Condition],
    rng: np.random.Generator,
    score: Callable[[TrialResult], bool] | None,
    task_name: str | None = None,
) -> TrialSource:
    queue: dict[str, Any] = {
        "retry": cfg.retry,
        "retry_min_distance": cfg.retry_min_distance,
        "balanced": cfg.balance_over_time,
    }
    if cfg.min_item_distance:
        queue.update(item_keys=cfg.item_keys, min_item_distance=cfg.min_item_distance)
    if cfg.kind == "sequence":
        return SimpleSequence(
            conditions or [Condition({})],
            n_repeats=cfg.n_per_condition,
            rng=rng,
            shuffle=cfg.shuffle,
            **queue,
        )
    if cfg.kind == "constant":
        return ConstantStimuli(
            _grids(conditions, task_name),
            n_per_condition=cfg.n_per_condition,
            rng=rng,
            shuffle=cfg.shuffle,
            **queue,
        )
    if cfg.kind == "adjustment":
        start = cfg.adjustment
        try:
            return AdjustmentTrials(
                cfg.n_per_condition,
                conditions=conditions or None,
                rng=rng,
                shuffle=cfg.shuffle,
                start_parameter=start.start_parameter if start is not None else None,
                start_range=(start.start_min, start.start_max) if start is not None else None,
                **queue,
            )
        except ValueError as error:
            raise ConfigError(f"paradigm adjustment: {error}") from error
    if cfg.kind == "staircase":
        assert cfg.staircase is not None
        adaptive = _make_staircase(cfg.staircase, conditions, rng, score)
        return _with_other_factors(
            cfg, adaptive, conditions, rng, cfg.staircase.parameter, cfg.staircase.interleave_by
        )
    assert cfg.quest is not None
    return _with_other_factors(
        cfg,
        _make_quest(cfg.quest, conditions, rng, score),
        conditions,
        rng,
        cfg.quest.parameter,
        cfg.quest.interleave_by,
    )


def _with_other_factors(
    cfg: SchedulerConfig,
    adaptive: TrialSource,
    conditions: list[Condition],
    rng: np.random.Generator,
    parameter: str,
    interleave_by: str | None,
) -> TrialSource:
    """``adaptive`` with the task's other factors served beside its values
    (``balance_other_factors``), or as it is when that is off or the task
    declares no other factor."""
    if not cfg.balance_other_factors:
        return adaptive
    taken = {parameter, interleave_by}

    def others(group: list[Condition]) -> list[dict[str, Any]]:
        cells: list[dict[str, Any]] = []
        for condition in group:
            cell = {k: v for k, v in condition.params.items() if k not in taken}
            if cell and cell not in cells:
                cells.append(cell)
        return cells

    if interleave_by is None:
        cells = others(conditions)
        return BalancedFactors(adaptive, cells, rng) if cells else adaptive
    by_level: dict[Any, list[dict[str, Any]]] = {}
    for level in _levels(conditions, interleave_by):
        group = [c for c in conditions if c.params[interleave_by] == level]
        by_level[level] = others(group)
    if not any(by_level.values()):
        return adaptive
    empty = sorted(str(level) for level, cells in by_level.items() if not cells)
    if empty:
        raise ConfigError(
            f"balance_other_factors: the conditions with {interleave_by} = {empty} declare no "
            f"other factor, and those of the other levels do. Declare the factors for every "
            f"level"
        )
    return BalancedFactors(adaptive, rng=rng, by=interleave_by, cells_by_level=by_level)


def _make_quest(
    quest: QuestConfig,
    conditions: list[Condition],
    rng: np.random.Generator,
    score: Callable[[TrialResult], bool] | None,
) -> TrialSource:
    return QuestPlus(
        parameter=quest.parameter,
        intensities=quest.intensities,
        thresholds=quest.thresholds,
        slopes=quest.slopes,
        lower_asymptotes=quest.lower_asymptotes,
        lapse_rates=quest.lapse_rates,
        n_trials=quest.n_trials,
        scale=quest.scale,
        interleave_by=quest.interleave_by,
        interleave_levels=_levels(conditions, quest.interleave_by),
        score=score,
        n_alternatives=quest.n_alternatives,
        rng=rng,
        interleave_order=quest.interleave_order,
    )


def _make_staircase(
    cfg: StaircaseConfig,
    conditions: list[Condition],
    rng: np.random.Generator,
    score: Callable[[TrialResult], bool] | None,
) -> TrialSource:
    def build(fixed: dict[str, Any], start: float = cfg.start) -> UpDownStaircase:
        # Every staircase, interleaved or not, gets the task's scorer: one
        # left on outcome.success would titrate accuracy for a task that
        # asked for something else, and nothing would say so.
        return UpDownStaircase(
            parameter=cfg.parameter,
            start=start,
            step=cfg.step,
            step_up=cfg.step_up,
            step_down=cfg.step_down,
            discard_reversals=cfg.discard_reversals,
            n_up=cfg.n_up,
            n_down=cfg.n_down,
            n_reversals=cfg.n_reversals,
            n_trials=cfg.n_trials,
            min_value=cfg.min_value,
            max_value=cfg.max_value,
            fixed=fixed,
            score=score,
        )

    if cfg.interleave_by is None:
        return build({})
    levels = _levels(conditions, cfg.interleave_by)
    starts = cfg.starts or {}
    unknown = sorted(set(starts) - {str(level) for level in levels})
    if unknown:
        raise ConfigError(
            f"staircase starts names {unknown}, which are not levels of "
            f"{cfg.interleave_by!r} ({sorted(str(level) for level in levels)})"
        )
    return InterleavedStaircases(
        {
            str(level): build({cfg.interleave_by: level}, starts.get(str(level), cfg.start))
            for level in levels
        },
        rng=rng,
    )


def _grids(conditions: list[Condition], task_name: str | None = None) -> dict[str, list[Any]]:
    """Recover the condition grids from the task's condition list.

    ConstantStimuli takes grids so it can build the factorial itself; a task
    declares cells. Values keep first-seen order within a key and are
    de-duplicated, so the reconstructed grid is the one the task meant.

    A list that is not a full factorial cannot be recovered this way, and the
    round trip *invents* the missing combinations: two specific pairings
    become a 2x2 grid, half of which the experiment never asked to run. That
    is refused here rather than quietly scheduled — a session collecting
    conditions nobody chose is worse than one that would not start.
    """
    if not conditions:
        raise ConfigError("paradigm kind 'constant' needs the task to declare conditions")
    grids: dict[str, list[Any]] = {}
    for condition in conditions:
        for key, value in condition.params.items():
            values = grids.setdefault(key, [])
            if value not in values:
                values.append(value)

    expanded = math.prod(len(values) for values in grids.values())
    if expanded != len(conditions):
        who = f"task {task_name!r}" if task_name else "this task"
        raise ConfigError(
            f"paradigm kind 'constant' builds the factorial of the condition grids, but "
            f"{who} declares {len(conditions)} conditions whose grids expand to {expanded}. "
            f"Its conditions are not a full factorial, so scheduling them this way would "
            f"add {expanded - len(conditions)} cells the experiment never asked for. Use "
            f"kind 'sequence' to serve the declared list as written, or declare the full "
            f"grid."
        )
    return grids


def _levels(conditions: list[Condition], key: str | None) -> list[Any]:
    if key is None:
        return []
    levels: list[Any] = []
    for condition in conditions:
        if key not in condition.params:
            raise ConfigError(
                f"paradigm interleaves by {key!r}, which this task's conditions do not "
                f"declare (they have {sorted(condition.params)})"
            )
        value = condition.params[key]
        if value not in levels:
            levels.append(value)
    if not levels:
        raise ConfigError(
            f"paradigm interleaves by {key!r}, but this task declares no conditions to "
            f"take its levels from"
        )
    return levels
