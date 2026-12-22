"""Transformed up-down staircases, run singly or interleaved.

A staircase moves the stimulus toward the subject's threshold rather than
sampling a fixed grid: ``n_down`` consecutive successes make the task harder,
``n_up`` consecutive failures make it easier. The ratio sets which point of
the psychometric function the staircase converges on (2-down-1-up converges
on 70.7% correct, ``convergence_point``), and the *reversals* — the trials
where direction changes — are what an analysis averages to estimate the
threshold.

The step up and the step down may differ (``step_up``, ``step_down``: the
weighted up-down method). The staircase settles where the expected move is
zero, so unequal steps move the convergence point: 1-down-1-up with a step up
three times the step down converges on 75% correct.

The threshold estimate (``threshold`` in the summary) is the mean of the
reversals that are left after three rules, and the summary says how many
that was (``n_reversals_used``):

- the first ``discard_reversals`` (4 by default) are left out: they belong to
  the approach from the start value, not to the oscillation around the
  threshold;
- a reversal at ``min_value`` or ``max_value`` is left out: the staircase
  turned there because it could go no further, not because the subject's
  answers turned it. Every step a bound cut short is counted
  (``n_clamped_low``, ``n_clamped_high``);
- of what remains an even count is kept, dropping the earliest, so peaks and
  valleys are paired.

``reversal_mean`` is the older figure, unchanged: the mean of the last even
number of all reversals, the first ones and those at a bound included.

What counts as a success is the experiment's business, not this module's —
the same rule QUEST+ follows. ``score`` maps a completed trial to True/False;
built from a config, it is the task's own ``Task.score_trial``, so a task
titrating a magnitude or a settling error rather than accuracy steps the
staircase on that. Without one, success is ``TrialResult.outcome.success``.
The staircase never reads the trial record itself: a scheduler with its own
idea of "correct" is how a scheduler and an analysis end up disagreeing about
what "correct" meant, so the definition stays in the task, in one place.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np

from alhazen._lazy import lazy_module
from alhazen.core.engine import TrialResult
from alhazen.paradigms.base import Condition, _success_from_outcome, _verdict

if TYPE_CHECKING:
    import pandas as pd
else:
    pd = lazy_module("pandas")


def convergence_point(
    n_up: int = 1, n_down: int = 2, step_up: float = 1.0, step_down: float = 1.0
) -> float | None:
    """The proportion of successes an up-down rule converges on.

    The staircase settles where the expected move is zero. For ``n_down``
    successes down and one failure up that is ``p**n_down * step_down ==
    (1 - p**n_down) * step_up``, so ``p = (step_up / (step_up +
    step_down)) ** (1 / n_down)``: 0.707 for 2-down-1-up, 0.794 for
    3-down-1-up, 0.75 for 1-down-1-up with a step up three times the step
    down. One success down and ``n_up`` failures up is the mirror image.
    None when both counts are above 1, which has no such closed form.
    """
    if n_up < 1 or n_down < 1:
        raise ValueError("n_up and n_down must be >= 1")
    if step_up <= 0 or step_down <= 0:
        raise ValueError("step_up and step_down must be > 0")
    total = step_up + step_down
    if n_up == 1:
        return float((step_up / total) ** (1.0 / n_down))
    if n_down == 1:
        return float(1.0 - (step_down / total) ** (1.0 / n_up))
    return None


class UpDownStaircase:
    """One transformed up-down staircase over a single condition parameter.

    Stops after ``n_reversals`` reversals or ``n_trials`` completed trials,
    whichever is given (both may be, and whichever comes first ends it).
    ``n_reversals`` counts every reversal, the discarded ones included.

    ``step_up`` and ``step_down`` default to ``step``. ``discard_reversals``
    is how many of the first reversals the threshold estimate leaves out
    (module docstring).

    ``score`` decides whether a completed trial was a success (default:
    ``outcome.success``). It is asked about completed trials only, and must
    return a bool (numpy's included); anything else raises TypeError.
    """

    def __init__(
        self,
        parameter: str,
        start: float,
        step: float,
        n_up: int = 1,
        n_down: int = 2,
        n_reversals: int | None = None,
        n_trials: int | None = None,
        min_value: float | None = None,
        max_value: float | None = None,
        fixed: dict[str, Any] | None = None,
        score: Callable[[TrialResult], bool] | None = None,
        step_up: float | None = None,
        step_down: float | None = None,
        discard_reversals: int = 4,
    ) -> None:
        if step <= 0:
            raise ValueError("step must be > 0 — direction comes from n_up/n_down, not its sign")
        for name, given in (("step_up", step_up), ("step_down", step_down)):
            if given is not None and given <= 0:
                raise ValueError(f"{name} must be > 0, got {given}")
        if isinstance(discard_reversals, bool) or discard_reversals < 0:
            raise ValueError(f"discard_reversals must be 0 or more, got {discard_reversals!r}")
        if n_up < 1 or n_down < 1:
            raise ValueError("n_up and n_down must be >= 1")
        if n_reversals is None and n_trials is None:
            # Without a stopping rule the session would never end, and the
            # experimenter would discover that only by watching it not stop.
            raise ValueError("give n_reversals, n_trials, or both — a staircase must stop")
        self._parameter = parameter
        self._value = float(start)
        self._step_up = float(step if step_up is None else step_up)
        self._step_down = float(step if step_down is None else step_down)
        self._discard = int(discard_reversals)
        self._n_up = n_up
        self._n_down = n_down
        self._n_reversals = n_reversals
        self._n_trials = n_trials
        self._min = min_value
        self._max = max_value
        self._fixed = dict(fixed or {})
        # `is not None` rather than `or`: a scorer is replaced only when none
        # was given, never because the object passed in happens to be falsy.
        self._score = score if score is not None else _success_from_outcome

        self._successes = 0  # consecutive, reset by a failure
        self._failures = 0  # consecutive, reset by a success
        self._last_direction = 0  # -1 = getting harder, +1 = easier, 0 = not moved yet
        self.reversals: list[float] = []
        # One per reversal: whether it was at min_value or max_value.
        self.reversal_at_bound: list[bool] = []
        # Steps a bound cut short: the staircase asked for a value below
        # min_value (low) or above max_value (high) and was held at the bound.
        self.n_clamped_low = 0
        self.n_clamped_high = 0
        self.history: list[tuple[float, bool]] = []  # (value, success) per completed trial
        # Non-completed attempts at the trial now being served.
        self._retries = 0

    @property
    def finished(self) -> bool:
        if self._n_reversals is not None and len(self.reversals) >= self._n_reversals:
            return True
        return self._n_trials is not None and len(self.history) >= self._n_trials

    @property
    def value(self) -> float:
        return self._value

    def next(self) -> Condition | None:
        if self.finished:
            return None
        return Condition({**self._fixed, self._parameter: self._value})

    def record(self, condition: Condition, result: TrialResult) -> None:
        if not result.outcome.completed:
            # No measurement exists, so the staircase must not move: stepping
            # on a fixation break would walk the estimate toward wherever the
            # subject happened to stop cooperating. The scorer is not asked
            # either: there is no trial for it to judge. next() serves the
            # same value again, so the attempt is simply retried.
            self._retries += 1
            return
        self._retries = 0
        # The scorer's verdict, not outcome.success: a task titrating
        # something other than accuracy has said what a success is. _verdict
        # refuses anything but True/False (a scorer that forgot its `return`
        # hands back None, which would read as a failure on every trial), and
        # gives back a Python bool, so `history` holds real booleans.
        success = _verdict(self._score, result)
        self.history.append((self._value, success))
        if success:
            self._successes += 1
            self._failures = 0
        else:
            self._failures += 1
            self._successes = 0

        if success and self._successes >= self._n_down:
            self._step_by(-1)
            self._successes = 0
        elif not success and self._failures >= self._n_up:
            self._step_by(+1)
            self._failures = 0

    def _step_by(self, direction: int) -> None:
        """Move one step; record a reversal when the direction changes."""
        if self._last_direction != 0 and direction != self._last_direction:
            # The reversal is recorded at the value the staircase turned
            # around AT, which is the value an analysis averages.
            self.reversals.append(self._value)
            self.reversal_at_bound.append(
                (self._min is not None and self._value <= self._min)
                or (self._max is not None and self._value >= self._max)
            )
        self._last_direction = direction
        value = self._value + direction * (self._step_up if direction > 0 else self._step_down)
        if self._min is not None and value < self._min:
            value = self._min
            self.n_clamped_low += 1
        if self._max is not None and value > self._max:
            value = self._max
            self.n_clamped_high += 1
        self._value = value

    def row_state(self) -> dict[str, Any]:
        """The staircase before the trial now served, for that trial's row:
        which completed trial of the staircase it will be, the reversals so
        far, the direction of the last step (-1 harder, 1 easier, 0 none
        yet), the run of successes and of failures, and which attempt at the
        trial this is. The value itself is the condition parameter.

        A staircase has no plan written in advance, so its planned trial is
        defined as its next completed trial: ``plan_trial`` is
        ``staircase_trial``, and every attempt until one completes is an
        attempt at that trial."""
        return {
            "plan_trial": len(self.history) + 1,
            "staircase_trial": len(self.history) + 1,
            "staircase_n_reversals": len(self.reversals),
            "staircase_direction": self._last_direction,
            "staircase_successes": self._successes,
            "staircase_failures": self._failures,
            "plan_attempt": self._retries + 1,
        }

    def plan_key(self) -> Any:
        """The staircase's next completed trial (``row_state``)."""
        return len(self.history) + 1

    def used_reversals(self) -> list[float]:
        """The reversals the threshold estimate averages: past the first
        ``discard_reversals``, not at a bound, and an even count of them
        (the earliest dropped when the count is odd)."""
        kept = [
            value
            for value, at_bound in zip(
                self.reversals[self._discard :],
                self.reversal_at_bound[self._discard :],
                strict=True,
            )
            if not at_bound
        ]
        return kept[len(kept) % 2 :]

    def summary_row(self) -> dict[str, Any]:
        # reversal_mean keeps its meaning: the mean of the last even number
        # of every reversal. `threshold` is the estimate (module docstring).
        usable = self.reversals[-(len(self.reversals) // 2 * 2) :] if self.reversals else []
        used = self.used_reversals()
        return {
            "parameter": self._parameter,
            "final_value": self._value,
            "n_trials": len(self.history),
            "n_reversals": len(self.reversals),
            "reversal_mean": float(np.mean(usable)) if usable else float("nan"),
            "finished": self.finished,
            "threshold": float(np.mean(used)) if used else float("nan"),
            "n_reversals_used": len(used),
            "n_reversals_discarded": min(self._discard, len(self.reversals)),
            "n_reversals_at_bound": sum(self.reversal_at_bound),
            "n_clamped_low": self.n_clamped_low,
            "n_clamped_high": self.n_clamped_high,
            "step_up": self._step_up,
            "step_down": self._step_down,
            "converges_on": convergence_point(
                self._n_up, self._n_down, self._step_up, self._step_down
            ),
        }

    def summary(self) -> pd.DataFrame:
        return pd.DataFrame([self.summary_row()])


class InterleavedStaircases:
    """Several staircases run at once, served in random order among those not
    yet finished.

    Interleaving rather than running them one after another is what keeps the
    comparison between them fair: a subject who tires or improves over a
    session affects every staircase equally instead of only the later ones.
    Which staircase a trial belongs to travels in the condition itself (and so
    into the trial record), which is how ``record`` routes the result back.
    Each staircase then scores it with its own ``score``; ``make_scheduler``
    gives every one of them the task's.
    """

    def __init__(
        self,
        staircases: dict[str, UpDownStaircase],
        rng: np.random.Generator,
        label_key: str = "staircase",
    ) -> None:
        if not staircases:
            raise ValueError("InterleavedStaircases needs at least one staircase")
        self._staircases = dict(staircases)
        self._rng = rng
        self._label_key = label_key
        self._last_label: str | None = None

    def next(self) -> Condition | None:
        unfinished = sorted(
            label for label, stair in self._staircases.items() if not stair.finished
        )
        if not unfinished:
            return None
        # Sorted first, then drawn from the injected rng: the choice depends
        # only on the seed and on which staircases are live, never on dict
        # insertion order.
        label = str(self._rng.choice(unfinished))
        condition = self._staircases[label].next()
        if condition is None:  # finished between the check and the draw
            return None
        self._last_label = label
        return Condition({**condition.params, self._label_key: label})

    def row_state(self) -> dict[str, Any]:
        """The state of the staircase the trial last served belongs to."""
        if self._last_label is None:
            return {}
        return self._staircases[self._last_label].row_state()

    def plan_key(self) -> Any:
        """The staircase last served and its next completed trial."""
        if self._last_label is None:
            return None
        return (self._last_label, self._staircases[self._last_label].plan_key())

    def record(self, condition: Condition, result: TrialResult) -> None:
        label = condition.params.get(self._label_key)
        staircase = self._staircases.get(str(label))
        if staircase is None:
            # A condition from somewhere else cannot be scored here; guessing
            # a staircase would corrupt one of them silently.
            raise ValueError(
                f"record() got a condition labelled {label!r}, which is none of "
                f"{sorted(self._staircases)}"
            )
        staircase.record(condition, result)

    def summary(self) -> pd.DataFrame:
        rows = []
        for label, staircase in sorted(self._staircases.items()):
            rows.append({self._label_key: label, **staircase.summary_row()})
        return pd.DataFrame(rows)
