"""Two saved sessions set against each other (GET /api/data/compare).

Results' Compare reads what each session's saved live monitor page holds: the
panels the session itself computed. Nothing is recomputed from trials, pooled
across the two, or written anywhere. A panel is paired with the other
session's by what it measures (its kind, columns, filter and unit), and a
value with the other's by its condition key, never by where it stands in a
list. What cannot be paired is named with its reason: a field one session
lacks, a unit that differs, a condition only one of them ran, a kind of panel
that has no values to subtract.
"""

from __future__ import annotations

import math
import re
from typing import Any

# What a comparison can subtract: a value per condition key, or one number.
# The other kinds are curves and clouds over a session's own trials (a
# histogram, a running proportion, a scatter); they have no shared key to
# pair on, and are listed as not compared.
_COMPARED = ("grouped_mean", "grouped_rate", "stat", "outcomes", "responses")
_NUMBER = re.compile(r"^[+\-−]?\d[\d,]*(\.\d+)?([eE][+\-]?\d+)?$")
# The spec fields that say what a panel measures. `title` is not one of them:
# two sessions may title the same measurement differently.
_MEANING = ("kind", "value", "group", "series", "cross", "agg", "where", "outcomes", "error")


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _parse(text: Any) -> float | None:
    """A stat panel's printed number ("1,204", "−0.31") as a number."""
    if not isinstance(text, str) or not _NUMBER.match(text.strip()):
        return None
    return float(text.strip().replace(",", "").replace("−", "-"))


def _field_id(panel: dict[str, Any]) -> str:
    """What a panel measures, as one comparable string."""
    if panel.get("kind"):
        parts = [f"{name}={panel.get(name)!r}" for name in _MEANING if panel.get(name) is not None]
        return "|".join(parts)
    # A panel a task or a live analysis made itself: only its title
    # says what it is.
    return f"extra|{panel.get('title')!r}"


def _field(panel: dict[str, Any]) -> dict[str, Any] | None:
    """One panel as a comparable field; None for a panel that is not one."""
    data = panel.get("data")
    if not isinstance(data, dict):
        return None
    if panel.get("kind") and panel["kind"] not in _COMPARED:
        return None
    form = data.get("form")
    title = str(panel.get("title") or "")
    base: dict[str, Any] = {"id": _field_id(panel), "title": title}
    if form == "empty":
        return {**base, "empty": str(data.get("message") or "No data"), "points": []}
    if form == "dots" and isinstance(data.get("groups"), list):
        points = []
        for group in data["groups"]:
            if not isinstance(group, dict) or _finite(group.get("mean")) is None:
                continue
            series = str(group.get("series") or "")
            label = str(group.get("label"))
            sem = _finite(group.get("sem"))
            mean = float(group["mean"])
            low = _finite(group.get("low"))
            high = _finite(group.get("high"))
            if low is None and high is None and sem is not None:
                low, high = mean - sem, mean + sem
            points.append(
                {
                    "key": [series, label],
                    "label": str(group.get("display_label") or label),
                    "series": str(group.get("display_series") or series),
                    "value": mean,
                    "low": low,
                    "high": high,
                    "n": group.get("n") if isinstance(group.get("n"), int) else None,
                }
            )
        return {
            **base,
            "unit": _unit(str(data.get("y_label") or "")),
            "measure": str(data.get("y_label") or title),
            "by": str(data.get("x_label") or ""),
            # What the page itself calls its conditions: the factor a series
            # stands for and the unit its levels are in, when it saved them.
            "series_by": str(data.get("display_series_label") or data.get("series_label") or ""),
            "by_unit": _axis_unit(str(data.get("x_label") or "")),
            "error": str(data.get("error_label") or ""),
            "domain": data.get("y_domain") if _domain(data.get("y_domain")) else None,
            "baseline": _finite(data.get("baseline")),
            "points": points,
        }
    if form == "bars" and isinstance(data.get("items"), list):
        # Counts depend on how long a session ran; the share of the session's
        # own total is what two sessions can be compared on.
        points = [
            {
                "key": ["", str(item.get("label"))],
                "label": str(item.get("display_label") or item.get("label")),
                "series": "",
                "value": float(item["share"]),
                "low": None,
                "high": None,
                "n": item.get("value") if isinstance(item.get("value"), int) else None,
            }
            for item in data["items"]
            if isinstance(item, dict) and _finite(item.get("share")) is not None
        ]
        return {
            **base,
            "unit": "share",
            "measure": f"share of {data.get('value_label') or 'trials'}",
            "by": "",
            "error": "",
            "domain": [0.0, 1.0],
            "baseline": None,
            "points": points,
        }
    if form == "stat":
        value = _parse(data.get("value"))
        if value is None:
            return None
        return {
            **base,
            "unit": str(data.get("unit") or ""),
            "measure": str(data.get("label") or title),
            "by": "",
            "error": "",
            "domain": None,
            "baseline": None,
            "note": str(data.get("secondary") or ""),
            "points": [
                {
                    "key": ["", ""],
                    "label": "",
                    "series": "",
                    "value": value,
                    "low": None,
                    "high": None,
                    "n": None,
                }
            ],
        }
    return None


def _domain(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(_finite(v) is not None for v in value)
        and value[0] < value[1]
    )


def _axis_unit(label: str) -> str:
    """The unit an axis label states in brackets, or none: "Coherence (%)"."""
    found = re.search(r"\(([^()]+)\)\s*$", label)
    return found.group(1).strip() if found else ""


def _unit(label: str) -> str:
    """The unit an axis label ends in: "RT (ms)" -> "ms"; a proportion has
    none written and is named as one."""
    found = re.search(r"\(([^()]+)\)\s*$", label)
    if found:
        return found[1]
    return "proportion" if label.lower().startswith("proportion") else ""


def session_fields(state: dict[str, Any]) -> dict[str, Any]:
    """What one saved monitor state offers a comparison: its comparable
    fields in the session's own panel order, and the titles of the panels
    that are not."""
    fields: list[dict[str, Any]] = []
    left_out: list[str] = []
    seen: set[str] = set()
    for panel in state.get("panels") or []:
        if not isinstance(panel, dict):
            continue
        field = _field(panel)
        if field is None or field["id"] in seen:
            # A second panel measuring the same thing would be paired with
            # the first one's partner: left out rather than guessed at.
            left_out.append(str(panel.get("title") or "Untitled panel"))
            continue
        seen.add(field["id"])
        fields.append(field)
    named = state.get("identity")
    identity: dict[str, Any] = named if isinstance(named, dict) else {}
    return {
        "task": str(identity.get("task_name") or ""),
        "trials": state.get("n_trials") if isinstance(state.get("n_trials"), int) else None,
        "fields": fields,
        "left_out": left_out,
    }


def _rows(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    """The two fields' values paired by condition key: A's order first, then
    the keys only B has."""
    in_a = {tuple(p["key"]): p for p in a["points"]}
    in_b = {tuple(p["key"]): p for p in b["points"]}
    rows = []
    for key in [*in_a, *(k for k in in_b if k not in in_a)]:
        pa, pb = in_a.get(key), in_b.get(key)
        one = pa or pb
        assert one is not None
        both = pa is not None and pb is not None
        rows.append(
            {
                "key": list(key),
                "label": one["label"],
                "series": one["series"],
                "a": _side(pa),
                "b": _side(pb),
                "diff": pb["value"] - pa["value"] if pa is not None and pb is not None else None,
                "status": "paired" if both else "only_a" if pa is not None else "only_b",
            }
        )
    return rows


def _side(point: dict[str, Any] | None) -> dict[str, Any] | None:
    if point is None:
        return None
    return {name: point[name] for name in ("value", "low", "high", "n")}


def _scale(a: dict[str, Any], b: dict[str, Any], rows: list[dict[str, Any]]) -> list[float] | None:
    """One value range for both sessions' plots, so equal heights are equal
    values: the panels' own fixed range when both state the same one, else
    the span of every value and interval of the two."""
    if a["domain"] and a["domain"] == b["domain"]:
        return [float(a["domain"][0]), float(a["domain"][1])]
    seen = [
        side[name]
        for row in rows
        for side in (row["a"], row["b"])
        if side is not None
        for name in ("value", "low", "high")
        if side[name] is not None
    ]
    for field in (a, b):
        if field["baseline"] is not None:
            seen.append(field["baseline"])
    if not seen:
        return None
    low, high = min(seen), max(seen)
    if low == high:
        pad = abs(low) * 0.1 or 1.0
        return [low - pad, high + pad]
    return [low, high]


def _pair(a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    one = a or b
    assert one is not None
    out: dict[str, Any] = {
        "id": one["id"],
        "title": one["title"],
        "title_b": b["title"]
        if a is not None and b is not None and b["title"] != a["title"]
        else "",
        "measure": one.get("measure", ""),
        "by": one.get("by", ""),
        "series_by": one.get("series_by", ""),
        "by_unit": one.get("by_unit", ""),
        "unit": one.get("unit", ""),
        "error": one.get("error", ""),
        "rows": [],
        "scale": None,
        "baseline": None,
    }
    if a is None or b is None:
        return {
            **out,
            "status": "only_b" if a is None else "only_a",
            "reason": f"Session {'A' if a is None else 'B'} saved no such panel.",
        }
    empty = [(n, f["empty"]) for n, f in (("A", a), ("B", b)) if "empty" in f]
    if empty:
        if len(empty) == 2 and empty[0][1] == empty[1][1]:
            said = f"both sessions: {empty[0][1]}"
        else:
            said = "; ".join(f"session {name}: {message}" for name, message in empty)
        return {**out, "status": "empty", "reason": f"No values to compare ({said})."}
    if a["unit"] != b["unit"] or a["measure"] != b["measure"]:
        return {
            **out,
            "status": "incompatible",
            "reason": (
                f"The sessions measure different things here: A is {_named(a)}, "
                f"B is {_named(b)}. They are not set against each other."
            ),
        }
    rows = _rows(a, b)
    paired = sum(row["status"] == "paired" for row in rows)
    if not rows:
        return {**out, "status": "empty", "reason": "Neither session has a value here."}
    out["rows"] = rows
    out["scale"] = _scale(a, b, rows)
    out["baseline"] = a["baseline"] if a["baseline"] == b["baseline"] else None
    out["error"] = a["error"] if a["error"] == b["error"] else ""
    out["notes"] = [n for n in (a.get("note"), b.get("note")) if n] if "note" in a else []
    if not paired:
        return {
            **out,
            "status": "no_overlap",
            "reason": "The sessions share no condition here; each one's values stand alone.",
        }
    partial = paired < len(rows)
    return {
        **out,
        "status": "partial" if partial else "paired",
        "reason": (
            f"{paired} of {len(rows)} conditions are in both sessions; "
            "the others have one value and no difference."
            if partial
            else ""
        ),
    }


def _named(field: dict[str, Any]) -> str:
    unit = f" in {field['unit']}" if field["unit"] else " with no unit"
    return f"{field['measure'] or field['title']}{unit}"


def compare(a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    """Session B against session A, from their saved monitor states (None: a
    session that saved no readable monitor page).

    ``status``: ``ok`` (fields follow), ``missing`` (a session has no saved
    panels) or ``different_tasks`` (nothing is paired across tasks)."""
    sides = {"a": a, "b": b}
    lacking = [name.upper() for name, state in sides.items() if state is None]
    if lacking:
        which = " and ".join(lacking)
        return {
            "status": "missing",
            "reason": (
                f"Session {which} saved no live monitor page this release can read "
                "(an older or interrupted session), so there are no saved panels to "
                "compare. Each session's own Results still show its trials."
            ),
            "fields": [],
        }
    assert a is not None and b is not None
    fa, fb = session_fields(a), session_fields(b)
    about = {
        "a": {"task": fa["task"], "trials": fa["trials"], "left_out": fa["left_out"]},
        "b": {"task": fb["task"], "trials": fb["trials"], "left_out": fb["left_out"]},
    }
    if fa["task"] != fb["task"]:
        return {
            "status": "different_tasks",
            "reason": (
                f"Session A ran {fa['task'] or 'an unnamed task'} and session B "
                f"{fb['task'] or 'an unnamed task'}. Panels of different tasks are not paired."
            ),
            "fields": [],
            **about,
        }
    in_b = {field["id"]: field for field in fb["fields"]}
    in_a = {field["id"] for field in fa["fields"]}
    fields = [_pair(field, in_b.get(field["id"])) for field in fa["fields"]]
    fields += [_pair(None, field) for field in fb["fields"] if field["id"] not in in_a]
    return {"status": "ok", "reason": "", "fields": fields, **about}
