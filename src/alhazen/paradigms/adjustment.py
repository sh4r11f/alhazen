"""Method of adjustment: the subject sets the stimulus, not the scheduler.

There is nothing to titrate here — the measurement is wherever the subject
stops turning the knob — so the scheduler's whole job is to serve the same
condition the planned number of times and re-queue any trial that ended
without a setting. The work is in the phase (task/phases/adjustment.py).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from alhazen._lazy import lazy_module
from alhazen.core.engine import TrialResult
from alhazen.paradigms.base import Condition, RetryPlacement, SimpleSequence

if TYPE_CHECKING:
    import pandas as pd
else:
    pd = lazy_module("pandas")


class AdjustmentTrials(SimpleSequence):
    """``n_trials`` presentations of each condition, shuffled, re-queueing any
    trial that produced no setting.

    A SimpleSequence in everything but its defaults — no conditions means one
    nameless condition, and a single condition is never shuffled — and its
    summary, which counts the settings collected. The queue and its re-serve
    rule are SimpleSequence's own.

    ``start_parameter`` with ``start_range`` gives every trial a starting
    value drawn uniformly from the range with the injected rng, as that
    condition parameter. It is on the trial's row like any condition
    parameter, so the setting can be read against where the subject started.
    A fixed start biases the setting toward it; a random one spreads that
    bias and records it. A retry draws a new start.
    """

    def __init__(
        self,
        n_trials: int,
        conditions: list[Condition] | None = None,
        rng: np.random.Generator | None = None,
        shuffle: bool = True,
        *,
        retry: RetryPlacement = "end",
        retry_min_distance: int = 2,
        balanced: bool = False,
        start_parameter: str | None = None,
        start_range: tuple[float, float] | None = None,
    ) -> None:
        # Checked here, before SimpleSequence's own check, so the message
        # names this class's parameter rather than n_repeats.
        if n_trials < 1:
            raise ValueError(f"n_trials must be >= 1, got {n_trials}")
        cells = list(conditions) if conditions else [Condition({})]
        if (start_parameter is None) != (start_range is None):
            raise ValueError("give start_parameter and start_range together, or neither")
        if start_parameter is not None:
            assert start_range is not None
            low, high = start_range
            if not low < high:
                raise ValueError(
                    f"start_range must be (low, high) with low < high, got {start_range}"
                )
            if rng is None:
                raise ValueError("a random start requires the injected scheduler rng")
            if any(start_parameter in cell.params for cell in cells):
                raise ValueError(
                    f"start_parameter {start_parameter!r} is already a condition parameter of "
                    f"this task: the random start would replace it"
                )
        self._start_parameter = start_parameter
        self._start_range = start_range
        self._start_rng = rng
        # The condition handed out with its start, and the queued one it wraps.
        self._with_start: tuple[Condition, Condition] | None = None
        # Only a plan with more than one distinct condition has an order worth
        # shuffling; a single condition repeated needs no rng to be handed in,
        # and takes no draw from one that is (so the Generator it shares with
        # other blocks' schedulers is left exactly where it was).
        super().__init__(
            cells,
            n_repeats=n_trials,
            rng=rng,
            shuffle=shuffle and len(cells) > 1,
            retry=retry,
            retry_min_distance=retry_min_distance,
            balanced=balanced,
        )
        self._completed = 0

    def next(self) -> Condition | None:
        condition = super().next()
        if condition is None or self._start_parameter is None:
            return condition
        assert self._start_range is not None and self._start_rng is not None
        start = float(self._start_rng.uniform(*self._start_range))
        handed = Condition({**condition.params, self._start_parameter: start})
        self._with_start = (handed, condition)
        return handed

    def record(self, condition: Condition, result: TrialResult) -> None:
        if result.outcome.completed:
            self._completed += 1
        if self._with_start is not None and self._with_start[0] is condition:
            condition = self._with_start[1]
        # Whether the condition goes back on the queue is the shared queue's
        # decision, made the same way for every queue-based scheduler.
        super().record(condition, result)

    def summary(self) -> pd.DataFrame:
        return pd.DataFrame([{"n_completed": self._completed, "n_remaining": self.remaining()}])
