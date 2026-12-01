"""How much juice a session delivered, trial by trial and in total.

A monkey session — an experiment session or a training stage — is paid
through the rig's reward line, and the person at the rig wants two things
from that at a glance: what each trial paid (and why: its outcome, a trial a
device cut short, a manual press of ``r``, a drop asked for mid-trial), and
how much the animal has had so far. Both are read from the session's own
event stream — the REWARD and REWARD_DELIVERED events the payer, the pause
controls and the engine write — so the plot, session.json's total and the
History details can never disagree with the record, or with the pump.

The amount is in µL when the rig has a reward calibration for every pulse
width delivered, on the line and at the voltage it ran (rig-<name>.reward.yaml,
config/reward_calibration.py); otherwise in pulses, with the valve-open time
beside it. The unit is always said.

    juice_payload(events, ul)  the live monitor's "juice" panel
    juice_totals(events, ul)   session.json's reward.delivered
    ul_by_width(cal, line, v)  µL per pulse for each measured width
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from typing import Any

# What a delivery was paid for, in the order the plot stacks them.
KINDS = ("outcome", "fault", "manual", "mid_trial", "calibration")
KIND_LABELS = {
    "outcome": "paid for the trial's outcome",
    "fault": "paid for a trial a device cut short (on_fault)",
    "manual": "manual reward (r)",
    "mid_trial": "mid-trial drop",
    "calibration": "calibration or validation target",
}
UL = "µL"
PULSES = "pulses"


def _payload(event: Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(event.get("payload"), dict):
        return dict(event["payload"])
    try:
        found = json.loads(event.get("payload_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _trial(event: Mapping[str, Any]) -> int:
    try:
        return int(float(event.get("trial_index")))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


class MeasuredUl(dict[int, float]):
    """µL per pulse by width, with how each width was measured: ``gaps``
    (``inter_pulse_ms``, or None where the calibration does not say) and
    ``trains`` (``pulses_per_train``, or None). A plain mapping, as callers
    passed before, has neither and prices by width alone."""

    gaps: dict[int, int | None]
    trains: dict[int, int | None]

    def __init__(self) -> None:
        super().__init__()
        self.gaps = {}
        self.trains = {}


def _spacing(delivery: Mapping[str, Any], ul: Mapping[int, float] | None) -> str | None:
    """How this delivery's volume is known: "measured", "not_recorded" (its
    width's calibration does not record its spacing), "width_only" (nothing
    to compare: a plain mapping, or an event with no spacing), or None when
    it has no measured volume.

    The calibration's own rule (config/reward_calibration.py
    spacing_match): a train is priced only by a measurement made as it was
    delivered; a zero-gap (continuous) train only by a measurement of that
    same opening, never from a per-pulse average.
    """
    from alhazen.config.reward_calibration import spacing_match

    width = delivery.get("pulse_ms")
    if not ul or width not in ul:
        return None
    gaps = getattr(ul, "gaps", None)
    gap = delivery.get("inter_pulse_ms")
    if gaps is None or gap is None:
        return "width_only"
    entry = {
        "pulse_ms": width,
        "inter_pulse_ms": gaps.get(width),
        "pulses_per_train": getattr(ul, "trains", {}).get(width),
    }
    refusal, spacing = spacing_match(entry, gap, delivery.get("n_pulses"))
    return None if refusal is not None else spacing


def _measured(delivery: Mapping[str, Any], ul: Mapping[int, float] | None) -> bool:
    return _spacing(delivery, ul) is not None


def _spacing_not_recorded(found: list[dict[str, Any]], ul: Mapping[int, float] | None) -> list[int]:
    """The widths, among these deliveries, priced by a calibration that
    does not record its spacing: their volume is a separated-pulse
    measurement at a gap nobody wrote down, not one made at theirs."""
    return sorted({d["pulse_ms"] for d in found if _spacing(d, ul) == "not_recorded"})


def ul_by_width(
    calibration: dict[str, Any] | None,
    *,
    line: str,
    voltage: float,
    identity: Mapping[str, Any] | None = None,
) -> MeasuredUl:
    """µL per pulse for every width the calibration measured on this line at
    this voltage, and with this gate polarity and pump settings when
    ``identity`` gives them (config/reward_calibration.py ``ul_per_pulse``'s
    rule)."""
    from alhazen.config.reward_calibration import ul_per_pulse

    found = MeasuredUl()
    for width in (calibration or {}).get("widths", {}):
        entry = ul_per_pulse(
            calibration, pulse_ms=int(width), line=line, voltage=voltage, identity=identity
        )
        if entry and entry.get("ul_per_pulse"):
            found[int(width)] = float(entry["ul_per_pulse"])
            gap = entry.get("inter_pulse_ms")
            found.gaps[int(width)] = int(gap) if isinstance(gap, (int, float)) else None
            train = entry.get("pulses_per_train")
            found.trains[int(width)] = int(train) if isinstance(train, (int, float)) else None
    return found


def _gap(pulses: Mapping[str, Any]) -> int | None:
    gap = pulses.get("inter_pulse_ms")
    return int(gap) if isinstance(gap, (int, float)) else None


def deliveries(events: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[int]]:
    """Every delivery that reached the valve, in order, and the trials whose
    delivery failed.

    A mid-trial drop is counted by its REWARD_DELIVERED (its REWARD marks
    when it was commanded; a cancelled or failed one never arrived). Every
    other REWARD is emitted after the pump finished, so it is the delivery.
    """
    found: list[dict[str, Any]] = []
    failed: list[int] = []
    for event in events:
        name = event.get("event")
        if name == "REWARD_FAILED":
            failed.append(_trial(event))
            continue
        if name not in {"REWARD", "REWARD_DELIVERED"}:
            continue
        payload = _payload(event)
        if name == "REWARD" and "reason" in payload and not payload.get("manual"):
            continue  # a mid-trial drop, counted when it is delivered
        if payload.get("manual"):
            kind = "manual"
        elif name == "REWARD_DELIVERED" or "reason" in payload:
            kind = "mid_trial"
        elif "fault" in payload:
            kind = "fault"
        elif payload.get("procedure") in ("calibration", "validation"):
            kind = "calibration"
        else:
            kind = "outcome"
        pulses = payload.get("pulses") or {}
        n = pulses.get("n_pulses")
        width = pulses.get("pulse_ms")
        found.append(
            {
                "trial_index": _trial(event),
                "kind": kind,
                "outcome": payload.get("outcome"),
                "n_pulses": int(n) if isinstance(n, (int, float)) else None,
                "pulse_ms": int(width) if isinstance(width, (int, float)) else None,
                "inter_pulse_ms": _gap(pulses),
            }
        )
    return found, failed


def uncertain_deliveries(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every delivery that failed after its train may have started
    (REWARD_FAILED with ``uncertain``), with the train that was commanded.

    Some, all or none of each may have reached the subject, so it is in no
    delivered total; it is what makes that total a lower bound. ``n_pulses``
    and ``pulse_ms`` are None for an event written before the payload carried
    the commanded train.
    """
    found: list[dict[str, Any]] = []
    for event in events:
        if event.get("event") != "REWARD_FAILED":
            continue
        payload = _payload(event)
        if not payload.get("uncertain"):
            continue
        pulses = payload.get("pulses") or {}
        n = pulses.get("n_pulses")
        width = pulses.get("pulse_ms")
        found.append(
            {
                "trial_index": _trial(event),
                "n_pulses": int(n) if isinstance(n, (int, float)) else None,
                "pulse_ms": int(width) if isinstance(width, (int, float)) else None,
                "inter_pulse_ms": _gap(pulses),
            }
        )
    return found


def _uncertain_tally(
    uncertain: list[dict[str, Any]], ul: Mapping[int, float] | None
) -> dict[str, Any]:
    """The commanded amount of the uncertain deliveries: the most that may
    have been delivered on top of the known total. ``volume_ul`` is null when
    any of them has no commanded train on record or an unmeasured width."""
    known = all(d["n_pulses"] is not None and d["pulse_ms"] is not None for d in uncertain)
    measured = known and bool(ul) and all(_measured(d, ul) for d in uncertain)
    return {
        "deliveries": len(uncertain),
        "pulses": sum(d["n_pulses"] for d in uncertain) if known else None,
        "open_ms": sum(d["n_pulses"] * d["pulse_ms"] for d in uncertain) if known else None,
        "volume_ul": (
            round(sum(d["n_pulses"] * (ul or {})[d["pulse_ms"]] for d in uncertain), 3)
            if measured
            else None
        ),
    }


def _unit(found: list[dict[str, Any]], ul: Mapping[int, float] | None) -> str:
    """µL when every delivery's width was measured; pulses otherwise."""
    if found and ul and all(_measured(d, ul) and d["n_pulses"] is not None for d in found):
        return UL
    return PULSES


def _amount(delivery: dict[str, Any], unit: str, ul: Mapping[int, float] | None) -> float:
    n = delivery["n_pulses"]
    if n is None:
        return math.nan
    if unit == UL:
        assert ul is not None
        return n * ul[delivery["pulse_ms"]]
    return float(n)


def juice_totals(
    events: Iterable[Mapping[str, Any]], ul: Mapping[int, float] | None = None
) -> dict[str, Any]:
    """session.json's ``reward.delivered``: what reached the valve, in total
    and by what it was paid for.

    ``volume_ul`` is null unless every delivery's width was measured
    (``unit`` says which); ``pulses`` and ``open_ms`` are always the train's
    own numbers. ``ul_per_pulse`` is the calibration the volumes used.

    The totals count only deliveries that completed. ``uncertain`` is the
    deliveries that failed after their train may have started — their count
    and commanded amount, none of it in the totals — and ``lower_bound`` is
    true when there is one: the totals are then the least the subject can
    have received, not what it received. These are commanded amounts, never
    a measurement of intake.
    """
    events = list(events)
    found, failed = deliveries(events)
    uncertain = uncertain_deliveries(events)
    unit = _unit(found, ul)

    def tally(items: list[dict[str, Any]]) -> dict[str, Any]:
        pulses = sum(d["n_pulses"] or 0 for d in items)
        open_ms = sum((d["n_pulses"] or 0) * (d["pulse_ms"] or 0) for d in items)
        volume = round(sum(_amount(d, unit, ul) for d in items), 3) if unit == UL else None
        return {
            "deliveries": len(items),
            "pulses": pulses,
            "open_ms": open_ms,
            "volume_ul": volume,
        }

    return {
        "unit": unit,
        **tally(found),
        "trials_paid": len(
            {d["trial_index"] for d in found if d["kind"] in ("outcome", "fault", "mid_trial")}
        ),
        "failed": len(failed),
        "lower_bound": bool(uncertain),
        "uncertain": _uncertain_tally(uncertain, ul),
        "by_kind": {kind: tally([d for d in found if d["kind"] == kind]) for kind in KINDS},
        "ul_per_pulse": {str(k): v for k, v in sorted((ul or {}).items())} or None,
        # Widths whose volume above rests on a calibration that does not
        # record its pulse spacing (accepted for older files; not measured
        # at these deliveries' spacing). Empty when every one was.
        "calibration_spacing_not_recorded": _spacing_not_recorded(found, ul),
    }


def juice_payload(
    events: Iterable[Mapping[str, Any]], ul: Mapping[int, float] | None = None
) -> dict[str, Any]:
    """The live monitor's ``juice`` form: per-trial amounts by kind, and the
    cumulative total over the session, in the unit ``juice_totals`` uses."""
    ledger = JuiceLedger(ul)
    ledger.update(events)
    return ledger.payload()


class JuiceLedger:
    """Incremental session accounting; only the plot needs the past trials."""

    def __init__(self, ul: Mapping[int, float] | None = None) -> None:
        # Kept as given: a MeasuredUl carries each width's spacing, which
        # decides whether a delivery's volume is measured (_measured).
        self._ul: Mapping[int, float] = ul if ul is not None else {}
        self._calibrated = bool(self._ul)
        self._counts = dict.fromkeys(KINDS, 0)
        self._pulses = 0
        self._open_ms = 0
        self._volume = 0.0
        self._paid: set[int] = set()
        self._failed: list[int] = []
        # Failed after the train may have started: in no total, and what
        # makes the totals a lower bound (uncertain_deliveries).
        self._uncertain: list[dict[str, Any]] = []
        self._last = 0
        self._per_trial: dict[int, dict[str, float]] = {}
        self._per_trial_ul: dict[int, dict[str, float]] = {}

    def update(self, events: Iterable[Mapping[str, Any]]) -> None:
        """Consume only new events, parsing each reward payload once."""
        events = list(events)
        self._last = max(self._last, max((_trial(e) for e in events), default=0))
        found, failed = deliveries(events)
        self._failed.extend(failed)
        self._uncertain.extend(uncertain_deliveries(events))
        for delivery in found:
            trial, kind = delivery["trial_index"], delivery["kind"]
            n, width = delivery["n_pulses"], delivery["pulse_ms"]
            self._counts[kind] += 1
            self._pulses += n or 0
            self._open_ms += (n or 0) * (width or 0)
            if kind in ("outcome", "fault", "mid_trial"):
                self._paid.add(trial)
            self._calibrated &= _measured(delivery, self._ul) and n is not None
            volume = (n or 0) * self._ul.get(width, 0.0)
            self._volume += volume
            self._per_trial.setdefault(trial, dict.fromkeys(KINDS, 0.0))[kind] += n or 0
            self._per_trial_ul.setdefault(trial, dict.fromkeys(KINDS, 0.0))[kind] += volume

    def payload(self) -> dict[str, Any]:
        """Render the session-wide plot (necessarily proportional to plotted trials)."""
        unit = UL if self._calibrated and any(self._counts.values()) else PULSES
        return _juice_payload(
            self._per_trial_ul if unit == UL else self._per_trial,
            self._failed,
            self._last,
            unit,
            {
                "volume_ul": round(self._volume, 3),
                "pulses": self._pulses,
                "open_ms": self._open_ms,
                "trials_paid": len(self._paid),
                "by_kind": {k: {"deliveries": n} for k, n in self._counts.items()},
                "uncertain": _uncertain_tally(self._uncertain, self._ul),
            },
        )


def _juice_payload(
    per_trial: dict[int, dict[str, float]],
    failed: list[int],
    last: int,
    unit: str,
    totals: dict[str, Any],
) -> dict[str, Any]:
    if not per_trial and not failed:
        return {"form": "empty", "message": "No juice delivered yet"}
    trials = [
        {"x": x, **{k: round(v, 3) for k, v in amounts.items()}}
        for x, amounts in sorted(per_trial.items())
    ]
    running = 0.0
    cumulative: list[list[float]] = [[max(0, (trials[0]["x"] if trials else last) - 1), 0.0]]
    for trial, amounts in sorted(per_trial.items()):
        running += sum(amounts.values())
        cumulative.append([trial, round(running, 3)])
    if last > cumulative[-1][0]:
        cumulative.append([last, round(running, 3)])
    word = UL if unit == UL else "pulses"
    # An uncertain delivery may have reached the subject in part or whole, so
    # the total is then the least that was delivered, and says so.
    uncertain = totals.get("uncertain") or {"deliveries": 0}
    at_least = "≥ " if uncertain["deliveries"] else ""
    stats = [
        {
            "label": "total (lower bound)" if uncertain["deliveries"] else "total",
            "value": at_least
            + (f"{totals['volume_ul']:,.1f} µL" if unit == UL else f"{totals['pulses']:,} pulses"),
        },
        {"label": "valve open", "value": f"{totals['open_ms'] / 1000:,.1f} s"},
        {"label": "trials paid", "value": f"{totals['trials_paid']:,}"},
    ]
    if totals["by_kind"]["fault"]["deliveries"]:
        stats.append(
            {"label": "on_fault", "value": f"{totals['by_kind']['fault']['deliveries']:,}"}
        )
    if totals["by_kind"]["manual"]["deliveries"]:
        stats.append({"label": "manual", "value": f"{totals['by_kind']['manual']['deliveries']:,}"})
    if totals["by_kind"]["calibration"]["deliveries"]:
        stats.append(
            {
                "label": "targets rewarded",
                "value": f"{totals['by_kind']['calibration']['deliveries']:,}",
            }
        )
    if failed:
        stats.append({"label": "failed", "value": f"{len(failed):,}", "status": "critical"})
    if uncertain["deliveries"]:
        if unit == UL and uncertain.get("volume_ul") is not None:
            commanded = f"{uncertain['volume_ul']:,.1f} µL commanded, amount unknown"
        elif uncertain.get("pulses") is not None:
            commanded = f"{uncertain['pulses']:,} pulses commanded, amount unknown"
        else:
            commanded = "amount unknown"
        stats.append(
            {
                "label": "uncertain",
                "value": f"{uncertain['deliveries']:,} ({commanded})",
                "status": "critical",
            }
        )
    payload: dict[str, Any] = {
        "form": "juice",
        "unit": unit,
        "x_label": "trial",
        "y_label": f"Per trial ({word})",
        "y2_label": f"Cumulative ({word})",
        "kinds": [{"key": k, "name": KIND_LABELS[k]} for k in KINDS],
        "trials": trials,
        "cumulative": cumulative,
        "failures": sorted(set(failed)),
        "total": round(running, 3),
        "stats": stats,
    }
    if unit != UL:
        payload["note"] = (
            "In pulses: this rig has no reward calibration for every pulse width delivered "
            "(Measure rig, Reward, Juice per pulse), so no volume is claimed"
        )
    return payload
