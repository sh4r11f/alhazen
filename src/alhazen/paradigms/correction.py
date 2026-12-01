"""CorrectionTrials: repeat a missed trial until it is answered correctly.

A correction trial is the same condition again, straight after a completed
trial that failed, and again after each failed correction up to
``max_repeats``. It is a training device: a subject that answers one side
whatever is shown gets that side's misses back until it switches.

Correction trials are extra. The scheduler underneath never hears of them:
they use up no planned trial, move no staircase and enter no QUEST+
posterior. Each is marked on its row (``correction_trial``), and the
training criteria leave them out of their window.

A correction belongs to the training stage its missed trial ran at. When
the stage changes before it is served, it is dropped (``drop_pending``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from alhazen.core.engine import TrialResult
from alhazen.paradigms.base import Condition, TrialSource, _verdict


class CorrectionTrials:
    """``inner`` with correction trials after its failed trials.

    ``score`` decides whether a completed trial succeeded (the task's
    ``score_trial``); without it a trial failed when its outcome's
    ``success`` is False, and an outcome that defines no success never
    triggers a correction. A trial that did not complete triggers none
    either: the scheduler underneath already serves it again.
    """

    def __init__(
        self,
        inner: TrialSource,
        max_repeats: int = 3,
        score: Callable[[TrialResult], bool] | None = None,
    ) -> None:
        if max_repeats < 1:
            raise ValueError(f"max_repeats must be 1 or more, got {max_repeats}")
        self._inner = inner
        self._max_repeats = max_repeats
        self._score = score
        # The condition owed again, and how many corrections of it are done.
        self._owed: Condition | None = None
        self._done = 0
        self._serving_correction = False
        self._owed_plan_key: Any = None
        self.n_correction_trials = 0

    def _failed(self, result: TrialResult) -> bool:
        if not result.outcome.completed:
            return False
        if self._score is not None:
            return not _verdict(self._score, result)
        return result.outcome.success is False

    def next(self) -> Condition | None:
        if self._owed is not None:
            self._serving_correction = True
            return self._owed
        self._serving_correction = False
        return self._inner.next()

    def record(self, condition: Condition, result: TrialResult) -> None:
        if self._serving_correction and condition is self._owed:
            if not result.outcome.completed:
                return  # no answer: the same correction trial again
            self._done += 1
            self.n_correction_trials += 1
            if not self._failed(result) or self._done >= self._max_repeats:
                self._owed = None
            return
        key = getattr(self._inner, "plan_key", None)
        plan_key = key() if callable(key) else None
        self._inner.record(condition, result)
        if self._failed(result):
            self._owed, self._done, self._owed_plan_key = condition, 0, plan_key

    def drop_pending(self) -> bool:
        """Give up the correction that is owed, if one is. True when one was.

        The session calls this when the training stage changes: a correction
        repeats a trial of the stage that was missed, and built under the
        new stage's parameters it would be a different trial, recorded on
        the new stage's rows. The failed trial stays as it was recorded.
        """
        if self._owed is None:
            return False
        self._owed = None
        self._serving_correction = False
        return True

    def row_state(self) -> dict[str, Any]:
        if self._serving_correction:
            return {"correction_trial": True, "correction_repeat": self._done + 1}
        state = getattr(self._inner, "row_state", None)
        return {**(state() if callable(state) else {}), "correction_trial": False}

    def plan_key(self) -> Any:
        """A correction trial is a trial of its own, not an attempt at the
        planned trial it follows."""
        if self._serving_correction:
            return ("correction", self._owed_plan_key, self.n_correction_trials)
        key = getattr(self._inner, "plan_key", None)
        return key() if callable(key) else None

    def summary(self) -> Any | None:
        return self._inner.summary()

    def __getattr__(self, name: str) -> Any:
        # Block breaks, a staircase's value and the rest are the scheduler's
        # own underneath.
        if name.startswith("__") or name == "_inner":
            raise AttributeError(name)
        return getattr(self._inner, name)
