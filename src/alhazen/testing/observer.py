"""A reference observer: a simulated subject whose psychometric function is
known, for testing that an adaptive procedure recovers it.

The function is the one QUEST+ fits (``paradigms.questplus.weibull``): a
guess rate at the bottom, one minus the lapse rate at the top, and a
Weibull between them. ``threshold`` is the Weibull's own threshold
parameter, the one QUEST+ estimates. An up-down staircase converges on a
proportion of successes instead (``paradigms.staircase.convergence_point``),
and ``intensity_for`` gives the intensity where this observer reaches it,
so both kinds of procedure have a true value to be held against.

Answers are drawn from the generator handed in, so a seed reproduces a
whole simulated session.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from alhazen.core.engine import TrialResult
from alhazen.core.trial import Outcome
from alhazen.paradigms.base import TrialSource
from alhazen.paradigms.questplus import StimScale, weibull

OBSERVER_SUCCESS = Outcome("OBSERVER_SUCCESS", completed=True, success=True)
OBSERVER_FAILURE = Outcome("OBSERVER_FAILURE", completed=True, success=False)
OBSERVER_NO_ANSWER = Outcome("OBSERVER_NO_ANSWER", completed=False)


class ReferenceObserver:
    """A simulated subject with a known psychometric function.

    ``guess_rate`` has no default, for the reason QUEST+'s has none: it is
    0.5 for two alternatives and 0 for yes/no detection, and assuming either
    is how a simulation ends up testing the wrong task. ``no_answer_rate`` is
    the chance a trial ends with no answer at all (a broken fixation), which
    a scheduler must serve again.
    """

    def __init__(
        self,
        threshold: float,
        *,
        guess_rate: float,
        slope: float = 3.5,
        lapse_rate: float = 0.02,
        scale: StimScale = "linear",
        no_answer_rate: float = 0.0,
        rng: np.random.Generator,
    ) -> None:
        if not 0.0 <= guess_rate < 1.0:
            raise ValueError(f"guess_rate must be in [0, 1), got {guess_rate}")
        if not 0.0 <= lapse_rate < 1.0 - guess_rate:
            raise ValueError(
                f"lapse_rate must be in [0, 1 - guess_rate), got {lapse_rate} with "
                f"guess_rate {guess_rate}"
            )
        if slope <= 0:
            raise ValueError(f"slope must be > 0, got {slope}")
        if scale == "linear" and threshold <= 0:
            raise ValueError("a linear scale needs a threshold above 0")
        if not 0.0 <= no_answer_rate < 1.0:
            raise ValueError(f"no_answer_rate must be in [0, 1), got {no_answer_rate}")
        self.threshold = float(threshold)
        self.slope = float(slope)
        self.guess_rate = float(guess_rate)
        self.lapse_rate = float(lapse_rate)
        self.scale: StimScale = scale
        self.no_answer_rate = float(no_answer_rate)
        self._rng = rng

    def p_success(self, intensity: float) -> float:
        """The probability of a success at ``intensity``."""
        return float(
            weibull(
                intensity, self.threshold, self.slope, self.guess_rate, self.lapse_rate, self.scale
            )
        )

    def intensity_for(self, p: float) -> float:
        """The intensity at which the probability of a success is ``p``: the
        inverse of ``p_success``. ``p`` must lie strictly between the guess
        rate and one minus the lapse rate."""
        low, high = self.guess_rate, 1.0 - self.lapse_rate
        if not low < p < high:
            raise ValueError(f"p must be between {low} and {high} for this observer, got {p}")
        # p = g + (1 - g - l)(1 - exp(-u))  =>  u = -ln(1 - (p - g) / (1 - g - l))
        u = -math.log(1.0 - (p - low) / (high - low))
        if self.scale == "linear":
            return self.threshold * u ** (1.0 / self.slope)
        if self.scale == "log10":
            return self.threshold + math.log10(u) / self.slope
        return self.threshold + 20.0 * math.log10(u) / self.slope

    def respond(self, intensity: float) -> Outcome:
        """One trial at ``intensity``: a success, a failure, or no answer."""
        if self.no_answer_rate and self._rng.random() < self.no_answer_rate:
            return OBSERVER_NO_ANSWER
        success = self._rng.random() < self.p_success(intensity)
        return OBSERVER_SUCCESS if success else OBSERVER_FAILURE


def run_observer(
    source: TrialSource,
    observer: ReferenceObserver,
    parameter: str,
    *,
    max_trials: int = 100_000,
) -> list[dict[str, Any]]:
    """Run ``source`` to its end with ``observer`` answering every trial at
    the value of the condition parameter ``parameter``. Returns one dict
    for each trial served: its condition's parameters and ``outcome``."""
    trials: list[dict[str, Any]] = []
    for _ in range(max_trials):
        condition = source.next()
        if condition is None:
            return trials
        outcome = observer.respond(float(condition.params[parameter]))
        source.record(condition, TrialResult(outcome=outcome, record={}))
        trials.append({**condition.params, "outcome": outcome.name})
    raise RuntimeError(f"the scheduler had not finished after {max_trials} trials")
