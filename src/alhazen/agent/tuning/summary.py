"""An ``Evidence`` record cut down to what a review request can hold, and which kinds of
evidence a pair of records has. Pure functions.

A full record has every trial, event and key press of every run; the summary keeps, for
each session, the counts, the conditions as the experiment labels them, the answer table,
the first trial's row and events, the times between trials and each rendered trial as its
stretches of pictures. Every part says where in the record it comes from (``at``), which
is the place a reviewer cites.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from alhazen.agent.tuning import rubric
from alhazen.agent.tuning.compare import (
    CLOCKS,
    MOVING_RUN,
    _completed,
    _ends_with_key,
    _rows,
    _run,
    _trials,
    block_counts,
    intervals,
    pair_sessions,
)
from alhazen.agent.tuning.compare import summary as interval_summary
from alhazen.agent.tuning.evidence import answer_table

MAX_TEXT = 600  # of any one value copied from the record
MAX_LISTED = 40  # conditions, events or keys listed in one place


def summarise(evidence: Mapping[str, Any], *, rendered_trials: int = 12) -> dict[str, Any]:
    """The summary of one record, with at most ``rendered_trials`` rendered trials for
    each session."""
    return {
        "isolation": evidence.get("isolation"),
        "seeds": evidence.get("seeds"),
        "frame_s": evidence.get("frame_s"),
        "listing": _clip(evidence.get("listing")),
        "not_produced": _clip(evidence.get("not_produced")),
        "sessions": [
            _session(session, f"sessions/{index}", rendered_trials)
            for index, session in enumerate(evidence.get("sessions") or [])
        ],
    }


def as_lines(found: Mapping[str, Any]) -> str:
    """A summary as text, one JSON object per line: the record's own facts, then each
    part of each session, each run and each rendered trial on a line of its own."""
    lines = [{k: v for k, v in found.items() if k != "sessions"}]
    for session in found.get("sessions") or []:
        name = session["at"]
        for key, value in session.items():
            if key == "runs":
                lines += [{"session": name, "run": clock, **run} for clock, run in value.items()]
            elif key == "rendered":
                lines.append(
                    {"session": name, "rendered": {k: v for k, v in value.items() if k != "trials"}}
                )
                lines += [{"session": name, "rendered trial": trial} for trial in value["trials"]]
            elif key != "at":
                lines.append({"session": name, key: value})
    return "\n".join(json.dumps(line, ensure_ascii=False) for line in lines)


def _clip(value: Any) -> Any:
    """``value`` with every text bounded and every list bounded."""
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + " ...(cut)"
    if isinstance(value, Mapping):
        return {str(k)[:MAX_TEXT]: _clip(v) for k, v in list(value.items())[:MAX_LISTED]}
    if isinstance(value, list | tuple):
        return [_clip(v) for v in value[:MAX_LISTED]]
    return value


def _session(session: Mapping[str, Any], at: str, rendered_trials: int) -> dict[str, Any]:
    still = _run(session, "still")
    trials = list(still.get("trials") or [])
    counts: dict[str, dict[str, Any]] = {}
    for trial in _completed(session, "still"):
        key = json.dumps(trial.get("condition"), sort_keys=True)
        counts.setdefault(key, {"condition": trial.get("condition"), "completed": 0})
        counts[key]["completed"] += 1
    first = next((t for t in trials if t.get("recorded")), None)
    rendered = session.get("rendered") or {}
    shown = list(rendered.get("trials") or [])
    return {
        "at": at,
        "task": _clip(session.get("task")),
        "parameters": _clip(session.get("parameters")),
        "seed": session.get("seed"),
        "settings": {
            "at": f"{at}/settings",
            "what": "what run.py gave the session; values that are null are left out",
            "values": _clip(
                {k: v for k, v in (session.get("settings") or {}).items() if v is not None}
            ),
        },
        "runs": {
            clock: {
                "at": f"{at}/runs/{clock}",
                "outcome": _run(session, clock).get("outcome"),
                "reason": _clip(_run(session, clock).get("reason")),
                "trials built": len(_trials(session, clock)),
                "trials recorded": len(_rows(session, clock)),
                "trials completed": len(_completed(session, clock)),
                "ms between trials": {
                    measure: interval_summary(values)
                    for measure, values in intervals(_run(session, clock)).items()
                },
            }
            for clock in CLOCKS
        },
        "conditions": {
            "at": f"{at}/runs/still/trials",
            "different": len(counts),
            "completed trials of each": _clip(list(counts.values())),
        },
        "completed trials per block": block_counts(session),
        "answers": {
            "at": f"{at}/answers",
            "what": "per condition, the keys pressed in a trial and how those trials ended",
            "table": _clip(session.get("answers") or answer_table(still)),
        },
        "first recorded trial": None
        if first is None
        else {
            "at": f"{at}/runs/still/trials/{trials.index(first)}",
            "condition": _clip(first.get("condition")),
            "alhazen": _clip(first.get("alhazen")),
            "experiment": _clip(first.get("experiment")),
            "events, ms from its first event": _first_events(still, first.get("n")),
        },
        "rendered": {
            "at": f"{at}/rendered",
            "outcome": rendered.get("outcome"),
            "reason": _clip(rendered.get("reason")),
            "asked": rendered.get("asked"),
            "missing": rendered.get("missing"),
            "trials left out of this summary": max(0, len(shown) - rendered_trials),
            "trials": [
                _rendered(trial, f"{at}/rendered/trials/{index}")
                for index, trial in enumerate(shown[:rendered_trials])
            ],
        },
    }


def _first_events(run: Mapping[str, Any], n: Any) -> list[Any]:
    events = [e for e in run.get("events") or [] if e.get("n") == n]
    if not events:
        return []
    start = events[0]["t"]
    return [[_clip(e.get("name")), round((e["t"] - start) * 1000, 3)] for e in events[:MAX_LISTED]]


def _rendered(trial: Mapping[str, Any], at: str) -> dict[str, Any]:
    """One rendered trial: its pictures in order, a run of three or more pictures of one
    frame each as one moving stretch."""
    stretches: list[dict[str, Any]] = []
    moving: list[tuple[int, Mapping[str, Any]]] = []

    def close() -> None:
        if len(moving) >= MOVING_RUN:
            stretches.append(
                {
                    "pictures": [moving[0][0], moving[-1][0]],
                    "kind": "moving",
                    "frames": sum(p["frames"] for _, p in moving),
                    "ms": round(sum(p["ms"] for _, p in moving), 3),
                    "events": _marks([e for _, p in moving for e in p.get("events") or []], "name"),
                    "keys": _marks([k for _, p in moving for k in p.get("keys") or []], "key"),
                }
            )
        else:
            stretches.extend(_picture(index, picture) for index, picture in moving)
        moving.clear()

    for index, picture in enumerate(trial.get("pictures") or []):
        if picture.get("frames") == 1 and not _ends_with_key(picture):
            moving.append((index, picture))
        else:
            close()
            stretches.append(_picture(index, picture))
    close()
    return {
        "at": at,
        "condition": _clip(trial.get("condition")),
        "frames": trial.get("frames"),
        "thinned": trial.get("thinned"),
        "events before the first picture": _marks(trial.get("before") or [], "name"),
        "stretches": stretches[: 2 * MAX_LISTED],
        "stretches left out": max(0, len(stretches) - 2 * MAX_LISTED),
    }


def _picture(index: int, picture: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "pictures": [index, index],
        "kind": "key" if _ends_with_key(picture) else "fixed",
        "first_frame": picture.get("first_frame"),
        "frames": picture.get("frames"),
        "ms": picture.get("ms"),
        "events": _marks(picture.get("events") or [], "name"),
        "keys": _marks(picture.get("keys") or [], "key"),
    }


def _marks(items: Sequence[Mapping[str, Any]], name: str) -> list[Any]:
    """Events or keys as [name, frame of the trial]."""
    return [[_clip(item.get(name)), item.get("frame")] for item in items[:MAX_LISTED]]


def runs_level(candidate: Mapping[str, Any]) -> str | None:
    """The level of the rubric's "runs a full session" for a candidate's record: None when
    nothing was run for a reason that is not the candidate's (no sandbox)."""
    if not candidate.get("isolation"):
        return None
    sessions = list(candidate.get("sessions") or [])
    outcomes = [[_run(session, clock).get("outcome") for clock in CLOCKS] for session in sessions]
    if not any(still == "finished" for still, _ in outcomes):
        return rubric.NONE
    whole = all(outcome == "finished" for pair in outcomes for outcome in pair)
    left_out = (candidate.get("listing") or {}).get("left_out")
    return rubric.FULL if whole and not left_out else rubric.PARTIAL


def missing_evidence(reference: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict[str, str]:
    """The kinds of evidence (``rubric.SESSIONS``, ``TRIALS``, ``ANSWERS``, ``PICTURES``)
    this pair of records does not hold, each with the reason. ``IMAGES`` and ``FILES``
    depend on the request and are decided where it is built."""
    missing: dict[str, str] = {}
    if not candidate.get("isolation"):
        missing[rubric.SESSIONS] = "the candidate's sessions were not run: " + _why(
            candidate, "sessions"
        )
    ours, theirs = list(reference.get("sessions") or []), list(candidate.get("sessions") or [])
    pairs, _, _ = pair_sessions(ours, theirs)
    finished = [
        (i, j)
        for i, j in pairs
        if all(_run(s, "still").get("outcome") == "finished" for s in (ours[i], theirs[j]))
    ]
    if not finished:
        why = "no session finished on the still clock in both the reference and the candidate"
        for kind in (rubric.TRIALS, rubric.ANSWERS, rubric.PICTURES):
            missing[kind] = why
        return missing
    for side, sessions, index in (("reference", ours, 0), ("candidate", theirs, 1)):
        for pair in finished:
            rendered = sessions[pair[index]].get("rendered") or {}
            if rendered.get("outcome") != "rendered" and rubric.PICTURES not in missing:
                missing[rubric.PICTURES] = (
                    f"the {side}'s session {pair[index] + 1} was not rendered whole "
                    f"({rendered.get('outcome')}): {_clip(rendered.get('reason'))}"
                )
    return missing


def _why(evidence: Mapping[str, Any], part: str) -> str:
    whys = [
        str(m.get("why"))
        for m in evidence.get("not_produced") or []
        if isinstance(m, Mapping) and m.get("part") == part
    ]
    return _clip("; ".join(whys)) or "no reason was recorded"


__all__ = ["as_lines", "missing_evidence", "runs_level", "summarise"]
