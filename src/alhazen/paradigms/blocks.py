"""BlockPlan: runs and blocks on top of any scheduler.

A block is a stretch of trials the subject experiences as one push — the unit
breaks are given between, and the unit analysis groups by. This wraps any
other scheduler, counts *completed* trials to find the boundaries, and stamps
each trial's block number into the record.

Recycling stays where the invariant puts it: with the inner scheduler, which
appends a non-completed condition to the end of its own queue. Because a block
ends on a completed-trial count rather than on a served-trial count, that
append lands the retry back inside the same block — end-of-block recycling
falls out of the composition instead of being a second, competing queue that
could double-serve the same condition.

Blocks are record-only. There is deliberately no BLOCK_START event: a block
boundary is analysis structure, not a physical instant anything needs to be
aligned to, and inventing an event for it would put a pulse on a sync line
that marks nothing that happened on screen. The boundary does go in the
session log, though — one line when a block starts and one when it ends —
because a log with no block structure cannot say where a between-block
validation fell.

The break between blocks is the session's job, not the experimenter's
memory. A finished block leaves a pending break here (``take_block_break``),
and the runner takes it before the next block's first trial: the pause
screen comes up with the block count as its heading — a rest, in its own
colour, not the screen that appears when a calibration dies — and stays up
until SPACE. ``breaks=False`` turns that off for a design whose blocks are
analysis structure only.

``validate_after_break=True`` makes every break end with a validation of the
eye tracker's calibration, before the next block's first trial. The plan only
carries the flag: the runner reads it (``SessionRunner._block_break``) and the
pause runs the validation (``session/pause_control.py``), because a scheduler
knows where blocks end and nothing about eye trackers.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from functools import partial
from itertools import chain, islice
from typing import TYPE_CHECKING, Any

import numpy as np

from alhazen._lazy import lazy_module
from alhazen.core.engine import TrialResult
from alhazen.paradigms.base import Condition, SimpleSequence, TrialSource, _ItemClock
from alhazen.paradigms.constant import ConstantStimuli
from alhazen.paradigms.item_order import Items, spaced_order

if TYPE_CHECKING:
    import pandas as pd
else:
    pd = lazy_module("pandas")

log = logging.getLogger(__name__)


class BlockPlan:
    """``n_blocks`` blocks over one inner scheduler, or one per block.

    Passing a list of sources runs a different scheduler per block (a
    practice block, then the real thing); passing one source runs it across
    every block. ``trials_per_block`` bounds a block by completed trials;
    without it, a block ends when its source is exhausted.

    Constrained queues must all have the same item minimum. Their orders
    are planned together and they share a history of served attempts, so a
    block boundary (including a rest) does not reset item spacing.

    When a block's source is queue-based (a fixed plan, re-queueing what did
    not complete), the bound must not be smaller than that source's plan.
    The completed count reaches the plan exactly when the queue empties, so a
    bound at or above it ends the block only once the plan is done, and one
    below it ends the block with planned trials — the retries first — still
    queued in a source nothing asks again. A source that reports its plan
    (``remaining()``, as SimpleSequence, ConstantStimuli and AdjustmentTrials
    do) is checked here at construction, and a bound below it is refused; a
    source shared by several blocks is checked against all of their bounds
    together. A source that does not report one (an adaptive scheduler, a
    source written before the hook) is not checked. ``make_scheduler``
    refuses the same config first, with the config's own numbers.

    ``breaks`` and ``validate_after_break`` are ``BlockConfig``'s. A task
    that builds its own BlockPlan passes both on from its params; the session
    refuses one whose params ask for the validation and whose plan does not
    carry it (``session/builder.py``).
    """

    def __init__(
        self,
        inner: TrialSource | list[TrialSource],
        n_blocks: int | None = None,
        trials_per_block: int | None = None,
        rng: np.random.Generator | None = None,
        shuffle_blocks: bool = False,
        block_key: str = "block",
        breaks: bool = True,
        validate_after_break: bool = False,
    ) -> None:
        if validate_after_break and not breaks:
            # The same refusal as BlockConfig's, for a plan built in code: a
            # validation that runs at the end of each break has nothing to
            # run after when there are none, and ignoring the flag would run
            # every block unchecked while the code says otherwise.
            raise ValueError(
                "BlockPlan validate_after_break=True needs breaks=True: the validation runs at "
                "the end of each break between blocks, and with breaks=False there is none"
            )
        sources = list(inner) if isinstance(inner, list) else None
        if sources is not None:
            if not sources:
                raise ValueError("BlockPlan needs at least one inner scheduler")
            if n_blocks is not None and n_blocks != len(sources):
                raise ValueError(
                    f"n_blocks={n_blocks} contradicts the {len(sources)} sources given; "
                    f"omit n_blocks when you pass one source per block"
                )
            if shuffle_blocks:
                if rng is None:
                    raise ValueError("shuffle_blocks=True requires the injected scheduler rng")
                sources = [sources[i] for i in rng.permutation(len(sources))]
            self._sources = sources
        else:
            if n_blocks is None or n_blocks < 1:
                raise ValueError("a single inner scheduler needs n_blocks >= 1")
            if n_blocks > 1 and trials_per_block is None:
                # One queue shared across blocks, with nothing to say where a
                # block ends, means the first block drains it and every later
                # block is empty — a session that silently collects a
                # fraction of what was planned. Either bound the blocks by a
                # completed-trial count, or give each block its own source.
                raise ValueError(
                    f"BlockPlan over one scheduler with n_blocks={n_blocks} needs "
                    f"trials_per_block: without it the first block serves everything the "
                    f"scheduler has and the rest are empty. Pass trials_per_block, or pass "
                    f"one scheduler per block."
                )
            # The same object across every block: an adaptive scheduler must
            # keep its state, and a queue-based one must keep its queue.
            self._sources = [inner] * n_blocks  # type: ignore[list-item]

        if trials_per_block is not None and trials_per_block < 1:
            raise ValueError(f"trials_per_block must be >= 1, got {trials_per_block}")
        if trials_per_block is not None:
            _refuse_a_bound_below_a_plan(self._sources, trials_per_block)
        self._trials_per_block = trials_per_block
        self._block_key = block_key
        self._block = 0
        self._completed_in_block = 0
        self._completed_per_block: list[int] = []
        # The last block whose start went into the log; -1 before the first.
        self._announced_block = -1
        # Whether a finished block leaves a break for the session to take
        # (take_block_break), and the one waiting to be taken: (blocks done,
        # blocks in all). Set when a block that served something ends and
        # another is about to start, cleared when the runner takes it.
        self._breaks = breaks
        self._pending_break: tuple[int, int] | None = None
        # Whether each of those breaks ends with a validation of the eye
        # tracker's calibration (see the ``validate_after_break`` property).
        self._validate_after_break = validate_after_break
        # The condition this wrapper handed out, and the inner one it wraps,
        # so record() can give the inner scheduler back its own object. The
        # runner serves strictly one trial at a time, so one pair is enough.
        self._served: tuple[Condition, Condition] | None = None
        distances = {getattr(source, "min_item_distance", 0) for source in self._sources}
        self._min_item_distance = max(distances)
        self._item_order_fallback = False
        if self._min_item_distance:
            if len(distances) != 1:
                raise ValueError("BlockPlan sources must agree on min_item_distance")
            queues: list[SimpleSequence] = []
            for source in self._sources:
                queue = source._queue if isinstance(source, ConstantStimuli) else source
                if not isinstance(queue, SimpleSequence) or queue._served is not None:
                    raise ValueError(
                        "item spacing needs unserved sequence or constant block sources"
                    )
                if queues and queue is queues[-1]:
                    continue
                if queue in queues:
                    raise ValueError("an item-spaced queue cannot serve nonconsecutive blocks")
                queues.append(queue)
            if len(queues) > 1:
                self._item_order_fallback = _join_item_queues(queues, self._min_item_distance)
            elif queues:
                self._item_order_fallback = queues[0].item_order_fallback

    @property
    def min_item_distance(self) -> int:
        return self._min_item_distance

    @property
    def item_order_fallback(self) -> bool:
        return self._item_order_fallback

    def next(self) -> Condition | None:
        while self._block < len(self._sources):
            if (
                self._trials_per_block is not None
                and self._completed_in_block >= self._trials_per_block
            ):
                self._end_block()
                continue
            inner_condition = self._sources[self._block].next()
            if inner_condition is None:
                # The source ran dry before the block's quota (or has no
                # quota): that is the end of this block, not of the session.
                self._end_block()
                continue
            if self._block != self._announced_block:
                # The block boundary goes in the session log (not the event
                # stream — see the module docstring), once, when the block's
                # first condition is served.
                log.info("block %d of %d starts", self._block + 1, len(self._sources))
                self._announced_block = self._block
            wrapped = Condition({**inner_condition.params, self._block_key: self._block + 1})
            self._served = (wrapped, inner_condition)
            return wrapped
        return None

    def _end_block(self) -> None:
        if self._block == self._announced_block:
            # Only a block that served something is announced as ending; a
            # source that was empty from the start never started a block.
            log.info(
                "block %d of %d ends: %d completed trials",
                self._block + 1,
                len(self._sources),
                self._completed_in_block,
            )
            # ...and only such a block earns a break, and only if another
            # block follows: a break after the last block is the end of the
            # session, which is not a rest.
            if self._breaks and self._block + 1 < len(self._sources):
                self._pending_break = (self._block + 1, len(self._sources))
        self._completed_per_block.append(self._completed_in_block)
        self._completed_in_block = 0
        self._block += 1

    def take_block_break(self) -> tuple[int, int] | None:
        """The break waiting between blocks, as (blocks done, blocks in all),
        or None. Taking it clears it.

        The runner asks after every ``next()``: the break is pending from the
        moment a block ends until the next block's first condition has been
        served, which is exactly the gap between trials the pause belongs in.
        The scheduler knows where the boundaries are; the session knows how to
        stop. Neither has to know the other's business.
        """
        pending, self._pending_break = self._pending_break, None
        return pending

    @property
    def validate_after_break(self) -> bool:
        """Whether the session validates the eye tracker's calibration at the
        end of every break this plan leaves, before the next block's first
        trial (``BlockConfig.validate_after_break``).

        Read-only, and read by the runner once, when it is built: it refuses a
        session with no eye tracker to validate, and hands the flag to every
        break it takes. Any scheduler may carry it; one without the attribute
        validates nothing.
        """
        return self._validate_after_break

    def record(self, condition: Condition, result: TrialResult) -> None:
        inner_condition = condition
        if self._served is not None and self._served[0] is condition:
            inner_condition = self._served[1]
        # Every outcome reaches the inner scheduler — it alone decides
        # re-queueing, and an adaptive one needs to hear about the trials it
        # cannot score just as much as the ones it can.
        block = min(self._block, len(self._sources) - 1)
        self._sources[block].record(inner_condition, result)
        if result.outcome.completed:
            self._completed_in_block += 1

    def row_state(self) -> dict[str, Any]:
        """The current block's scheduler's columns for the trial last served
        (``TrialSource``), or none when it has no such columns."""
        block = min(self._block, len(self._sources) - 1)
        state = getattr(self._sources[block], "row_state", None)
        return dict(state()) if callable(state) else {}

    def plan_key(self) -> Any:
        """The planned trial last served, with its block: each block's
        scheduler numbers its own plan, and an adaptive one shared by the
        blocks is the same object under every block number."""
        block = min(self._block, len(self._sources) - 1)
        source = self._sources[block]
        key = getattr(source, "plan_key", None)
        if not callable(key):
            return None
        return (self._sources.index(source), key())

    def has_plan_key(self) -> bool:
        return all(callable(getattr(source, "plan_key", None)) for source in self._sources)

    def summary(self) -> pd.DataFrame:
        completed = [*self._completed_per_block, self._completed_in_block]
        rows: list[dict[str, Any]] = [
            {"block": index + 1, "n_completed": count}
            for index, count in enumerate(completed[: len(self._sources)])
        ]
        return pd.DataFrame(rows)


def _join_item_queues(queues: list[SimpleSequence], distance: int) -> bool:
    segments = [
        ([(queue, c) for c in group], rng)
        for queue in queues
        for group, rng in queue._item_segments
    ]
    plan, fallback = spaced_order(segments, lambda entry: entry[0]._items(entry[1]), distance)
    ordered = iter(plan)
    clock = _ItemClock()

    def view_from(index: int) -> Iterable[Items]:
        return chain.from_iterable(queue._queued_items() for queue in islice(queues, index, None))

    for i, queue in enumerate(queues):
        queue._set_order([next(ordered)[1] for _ in range(queue.remaining())])
        queue._item_order_fallback = fallback
        queue._item_clock = clock
        queue._future = partial(view_from, i + 1)
    return fallback


def _refuse_a_bound_below_a_plan(sources: list[TrialSource], bound: int) -> None:
    """Refuse a ``trials_per_block`` that would end a block while its source
    still has planned trials queued.

    Only a source that reports its plan (an optional ``remaining()``, see
    TrialSource) can be checked; the rest pass unchecked, as before. The
    same source object may serve several blocks (one scheduler shared by all
    of them, or listed more than once), and then it has all of those blocks
    to finish its plan in, so the check is per source object: its planned
    trials against ``bound`` times the number of blocks it serves.
    """
    # Block numbers (1-based, after any shuffle_blocks) per source object.
    # Keyed by id() because a source need not be hashable, and it is object
    # identity that says two blocks share one queue.
    blocks_of: dict[int, list[int]] = {}
    source_of: dict[int, TrialSource] = {}
    for index, source in enumerate(sources):
        blocks_of.setdefault(id(source), []).append(index + 1)
        source_of[id(source)] = source
    for key, blocks in blocks_of.items():
        remaining = getattr(source_of[key], "remaining", None)
        if not callable(remaining):
            continue
        planned = int(remaining())
        capacity = bound * len(blocks)
        if planned <= capacity:
            continue
        if len(blocks) == 1:
            where = f"block {blocks[0]}'s source"
            ends = f"ending the block after {bound} completed trials"
        else:
            where = f"the one source shared by blocks {', '.join(map(str, blocks))}"
            ends = (
                f"ending those {len(blocks)} blocks after {capacity} completed trials in all "
                f"({len(blocks)} x {bound})"
            )
        raise ValueError(
            f"BlockPlan trials_per_block={bound} is too small for the {planned} planned trials "
            f"{where} has queued. A block ends on its completed-trial count and its source is "
            f"not asked again, so {ends} would never serve the other {planned - capacity} "
            f"planned trials — retries first, since they re-queue at the end — and the "
            f"conditions can end with uneven counts. Omit trials_per_block (a block of a "
            f"queue-based source ends when its plan is done), raise it, or give the source a "
            f"plan that fits."
        )
