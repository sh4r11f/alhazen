"""An ``Evidence`` record cut down to what a review request can hold, and which kinds of
evidence a pair of records has. Pure functions.

A full record has every trial, event and key press of every run; the summary keeps, for
each session, the counts, the answer table (each condition as the experiment labels it,
its trials, and the keys pressed in them by first key), the first trial's row and events,
the times between trials and each rendered trial as its stretches of pictures. Every part
says where in the record it comes from (``at``), which is the place a reviewer cites.

Nothing is written twice: a condition's label is given once for each session, key
sequences that start with the same key are counted together with one of them as the
example, and a stretch of pictures is a row of values under one heading (``STRETCH``).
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
# What each value of a row of the answer table is, and of one of its "pressed", in order.
ANSWER = ("condition", "trials", "completed", "pressed")
PRESSED = ("keys of one such trial", "different key sequences", "trials", "how they ended")
# What each value of a stretch of pictures is, in order.
STRETCH = ("first picture", "last picture", "kind", "first frame", "frames", "ms", "events", "keys")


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
    completed: dict[str, int] = {}
    for trial in _completed(session, "still"):
        key = json.dumps(trial.get("condition"), sort_keys=True)
        completed[key] = completed.get(key, 0) + 1
    names, answers = _answers(session.get("answers") or answer_table(still), completed)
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
        "conditions": {"at": f"{at}/runs/still/trials", "completed with": len(completed)},
        "completed trials per block": block_counts(session),
        "answers": {
            "at": f"{at}/answers",
            "what": "per condition: its trials, how many were completed, and the keys "
            "pressed in a trial by first key",
            "condition is": names,
            "a row is": list(ANSWER),
            "pressed is": list(PRESSED),
            "table": _clip(answers),
            "conditions left out of this table": max(0, len(answers) - MAX_LISTED),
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
            "a stretch is": list(STRETCH),
            "trials": [
                _rendered(trial, f"{at}/rendered/trials/{index}")
                for index, trial in enumerate(shown[:rendered_trials])
            ],
        },
    }


def _answers(
    table: Sequence[Mapping[str, Any]], completed: Mapping[str, int]
) -> tuple[list[str] | None, list[Any]]:
    """The answer table as rows of ``ANSWER``, and the names of a condition's values.
    Key sequences of a condition that start with the same key are counted together
    (``PRESSED``). When every condition has the same names they are given once and each
    condition is its values in that order; else the names are None and each is whole."""
    labelled = [c for c in (entry.get("condition") for entry in table) if isinstance(c, Mapping)]
    names: list[str] | None = None
    if labelled and len(labelled) == len(table):
        first = [str(name) for name in labelled[0]]
        if all([str(name) for name in c] == first for c in labelled):
            names = first
    out = []
    for entry in table:
        by_first: dict[Any, list[Any]] = {}
        for group in entry.get("pressed") or []:
            keys = list(group.get("keys") or [])
            merged = by_first.setdefault(keys[0] if keys else None, [keys, 0, 0, {}])
            merged[1] += 1
            merged[2] += group.get("trials") or 0
            for ending, count in (group.get("ended") or {}).items():
                merged[3][ending] = merged[3].get(ending, 0) + count
        condition = entry.get("condition")
        out.append(
            [
                list(condition.values())
                if names is not None and isinstance(condition, Mapping)
                else condition,
                entry.get("trials"),
                completed.get(json.dumps(condition, sort_keys=True), 0),
                list(by_first.values()),
            ]
        )
    return names, out


def _first_events(run: Mapping[str, Any], n: Any) -> list[Any]:
    events = [e for e in run.get("events") or [] if e.get("n") == n]
    if not events:
        return []
    start = events[0]["t"]
    return [[_clip(e.get("name")), round((e["t"] - start) * 1000, 3)] for e in events[:MAX_LISTED]]


def _rendered(trial: Mapping[str, Any], at: str) -> dict[str, Any]:
    """One rendered trial: its pictures in order, a run of three or more pictures of one
    frame each as one moving stretch."""
    stretches: list[list[Any]] = []
    moving: list[tuple[int, Mapping[str, Any]]] = []

    def close() -> None:
        if len(moving) >= MOVING_RUN:
            stretches.append(
                [
                    moving[0][0],
                    moving[-1][0],
                    "moving",
                    moving[0][1].get("first_frame"),
                    sum(p["frames"] for _, p in moving),
                    round(sum(p["ms"] for _, p in moving), 3),
                    _marks([e for _, p in moving for e in p.get("events") or []], "name"),
                    _marks([k for _, p in moving for k in p.get("keys") or []], "key"),
                ]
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


def _picture(index: int, picture: Mapping[str, Any]) -> list[Any]:
    """One picture as a stretch: the values of ``STRETCH``."""
    return [
        index,
        index,
        "key" if _ends_with_key(picture) else "fixed",
        picture.get("first_frame"),
        picture.get("frames"),
        picture.get("ms"),
        _marks(picture.get("events") or [], "name"),
        _marks(picture.get("keys") or [], "key"),
    ]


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


def answer_rows(answers: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The answer table of a summary with every value named: the reading of its rows."""
    names = answers.get("condition is")
    return [
        {
            "condition": dict(zip(names, condition, strict=True)) if names else condition,
            "trials": trials,
            "completed": completed,
            "pressed": [
                dict(zip(("keys", "sequences", "trials", "ended"), group, strict=True))
                for group in pressed
            ],
        }
        for condition, trials, completed, pressed in answers.get("table") or []
    ]


__all__ = ["answer_rows", "as_lines", "missing_evidence", "runs_level", "summarise"]
