"""The paradigm scheduler contract.

A paradigm decides which condition to present next and when the session is
done. The one rule every scheduler must honor: a *non-completed* trial
(fixation break, no response, pause, abort — anything whose Outcome has
``completed=False``) did not produce its measurement, so its condition must
be re-served, never dropped and never scored. Skipping this rule is how a
scheduler silently under-samples its conditions and biases an adaptive fit.

`SimpleSequence` below is the honest minimum that enforces the rule; the
rest of the library (constant stimuli, staircases, QUEST+, adjustment)
sits beside it in this package.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from typing import Any, Literal, Protocol

import numpy as np

from alhazen.core.engine import TrialResult
from alhazen.paradigms.item_order import ItemKeys, Items, item_reader, retry_position, spaced_order


class Condition:
    """One fully-specified trial condition: the exact parameter values it is
    drawn with. ``params`` must be treated as read-only after construction —
    ``key()`` is the hashable identity schedulers count and re-queue by."""

    def __init__(self, params: dict[str, Any]) -> None:
        self.params = dict(params)

    def key(self) -> tuple:
        return tuple(sorted(self.params.items()))

    def __repr__(self) -> str:
        return f"Condition({self.params!r})"


class TrialSource(Protocol):
    """What the session runner needs from any paradigm."""

    def next(self) -> Condition | None:
        """The next condition to present; None exactly when the session is
        done (the runner's loop is simply "while next() is not None")."""
        ...

    def record(self, condition: Condition, result: TrialResult) -> None:
        """How the served condition's trial actually went. Called for every
        outcome, including PAUSED/ABORTED — deciding whether the condition
        goes back in the queue is the scheduler's job alone."""
        ...

    def summary(self) -> Any | None:
        """Optional end-of-session state (adaptive fits, counts) for the
        recorder; None when there is nothing to summarize."""
        ...

    # A source may also define ``row_state() -> dict``: columns for the row
    # of the trial it last served (which attempt at a planned trial this is,
    # an adaptive estimate before the trial). Optional, like ``remaining``:
    # the runner looks it up with getattr.
    # A source with item spacing also exposes min_item_distance; the
    # runner writes this planned minimum in session.json when it is positive.
    #
    # A source may also define ``plan_key()``: a hashable identity of the
    # PLANNED trial it last served, the same for every attempt at it and
    # different for every other planned trial of the session (another
    # repeat of the same condition included). RewardPolicy.pay_recycled_once
    # pays a planned trial once by it, and is refused on a session whose
    # source has none.
    #
    # A queue-based source may also define ``remaining() -> int``: how many
    # planned trials it still has to serve, counting any re-queued retry.
    # It is optional, so not declared here (a Protocol member would make
    # every existing source fail the structural check): BlockPlan looks it
    # up with getattr and, when it is there, refuses a ``trials_per_block``
    # that would end a block before the plan is done. An adaptive source has
    # no fixed plan and simply does not define it.


RetryPlacement = Literal["end", "random_later"]


class SimpleSequence:
    """Serve a fixed list of conditions, ``n_repeats`` times each, in
    rng-shuffled order, re-queueing any non-completed attempt.

    This is the one queue every queue-based scheduler uses: AdjustmentTrials
    is a SimpleSequence with its own defaults, and ConstantStimuli builds its
    factorial plan and hands it to one. So the re-serve rule (CONTRIBUTING
    #5) is enforced here, in one place, for all three.

    ``retry`` says where a non-completed attempt goes back. ``"end"`` (the
    default) puts it after everything still queued, so the retries of a
    session gather at its end. ``"random_later"`` puts it at a position drawn
    from the injected rng, with at least ``retry_min_distance`` other trials
    before it (fewer only when fewer are left), so a retry cannot be told
    from a first presentation by where it falls.

    ``balanced`` shuffles each repeat on its own: every condition is served
    once before any is served a second time, so the conditions stay balanced
    over the session's time. Without it the whole plan is shuffled as one
    list, and a condition's repeats can bunch early or late.

    With ``min_item_distance > 0``, ``item_keys`` names condition keys
    containing item IDs or is a callable returning the items in a condition.
    Adjacent served trials are distance 1. A valid ordinary shuffle is kept.
    Otherwise randomized greedy restarts and backtracking sample legal
    choices weighted by their multiplicity and remaining item slack, under
    a shared work budget. A round-based fallback for equal-count singleton
    plans near the bound is reported by ``item_order_fallback``.
    This is not a uniform sampler over all valid plans.
    With ``shuffle=False`` the supplied order is checked as-is.
    Retries move no earlier than their usual insertion point. If no allowed
    slot remains, they maximize the gap to the closest overlapping trial.

    ``row_state()`` is the scheduler's columns for the trial last served:
    ``plan_trial``, the planned trial's number (its place in the plan as
    first ordered, from 1; a retry keeps it wherever it is served), and
    ``plan_attempt``, 1 for that planned trial's first presentation and one
    more for each retry of it. ``plan_key()`` is the same identity for the
    session (``TrialSource``).
    """

    def __init__(
        self,
        conditions: list[Condition],
        n_repeats: int = 1,
        rng: np.random.Generator | None = None,
        shuffle: bool = True,
        *,
        retry: RetryPlacement = "end",
        retry_min_distance: int = 2,
        balanced: bool = False,
        item_keys: ItemKeys | None = None,
        min_item_distance: int = 0,
    ) -> None:
        if n_repeats < 1:
            raise ValueError("n_repeats must be >= 1")
        if retry not in ("end", "random_later"):
            raise ValueError(f"retry must be 'end' or 'random_later', got {retry!r}")
        if retry_min_distance < 0:
            raise ValueError(f"retry_min_distance must be 0 or more, got {retry_min_distance}")
        if retry == "random_later" and rng is None:
            raise ValueError("retry='random_later' requires the injected scheduler rng")
        if shuffle and rng is None:
            raise ValueError("shuffle=True requires the injected scheduler rng")
        if min_item_distance < 0:
            raise ValueError("min_item_distance must be 0 or more")
        if (item_keys is None) != (min_item_distance == 0):
            raise ValueError("item_keys and a positive min_item_distance must be set together")
        self._min_item_distance = min_item_distance
        self._item_order_fallback = False
        self._read_items = None if item_keys is None else item_reader(item_keys)
        self._item_sets: dict[Condition, Items] = {}
        self._item_segments: list[tuple[list[Condition], np.random.Generator | None]] = []
        self._item_clock = _ItemClock()
        self._distance: int | None = None
        self._best_effort_retries: set[int] = set()
        self._served_best_effort = False
        self._future: Callable[[], Iterable[Items]] = tuple
        if self._read_items is not None:
            self._item_sets = {condition: self._read_items(condition) for condition in conditions}
            groups = (
                [list(conditions) for _ in range(n_repeats)]
                if balanced
                else [[c for c in conditions for _ in range(n_repeats)]]
            )
            self._item_segments = [(group, rng if shuffle else None) for group in groups]
            planned, self._item_order_fallback = spaced_order(
                self._item_segments, self._items, min_item_distance
            )
        elif balanced:
            # One repeat after another, each in its own order.
            planned = []
            for _ in range(n_repeats):
                if shuffle:
                    assert rng is not None
                    planned += [conditions[i] for i in rng.permutation(len(conditions))]
                else:
                    planned += list(conditions)
        else:
            # Each condition's repeats sit together before the shuffle; the
            # order of this list is part of what a seed reproduces, so it must
            # not change (tests pin the seeded orders).
            planned = [c for c in conditions for _ in range(n_repeats)]
            if shuffle:
                assert rng is not None
                # Permute indices rather than the list of Conditions in place:
                # identical draws from the same seed (same Fisher-Yates, same
                # stream), but typed for a list of objects rather than for the
                # numeric arrays Generator.shuffle is declared over.
                order = rng.permutation(len(planned))
                planned = [planned[i] for i in order]
        self._rng = rng
        self._retry = retry
        self._retry_min_distance = retry_min_distance
        # Each entry is a planned trial, which attempt at it comes next, and
        # its number in the plan.
        self._queue: deque[tuple[Condition, int, int]] = deque(
            (c, 1, number) for number, c in enumerate(planned, start=1)
        )
        self._served: tuple[Condition, int, int] | None = None
        self._n_planned = len(planned)

    @property
    def min_item_distance(self) -> int:
        return self._min_item_distance

    @property
    def item_order_fallback(self) -> bool:
        return self._item_order_fallback

    def _items(self, condition: Condition) -> Items:
        used = self._item_sets.get(condition)
        if used is None:
            assert self._read_items is not None
            return self._read_items(condition)
        return used

    def _queued_items(self) -> Iterable[Items]:
        return (self._items(c) for c, _, _ in self._queue)

    def _set_order(self, planned: list[Condition]) -> None:
        self._queue = deque((c, 1, n) for n, c in enumerate(planned, start=1))

    def next(self) -> Condition | None:
        # Empty means every planned trial has COMPLETED, not merely been
        # attempted: a non-completed one went back on the queue in record().
        if not self._queue:
            return None
        self._served = self._queue.popleft()
        if self.min_item_distance:
            self._distance = self._item_clock.serve(self._items(self._served[0]))
            number = self._served[2]
            self._served_best_effort = number in self._best_effort_retries
            self._best_effort_retries.discard(number)
        return self._served[0]

    def record(self, condition: Condition, result: TrialResult) -> None:
        if result.outcome.completed:
            return
        if self._served is not None and self._served[0] is condition:
            entry = (condition, self._served[1] + 1, self._served[2])
        else:
            # Not the object next() last handed out (a caller that rebuilt
            # the condition): re-queued as before, as a planned trial of its
            # own, since which one it was cannot be told.
            self._n_planned += 1
            entry = (condition, 2, self._n_planned)
        end = len(self._queue)
        if self._retry == "end" and not self.min_item_distance:
            # Never retried immediately: an immediate retry shows the
            # identical condition twice in a row, which a subject can learn
            # to exploit ("fail this one and it comes straight back").
            self._queue.append(entry)
            return
        # A position among what is left, at least retry_min_distance trials
        # away when that many are left.
        position = end
        if self._retry == "random_later":
            assert self._rng is not None
            position = int(self._rng.integers(min(self._retry_min_distance, end), end + 1))
        if self.min_item_distance:
            used = self._items(condition)
            position, best_effort = retry_position(
                used,
                self._item_clock.distance(used) or end + self.min_item_distance,
                self._queued_items(),
                self._future(),
                position,
                end,
                self.min_item_distance,
            )
            if best_effort:
                self._best_effort_retries.add(entry[2])
        self._queue.insert(position, entry)

    def row_state(self) -> dict[str, Any]:
        """The scheduler's columns for the trial last served."""
        if self._served is None:
            return {}
        row: dict[str, Any] = {"plan_trial": self._served[2], "plan_attempt": self._served[1]}
        if self.min_item_distance:
            row.update(
                item_distance=self._distance,
                item_distance_shortfall=(
                    self._distance is not None and self._distance < self.min_item_distance
                ),
                item_retry_best_effort=self._served_best_effort,
            )
        return row

    def plan_key(self) -> Any:
        """The planned trial last served (``TrialSource``)."""
        return None if self._served is None else self._served[2]

    def remaining(self) -> int:
        """Planned trials still to serve, re-queued retries included — the
        optional plan size BlockPlan checks ``trials_per_block`` against."""
        return len(self._queue)

    def summary(self) -> None:
        return None


class _ItemClock:
    def __init__(self) -> None:
        self.index = 1
        self._last: dict[str, int] = {}

    def distance(self, used: Items) -> int | None:
        latest = max((self._last.get(item, 0) for item in used), default=0)
        return self.index - latest if latest else None

    def serve(self, used: Items) -> int | None:
        distance = self.distance(used)
        self._last.update(dict.fromkeys(used, self.index))
        self.index += 1
        return distance


def _success_from_outcome(result: TrialResult) -> bool:
    # The default scorer of both adaptive schedulers (UpDownStaircase and
    # QuestPlus), and the same rule Task.score_trial defaults to: a scheduler
    # built without a scorer titrates the outcome's own success, exactly as
    # it did before scorers existed.
    return bool(result.outcome.success)


def _verdict(score: Callable[[TrialResult], bool], result: TrialResult) -> bool:
    """Ask ``score`` about a completed trial, and insist on a real boolean.

    An adaptive scheduler steps on this answer, so a scorer that answers
    anything else must stop the session rather than be read as truthy. The
    case that matters: a ``score_trial`` that works out its verdict and
    forgets to ``return`` it hands back None, which ``bool()`` reads as a
    failure on every trial — the staircase walks to its easiest level, QUEST+
    fits an observer who never succeeds, and nothing says so.

    ``bool`` and numpy's bool are accepted (a comparison on a numpy value
    returns the latter). Ints are refused, 0 and 1 included: an int from a
    scorer is most likely a count or a magnitude (correct responses, an
    error in pixels), and ``bool()`` of that is True for every non-zero
    value — the same silent misreading the other way round. ``bool(...)``
    around the comparison the task means is a one-word fix.
    """
    verdict = score(result)
    if isinstance(verdict, bool | np.bool_):
        # bool() so what the scheduler keeps (a staircase's history, say) is
        # a Python bool whichever of the two it was.
        return bool(verdict)
    name = getattr(score, "__qualname__", None) or repr(score)
    raise TypeError(
        f"the scorer {name} returned {verdict!r} ({type(verdict).__name__}) for a completed "
        f"trial; an adaptive scheduler needs True or False to step on. A score_trial that "
        f"returns None has usually lost its `return`. One that returns a number should "
        f"return bool(...) of the comparison it means: a number is refused rather than read "
        f"as truthy, because a count or a magnitude would count as a success whenever it is "
        f"not zero."
    )
