"""QUEST+: pick the stimulus that will teach you the most about the observer.

Instead of sampling a fixed grid, QUEST+ (Watson, 2017) keeps a posterior over
the psychometric function's parameters and, each trial, presents the intensity
whose expected outcome entropy is lowest — the one whose answer, whichever it
turns out to be, leaves the least uncertainty behind. That converges on a
threshold in a fraction of the trials a fixed grid needs.

Implemented here in numpy rather than delegating to a renderer's staircase
class: this is arithmetic over a parameter grid, and a scheduler that dragged
in the display stack would make adaptive experiments impossible to run — or
test — on a machine with no renderer installed.

What counts as a "success" is the experiment's business, not this module's.
``score`` maps a finished trial to True/False, so a task can titrate accuracy
(``outcome.success``, the default), or a magnitude crossing a criterion, or
anything else it can compute from the result. It must return a bool (numpy's
included); anything else raises TypeError rather than being read as truthy.

The guess rate is never assumed. The lower asymptote of the psychometric
function is given as ``lower_asymptotes``, or derived from ``n_alternatives``
(1/n: 0.5 for two alternatives), and a block that gives neither is refused.
A wrong one moves the threshold: a 5% guess rate fitted to a two-alternative
observer, who is right half the time by chance, reads every correct guess as
evidence of seeing and puts the threshold too low.

The prior is uniform over the grid: every combination of the listed
thresholds, slopes, lower asymptotes and lapse rates starts equally likely.
The spacing of a grid is therefore part of the prior (log-spaced thresholds
are a prior flat in log threshold), and a value that is not on a grid has
prior probability zero and cannot be estimated. The posterior mean and SD
are sums over that grid, in the grid's own units.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

from alhazen._lazy import lazy_module
from alhazen.core.engine import TrialResult
from alhazen.paradigms.base import Condition, _success_from_outcome, _verdict

if TYPE_CHECKING:
    import pandas as pd
else:
    pd = lazy_module("pandas")

StimScale = Literal["linear", "log10", "dB"]
InterleaveOrder = Literal["random", "round_robin"]

# Lapse-rate grids that can be asked for by name (``lapse_grid`` in the
# config). The default stays the single 2% of ``lapse_rates``. A monkey
# lapses more, and by an amount nobody knows in advance: fixing 2% there
# makes QUEST+ explain every lapse with a shallower slope or a higher
# threshold. The grid includes the default 2% and reaches 20%.
LAPSE_GRIDS: dict[str, tuple[float, ...]] = {"monkey": (0.0, 0.02, 0.05, 0.1, 0.2)}

# The name the summary gives the prior (see the module docstring).
PRIOR = "uniform_over_grid"


def guess_rates(
    lower_asymptotes: Sequence[float] | None, n_alternatives: int | None
) -> tuple[float, ...]:
    """The lower-asymptote grid: stated, or 1/``n_alternatives``.

    Refused (ValueError): neither given; ``n_alternatives`` that is not a
    whole number of 2 or more; a stated grid that is empty or holds a value
    outside [0, 1); and both given where the stated grid is not exactly the
    one rate the alternatives imply. A task with no forced choice (yes/no
    detection) states its rate and leaves ``n_alternatives`` out.
    """
    derived: float | None = None
    if n_alternatives is not None:
        if (
            isinstance(n_alternatives, bool)
            or not isinstance(n_alternatives, int | np.integer)
            or n_alternatives < 2
        ):
            raise ValueError(
                f"n_alternatives must be a whole number of 2 or more, got {n_alternatives!r}. "
                f"A task with no forced choice states lower_asymptotes instead"
            )
        derived = 1.0 / int(n_alternatives)
    if lower_asymptotes is None:
        if derived is None:
            raise ValueError(
                "QUEST+ needs the guess rate: give n_alternatives (the guess rate is then "
                "1/n, 0.5 for two alternatives) or lower_asymptotes (for a task with no "
                "forced choice, such as [0.0] or [0.05] for yes/no detection). There is no "
                "default: the 0.05 older versions assumed puts the threshold of a "
                "two-alternative observer too low. A file that relied on it reads as "
                "before with lower_asymptotes: [0.05]"
            )
        return (derived,)
    stated = tuple(float(rate) for rate in lower_asymptotes)
    if not stated or any(not (0.0 <= rate < 1.0) for rate in stated):
        raise ValueError(
            f"lower_asymptotes must be a non-empty list of guess rates, each 0 or more and "
            f"below 1, got {list(lower_asymptotes)!r}"
        )
    if derived is not None and not (len(stated) == 1 and abs(stated[0] - derived) < 1e-6):
        raise ValueError(
            f"lower_asymptotes={list(stated)!r} does not match n_alternatives={n_alternatives}, "
            f"whose guess rate is {derived:.6g}. Give one of the two, or make them agree"
        )
    return stated


def weibull(
    intensity: np.ndarray | float,
    threshold: np.ndarray | float,
    slope: np.ndarray | float,
    lower_asymptote: np.ndarray | float,
    lapse_rate: np.ndarray | float,
    scale: StimScale = "linear",
) -> np.ndarray:
    """Probability of a success at ``intensity``, for one parameter set.

    Three intensity scales, because "twice the contrast" and "twice the
    decibels" are different questions: ``linear`` compares intensity to
    threshold as a ratio, ``log10`` and ``dB`` as a difference (the latter in
    20·log10 units).

    The asymptotes are the conventional ones: performance runs from
    ``lower_asymptote`` at zero intensity — the guess rate, which is 0.5 for a
    two-alternative task and near 0 for detection — up to ``1 - lapse_rate``,
    the ceiling an attentive observer still falls short of.
    """
    intensity = np.asarray(intensity, dtype=float)
    threshold = np.asarray(threshold, dtype=float)
    if scale == "linear":
        # A ratio scale has no meaning at or below zero threshold; treated as
        # "infinitely easy" rather than allowed to produce a silent nan.
        with np.errstate(divide="ignore", invalid="ignore"):
            safe = np.where(threshold > 0, threshold, 1.0)
            ratio = np.where(threshold > 0, intensity / safe, np.inf)
        exponent = -np.power(np.clip(ratio, 0.0, None), slope)
    elif scale == "log10":
        exponent = -np.power(10.0, slope * (intensity - threshold))
    else:  # "dB"
        exponent = -np.power(10.0, slope * (intensity - threshold) / 20.0)
    return lower_asymptote + (1.0 - lower_asymptote - lapse_rate) * (1.0 - np.exp(exponent))


class QuestPlusEstimator:
    """The Bayesian half: a posterior over (threshold, slope, lower asymptote,
    lapse rate), and the next intensity to present.

    Kept separate from the scheduler so the statistics can be tested directly —
    simulate an observer with a known threshold, feed responses, and check the
    estimate converges — with no session, no trials, and no rig.
    """

    def __init__(
        self,
        intensities: Sequence[float],
        thresholds: Sequence[float],
        slopes: Sequence[float] = (3.5,),
        lower_asymptotes: Sequence[float] | None = None,
        lapse_rates: Sequence[float] = (0.02,),
        scale: StimScale = "linear",
        n_alternatives: int | None = None,
    ) -> None:
        if len(intensities) == 0 or len(thresholds) == 0:
            raise ValueError("QUEST+ needs a non-empty intensity grid and threshold grid")
        lower_asymptotes = guess_rates(lower_asymptotes, n_alternatives)
        self.n_alternatives = None if n_alternatives is None else int(n_alternatives)
        # Sorted grids: the same config content must produce the same session
        # whatever order its file listed the values in.
        self.intensities = np.array(sorted(intensities), dtype=float)
        grids = np.meshgrid(
            np.array(sorted(thresholds), dtype=float),
            np.array(sorted(slopes), dtype=float),
            np.array(sorted(lower_asymptotes), dtype=float),
            np.array(sorted(lapse_rates), dtype=float),
            indexing="ij",
        )
        self.param_names = ("threshold", "slope", "lower_asymptote", "lapse_rate")
        # Flattened to one axis: the posterior is over parameter *combinations*,
        # and every operation below is "for each combination", never per-axis.
        self._params = np.stack([g.ravel() for g in grids], axis=1)
        # The prior: uniform over the combinations (module docstring).
        self._log_posterior = np.full(len(self._params), -np.log(len(self._params)))

        # p(success | intensity, params) for the whole grid, computed once:
        # it never changes, only the posterior over params does.
        self._p_success = np.empty((len(self.intensities), len(self._params)))
        for i, intensity in enumerate(self.intensities):
            self._p_success[i] = weibull(
                intensity,
                self._params[:, 0],
                self._params[:, 1],
                self._params[:, 2],
                self._params[:, 3],
                scale=scale,
            )
        # Clipped away from 0 and 1 so a single surprising response can never
        # take a parameter combination's likelihood to exactly zero — from
        # which no amount of later evidence could recover it.
        np.clip(self._p_success, 1e-9, 1 - 1e-9, out=self._p_success)
        self.n_responses = 0

    @property
    def posterior(self) -> np.ndarray:
        return np.exp(self._log_posterior)

    def next_intensity(self) -> float:
        """The intensity whose expected posterior entropy is lowest.

        For each candidate: work out how likely each answer is under the
        current posterior, what the posterior would become after each answer,
        and how uncertain that leaves things. Present the candidate with the
        lowest expected uncertainty.
        """
        posterior = self.posterior
        p_success = self._p_success @ posterior  # marginal p(success) per intensity
        expected_entropy = np.empty(len(self.intensities))
        for i in range(len(self.intensities)):
            entropy = 0.0
            for outcome_p, likelihood in (
                (p_success[i], self._p_success[i]),
                (1.0 - p_success[i], 1.0 - self._p_success[i]),
            ):
                if outcome_p <= 0:
                    continue
                updated = likelihood * posterior
                updated = updated / updated.sum()
                entropy += outcome_p * _entropy(updated)
            expected_entropy[i] = entropy
        # argmin ties break toward the lower intensity, deterministically —
        # a random tie-break would make the same seed produce different
        # sessions on different numpy versions.
        return float(self.intensities[int(np.argmin(expected_entropy))])

    def add_response(self, intensity: float, success: bool) -> None:
        """Fold one answer into the posterior."""
        index = int(np.argmin(np.abs(self.intensities - intensity)))
        likelihood = self._p_success[index] if success else 1.0 - self._p_success[index]
        # Updated in log space: over dozens of trials a product of small
        # likelihoods underflows to zero, taking the whole posterior with it.
        self._log_posterior = self._log_posterior + np.log(likelihood)
        self._log_posterior -= _log_sum_exp(self._log_posterior)
        self.n_responses += 1

    def estimate(self) -> dict[str, float]:
        """Posterior mean of each parameter — the estimate QUEST+ reports."""
        posterior = self.posterior
        return {
            name: float(np.sum(self._params[:, i] * posterior))
            for i, name in enumerate(self.param_names)
        }

    def estimate_sd(self) -> dict[str, float]:
        """Posterior SD of each parameter, in the grid's units: how far the
        answers so far leave it undecided. 0 for a parameter whose grid has
        one value, which was fixed and not estimated."""
        posterior = self.posterior
        sds = {}
        for i, name in enumerate(self.param_names):
            values = self._params[:, i]
            if np.ptp(values) == 0:
                # Exactly 0, not the rounding error of a sum.
                sds[name] = 0.0
                continue
            mean = float(np.sum(values * posterior))
            sds[name] = float(np.sqrt(max(float(np.sum((values - mean) ** 2 * posterior)), 0.0)))
        return sds

    def entropy(self) -> float:
        return _entropy(self.posterior)


def _entropy(posterior: np.ndarray) -> float:
    nonzero = posterior[posterior > 0]
    return float(-np.sum(nonzero * np.log(nonzero)))


def _log_sum_exp(values: np.ndarray) -> float:
    peak = float(np.max(values))
    return peak + float(np.log(np.sum(np.exp(values - peak))))


class QuestPlus:
    """The scheduler: one estimator per interleaved level.

    With more than one level, each trial's level is drawn from ``rng`` among
    the levels that still have trials to run (``interleave_order="random"``,
    the default), so a subject cannot tell the next level from the last.
    ``"round_robin"`` serves them in a fixed cycle, as earlier versions did.
    One level draws nothing from ``rng``.

    The guess rate comes from ``lower_asymptotes`` or ``n_alternatives``
    (``guess_rates``); neither is refused.

    Two rules, both about not corrupting the posterior:

    - an attempt that produced no measurement never reaches ``add_response``.
      Scoring a fixation break as a failure would drag the threshold estimate
      toward wherever the subject stopped cooperating, and nothing downstream
      could tell that apart from a real failure;
    - the intensity that attempt was already committed to is re-served
      unchanged, rather than drawing a fresh one. Drawing again would leave
      the first intensity in the record with no answer against it.
    """

    def __init__(
        self,
        parameter: str,
        intensities: Sequence[float],
        thresholds: Sequence[float],
        slopes: Sequence[float] = (3.5,),
        lower_asymptotes: Sequence[float] | None = None,
        lapse_rates: Sequence[float] = (0.02,),
        n_trials: int = 60,
        scale: StimScale = "linear",
        interleave_by: str | None = None,
        interleave_levels: Sequence[Any] = (),
        fixed: dict[str, Any] | None = None,
        score: Callable[[TrialResult], bool] | None = None,
        n_alternatives: int | None = None,
        rng: np.random.Generator | None = None,
        interleave_order: InterleaveOrder = "random",
    ) -> None:
        if n_trials < 1:
            raise ValueError(f"n_trials must be >= 1, got {n_trials}")
        if interleave_by is not None and not interleave_levels:
            raise ValueError("interleave_by needs the levels to interleave over")
        if interleave_order not in ("random", "round_robin"):
            raise ValueError(
                f"interleave_order must be 'random' or 'round_robin', got {interleave_order!r}"
            )
        self._rng = rng
        self._interleave_order = interleave_order
        self._parameter = parameter
        self._interleave_by = interleave_by
        self._n_trials = n_trials
        self._fixed = dict(fixed or {})
        # `is not None` rather than `or`, as in UpDownStaircase: a scorer is
        # replaced only when none was given, never because the object passed
        # in happens to be falsy.
        self._score = score if score is not None else _success_from_outcome

        levels: list[Any] = sorted(interleave_levels) if interleave_by is not None else [None]
        # One per level. Typed as Any so mypy does not join the values (estimator,
        # level, flags) into a union that hides the estimator's attributes.
        self._entries: list[dict[str, Any]] = [
            {
                "level": level,
                "estimator": QuestPlusEstimator(
                    intensities,
                    thresholds,
                    slopes,
                    lower_asymptotes,
                    lapse_rates,
                    scale,
                    n_alternatives=n_alternatives,
                ),
                "served": None,
                "pending_retry": False,
            }
            for level in levels
        ]
        if len(self._entries) > 1 and interleave_order == "random" and rng is None:
            raise ValueError(
                "QUEST+ draws the level of each trial at random, so interleaved levels need "
                "the injected scheduler rng (make_scheduler passes it). "
                "interleave_order='round_robin' serves the levels in a fixed cycle and "
                "needs none"
            )
        self._cursor = 0
        self._row_state: dict[str, Any] = {}
        self._plan_key: Any = None

    def next(self) -> Condition | None:
        entry = self._next_entry()
        if entry is None:
            return None
        estimator: QuestPlusEstimator = entry["estimator"]
        # The posterior before this trial, for the trial's row.
        # QUEST+ has no plan written in advance: its planned trial is defined
        # as the level's next completed trial, so plan_trial is quest_trial.
        self._plan_key = (self._entries.index(entry), estimator.n_responses + 1)
        self._row_state = {
            "plan_trial": estimator.n_responses + 1,
            "quest_trial": estimator.n_responses + 1,
            "quest_threshold_mean": estimator.estimate()["threshold"],
            "quest_threshold_sd": estimator.estimate_sd()["threshold"],
            "quest_entropy": estimator.entropy(),
            "plan_attempt": entry.get("retries", 0) + 1,
        }
        if entry["pending_retry"]:
            return entry["served"]
        params: dict[str, Any] = {
            **self._fixed,
            self._parameter: estimator.next_intensity(),
        }
        if self._interleave_by is not None:
            params[self._interleave_by] = entry["level"]
        condition = Condition(params)
        entry["served"] = condition
        return condition

    def _next_entry(self) -> dict | None:
        """The level this trial belongs to; None once every level has had
        its trials."""
        if len(self._entries) > 1 and self._interleave_order == "random":
            live = [e for e in self._entries if e["estimator"].n_responses < self._n_trials]
            if not live:
                return None
            if len(live) == 1:
                return live[0]
            # The entries are in sorted level order, so the draw depends on
            # the seed and on which levels are live, nothing else. A level
            # waiting on a retry is drawn like any other: the retry comes
            # back at a moment the subject cannot predict.
            assert self._rng is not None
            return live[int(self._rng.integers(len(live)))]
        # One pass over the entries at most, so this always terminates.
        for _ in range(len(self._entries)):
            entry = self._entries[self._cursor]
            # Advanced unconditionally, whatever this call ends up doing:
            # that is what keeps the levels interleaved instead of hammering
            # whichever one needs a retry.
            self._cursor = (self._cursor + 1) % len(self._entries)
            if entry["estimator"].n_responses < self._n_trials:
                return entry
        return None

    def record(self, condition: Condition, result: TrialResult) -> None:
        entry = self._entry_for(condition)
        if not result.outcome.completed:
            entry["pending_retry"] = True
            entry["retries"] = entry.get("retries", 0) + 1
            return
        entry["pending_retry"] = False
        entry["retries"] = 0
        estimator: QuestPlusEstimator = entry["estimator"]
        # _verdict refuses anything but True/False: a scorer that forgot its
        # `return` hands back None, which would fold into the posterior as a
        # failure on every trial.
        estimator.add_response(condition.params[self._parameter], _verdict(self._score, result))

    def row_state(self) -> dict[str, Any]:
        """The posterior before the trial last served, for that trial's row:
        which completed trial of its level it will be, the posterior mean and
        SD of the threshold, the posterior's entropy, and which attempt at
        the trial this is."""
        return dict(self._row_state)

    def plan_key(self) -> Any:
        """The level last served and its next completed trial."""
        return self._plan_key

    def _entry_for(self, condition: Condition) -> dict:
        if self._interleave_by is None:
            return self._entries[0]
        level = condition.params.get(self._interleave_by)
        for entry in self._entries:
            if entry["level"] == level:
                return entry
        raise ValueError(
            f"record() got a condition with {self._interleave_by}={level!r}, which matches "
            f"none of this scheduler's levels ({[e['level'] for e in self._entries]!r})"
        )

    def summary(self) -> pd.DataFrame:
        rows = []
        for entry in self._entries:
            estimator: QuestPlusEstimator = entry["estimator"]
            means, sds = estimator.estimate(), estimator.estimate_sd()
            row: dict[str, Any] = {"interleave_value": entry["level"]}
            for name in estimator.param_names:
                # The posterior mean, and beside it the posterior SD.
                row[name] = means[name]
                row[f"{name}_sd"] = sds[name]
            row["n_trials"] = estimator.n_responses
            row["posterior_entropy"] = estimator.entropy()
            row["prior"] = PRIOR
            row["n_alternatives"] = estimator.n_alternatives
            rows.append(row)
        return pd.DataFrame(rows)
