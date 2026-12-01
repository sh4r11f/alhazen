"""Deciding when a subject is ready to move on.

A criterion is a named metric over a sliding window of recent trials, and a
threshold. The metrics here are the three every shaping protocol ends up
using; an experiment registers its own for anything else.

The window holds *attempts*, not measurements: "how often does this subject
actually complete a trial" is the first thing a shaping protocol asks, and it
is unanswerable from completed trials alone. It holds the *subject's*
attempts, though: a paused one, and one lost to a system fault (dropped
frames, a tracker that stopped), never reach it — the supervisor leaves them
out (training/supervisor.py ``observe``), so no metric here ever sees one.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from typing import Any

from alhazen.errors import ConfigError
from alhazen.training.stages import BalanceCheck, StageCriteria

log = logging.getLogger(__name__)

# One window entry per trial attempt, written by the supervisor
# (training/supervisor.py ``observe``). Every entry has the keys in
# stages.WINDOW_KEYS, which the built-in metrics read — ``rt_ms`` is the RT
# taken from whichever record field the curriculum's ``rt_key`` names. An
# experiment's own metric sees those plus the record fields its curriculum
# lists in ``record_fields``, and nothing else from the trial record: the
# window is persisted in the subject's state file, so it is kept small.
TrialSummary = dict[str, Any]
MetricFn = Callable[[list[TrialSummary]], float]

_METRICS: dict[str, MetricFn] = {}


def register_metric(name: str, fn: MetricFn) -> None:
    """Add a metric a curriculum can name in its criteria.

    Registering over an existing name is refused: two metrics answering to
    one name would make a curriculum mean different things depending on
    import order.
    """
    if name in _METRICS:
        raise ConfigError(
            f"metric {name!r} is already registered — pick another name rather than "
            f"changing what an existing curriculum's criteria mean"
        )
    _METRICS[name] = fn


def metric_names() -> list[str]:
    return sorted(_METRICS)


def evaluate_metric(name: str, window: list[TrialSummary]) -> float:
    if name not in _METRICS:
        raise ConfigError(
            f"criterion names metric {name!r}, which is not registered (known: {metric_names()})"
        )
    return _METRICS[name](window)


# ---------------------------------------------------------------------------
# The built-in metrics
# ---------------------------------------------------------------------------


def completed_rate(window: list[TrialSummary]) -> float:
    """Fraction of attempts that produced a measurement.

    The engagement measure: a subject that breaks fixation on nine trials in
    ten is not ready for a harder one, however well it does on the tenth.
    """
    if not window:
        return 0.0
    return sum(1 for trial in window if trial.get("completed")) / len(window)


def success_rate(window: list[TrialSummary]) -> float:
    """Fraction of *completed* trials that succeeded.

    Denominator is completed trials, not all attempts: a broken fixation is
    not a wrong answer, and counting it as one would make the accuracy of an
    unengaged subject look like poor discrimination.
    """
    measured = [trial for trial in window if trial.get("completed")]
    if not measured:
        return 0.0
    return sum(1 for trial in measured if trial.get("success")) / len(measured)


def mean_rt_ms(window: list[TrialSummary]) -> float:
    """Mean reaction time over trials that recorded one.

    Returns NaN when nothing in the window has an RT, so a criterion on a
    task that records none never accidentally reads as "fast enough". The
    supervisor warns when that goes on for a whole ``min_trials`` of
    completed trials, since the usual cause is a curriculum whose ``rt_key``
    does not match the field the task's phases write.
    """
    times = [
        float(trial["rt_ms"])
        for trial in window
        if trial.get("rt_ms") is not None and trial.get("completed")
    ]
    if not times:
        return float("nan")
    return sum(times) / len(times)


register_metric("completed_rate", completed_rate)
register_metric("success_rate", success_rate)
register_metric("mean_rt_ms", mean_rt_ms)


# ---------------------------------------------------------------------------
# Balance and bias
# ---------------------------------------------------------------------------


def _missing(value: Any) -> bool:
    """No value: None, an empty cell of a trials table, or a NaN."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == "" or value.strip().lower() == "nan"
    return isinstance(value, float) and math.isnan(value)


def _level(value: Any) -> str:
    """A field's value as a level name. Text, so a window built from a
    trials table (strings) and one built from live records (numbers,
    booleans) agree on what the levels are: 1, 1.0 and "1.0" are one level."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        try:
            value = float(text)
        except ValueError:
            return text
        if not math.isfinite(value):
            return text
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def balance_report(balance: BalanceCheck, window: list[TrialSummary]) -> dict[str, Any]:
    """How the completed trials of ``window`` spread over the levels of each
    of ``balance.keys``, how the subject did on each, which way its answers
    lean, and every reason the window fails the check (``problems``, empty
    when it passes).

    ``completed`` is the number of completed trials, the denominator of
    everything else. ``coverage`` maps each key to ``{"n", "of", "share"}``:
    how many of them record it. ``levels`` maps each key to ``{level:
    {"n", "share", "success_rate"}}`` over the trials that do. ``response``
    is ``{"n", "of", "share"}`` for the trials that record both the answer
    and what was shown, and ``response_bias`` maps each level of
    ``response_of`` to the share of those trials that chose it minus the
    share that showed it: positive for a level the subject answers more
    often than it is shown.

    A missing value counts against the check (``min_coverage``,
    ``min_response_coverage``): the trials that have one are not taken to
    stand for those that do not.
    """
    measured = [trial for trial in window if trial.get("completed")]
    total = len(measured)
    problems: list[str] = []
    levels: dict[str, dict[str, dict[str, Any]]] = {}
    coverage: dict[str, dict[str, Any]] = {}
    if not measured:
        problems.append("the window holds no completed trial")
    for key in balance.keys:
        seen = [trial for trial in measured if not _missing(trial.get(key))]
        coverage[key] = {"n": len(seen), "of": total, "share": len(seen) / total if total else 0.0}
        levels[key] = {}
        if not measured:
            continue
        if len(seen) < balance.min_coverage * total - 1e-9:
            problems.append(
                f"{key} is recorded on {len(seen)} of {total} completed trials "
                f"(needed on {balance.min_coverage:.0%})"
            )
        if not seen:
            continue
        counts: dict[str, list[int]] = {}
        for trial in seen:
            tally = counts.setdefault(_level(trial[key]), [0, 0])
            tally[0] += 1
            tally[1] += 1 if trial.get("success") else 0
        levels[key] = {
            level: {"n": n, "share": n / len(seen), "success_rate": wins / n}
            for level, (n, wins) in sorted(counts.items())
        }
        if len(counts) < 2:
            problems.append(f"{key} took one value only ({next(iter(counts))})")
            continue
        shares = [entry["share"] for entry in levels[key].values()]
        if max(shares) - min(shares) > balance.max_imbalance + 1e-12:
            spread = ", ".join(f"{lv} {e['share']:.0%}" for lv, e in levels[key].items())
            problems.append(
                f"{key} is unbalanced ({spread}; allowed difference {balance.max_imbalance:.0%})"
            )
        for level, entry in levels[key].items():
            if entry["n"] < balance.min_per_level:
                problems.append(
                    f"{key} = {level} has {entry['n']} completed trial(s), "
                    f"fewer than {balance.min_per_level}"
                )
            floor = balance.min_success_rate
            if floor is not None and entry["success_rate"] < floor:
                problems.append(
                    f"success on {key} = {level} is {entry['success_rate']:.0%}, below {floor:.0%}"
                )
    report: dict[str, Any] = {
        "completed": total,
        "coverage": coverage,
        "levels": levels,
        "response_bias": {},
    }
    if balance.response_key is not None:
        report["response"], report["response_bias"] = _response_bias(
            balance, measured, levels, problems
        )
    return {"ok": not problems, "problems": problems, **report}


def _response_bias(
    balance: BalanceCheck,
    measured: list[TrialSummary],
    levels: dict[str, dict[str, dict[str, Any]]],
    problems: list[str],
) -> tuple[dict[str, Any], dict[str, float]]:
    """The paired-answer counts and the bias per level (``balance_report``),
    adding to ``problems``."""
    answer_key = balance.response_key
    assert answer_key is not None
    shown_key = balance.response_of or balance.keys[0]
    labels = {_level(k): _level(v) for k, v in (balance.response_labels or {}).items()}
    total = len(measured)
    paired = [
        (_level(trial[shown_key]), labels.get(_level(trial[answer_key]), _level(trial[answer_key])))
        for trial in measured
        if not _missing(trial.get(answer_key)) and not _missing(trial.get(shown_key))
    ]
    counts = {"n": len(paired), "of": total, "share": len(paired) / total if total else 0.0}
    if not measured:
        return counts, {}
    if len(paired) < balance.min_response_coverage * total - 1e-9:
        problems.append(
            f"{answer_key} and {shown_key} are both recorded on {len(paired)} of {total} "
            f"completed trials (needed on {balance.min_response_coverage:.0%})"
        )
    if not paired:
        return counts, {}
    shown_levels = set(levels.get(shown_key, {}))
    strangers = sorted({chosen for _, chosen in paired} - shown_levels)
    if strangers:
        problems.append(
            f"{answer_key} holds {strangers}, not values of {shown_key} "
            f"({sorted(shown_levels)}): record the answer in those values, or map it "
            f"with response_labels"
        )
        return counts, {}
    bias = {
        name: (
            sum(1 for _, chosen in paired if chosen == name)
            - sum(1 for shown, _ in paired if shown == name)
        )
        / len(paired)
        for name in sorted(shown_levels)
    }
    worst = max(bias, key=lambda name: bias[name])
    if bias[worst] > balance.max_response_bias + 1e-12:
        problems.append(
            f"answers lean to {shown_key} = {worst}: chosen on {bias[worst]:.0%} more "
            f"of the trials than it was shown (allowed {balance.max_response_bias:.0%})"
        )
    return counts, bias


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------


def decide(criteria: StageCriteria, window: list[TrialSummary]) -> str | None:
    """``"promote"``, ``"demote"``, or None — what this window justifies.

    Demotion is checked first, and deliberately: a subject that has fallen
    apart should be moved back even if some other metric happens to read well
    at the same moment. Nothing is decided until the window holds at least
    ``min_trials`` attempts, so an early run of luck cannot promote anyone.

    With a ``balance`` block a promotion also needs the window to pass it
    (``balance_report``): trials spread over the sides and conditions, and
    no response bias. It does not affect a demotion.
    """
    recent = window[-criteria.window :]
    if len(recent) < criteria.min_trials:
        return None

    for name, threshold in sorted(criteria.demote_when.items()):
        value = evaluate_metric(name, recent)
        # NaN compares false against everything, so a metric with no data
        # never triggers a demotion by accident.
        if value <= threshold:
            log.info(
                "demotion criterion met: %s = %.3f <= %.3f over %d trials",
                name,
                value,
                threshold,
                len(recent),
            )
            return "demote"

    if not criteria.promote_when:
        return None
    for name, threshold in sorted(criteria.promote_when.items()):
        if not evaluate_metric(name, recent) >= threshold:
            return None
    if criteria.balance is not None:
        report = balance_report(criteria.balance, recent)
        if not report["ok"]:
            log.info(
                "promotion criteria met over %d trials, but not promoted: %s",
                len(recent),
                "; ".join(report["problems"]),
            )
            return None
    log.info(
        "promotion criteria met over %d trials: %s",
        len(recent),
        ", ".join(f"{name} >= {value}" for name, value in sorted(criteria.promote_when.items())),
    )
    return "promote"
