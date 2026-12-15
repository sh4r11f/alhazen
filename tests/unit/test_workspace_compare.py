"""Results' Compare (cli/workspace_compare.py): two sessions' saved panels
paired by what they measure and by condition key, with what cannot be paired
named. Synthetic trials only, through the monitor's own panel builders."""

from __future__ import annotations

import copy
import json

import pytest

from alhazen.cli.workspace_compare import compare, session_fields
from alhazen.live_monitor.runtime import live_monitor_state
from alhazen.live_monitor.spec import LiveMonitorPanel, LiveMonitorSpec

SPEC = LiveMonitorSpec(
    panels=[
        LiveMonitorPanel(kind="outcomes", title="Outcomes"),
        LiveMonitorPanel(kind="histogram", title="Reaction time", value="rt_ms"),
        LiveMonitorPanel(
            kind="grouped_mean", title="Bias by coherence", value="bias", group="coherence"
        ),
        LiveMonitorPanel(kind="grouped_rate", title="Correct by side", group="side"),
        LiveMonitorPanel(kind="stat", title="Median RT", value="rt_ms", agg="median"),
    ]
)


def trials(levels, *, bias=0.0, n=4):
    rows = []
    for level in levels:
        for i in range(n):
            rows.append(
                {
                    "trial_index": len(rows) + 1,
                    "completed": True,
                    "success": i % 2 == 0,
                    "outcome": "CORRECT" if i % 2 == 0 else "WRONG",
                    "rt_ms": 300.0 + 10 * i + 100 * bias,
                    "coherence": level,
                    "side": "left" if i < n / 2 else "right",
                    "bias": bias + level / 100 + 0.01 * i,
                }
            )
    return rows


def state(rows, *, task="demo-task", spec=SPEC):
    built = live_monitor_state(
        revision=1,
        status="complete",
        identity={"task_name": task, "subject": "S01", "session": 1, "run": 1},
        trials=rows,
        events=[],
        spec=spec,
    )
    return json.loads(json.dumps(built))


def field(result, title):
    return next(f for f in result["fields"] if f["title"] == title)


def test_values_pair_by_condition_key_not_by_position():
    a = state(trials([5, 10, 20]))
    b = state(trials([20, 10, 5], bias=0.5))
    # B's groups in another order than A's, as a saved file may hold them.
    panel = next(p for p in b["panels"] if p["title"] == "Bias by coherence")
    panel["data"]["groups"].reverse()
    bias = field(compare(a, b), "Bias by coherence")
    assert bias["status"] == "paired" and bias["reason"] == ""
    assert [row["label"] for row in bias["rows"]] == ["5", "10", "20"]
    for row in bias["rows"]:
        assert row["diff"] == pytest.approx(0.5)
        assert row["diff"] == row["b"]["value"] - row["a"]["value"]


def test_a_condition_only_one_session_ran_has_no_difference():
    result = compare(state(trials([5, 10, 20])), state(trials([10, 20, 40])))
    bias = field(result, "Bias by coherence")
    assert bias["status"] == "partial" and "2 of 4" in bias["reason"]
    rows = {row["label"]: row for row in bias["rows"]}
    assert rows["5"]["status"] == "only_a" and rows["5"]["b"] is None and rows["5"]["diff"] is None
    assert rows["40"]["status"] == "only_b" and rows["40"]["a"] is None
    assert rows["40"]["diff"] is None
    assert rows["10"]["diff"] == pytest.approx(0.0)


def test_sessions_with_no_shared_condition_are_not_subtracted():
    bias = field(compare(state(trials([5])), state(trials([40]))), "Bias by coherence")
    assert bias["status"] == "no_overlap"
    assert all(row["diff"] is None for row in bias["rows"])


def test_both_sessions_share_one_scale():
    result = compare(state(trials([5, 10])), state(trials([5, 10], bias=3.0)))
    bias = field(result, "Bias by coherence")
    values = [
        side[name]
        for row in bias["rows"]
        for side in (row["a"], row["b"])
        for name in ("value", "low", "high")
        if side[name] is not None
    ]
    assert bias["scale"] == [min(values), max(values)]
    # A proportion keeps the 0 to 1 range its panels state.
    assert field(result, "Correct by side")["scale"] == [0.0, 1.0]
    assert field(result, "Correct by side")["unit"] == "proportion"


def test_a_single_number_and_category_shares_are_compared():
    result = compare(state(trials([5])), state(trials([5], bias=1.0)))
    rt = field(result, "Median RT")
    assert rt["unit"] == "ms" and rt["rows"][0]["diff"] == pytest.approx(100.0)
    outcomes = field(result, "Outcomes")
    assert outcomes["unit"] == "share"
    assert {row["key"][1] for row in outcomes["rows"]} == {"CORRECT", "WRONG"}
    assert all(row["diff"] == pytest.approx(0.0) for row in outcomes["rows"])


def test_curves_over_a_sessions_own_trials_are_named_as_not_compared():
    result = compare(state(trials([5])), state(trials([5])))
    assert "Reaction time" in result["a"]["left_out"]
    assert all(f["title"] != "Reaction time" for f in result["fields"])


def test_a_different_unit_is_incompatible_not_subtracted():
    a, b = state(trials([5])), state(trials([5]))
    next(p for p in b["panels"] if p["title"] == "Median RT")["data"]["unit"] = "s"
    rt = field(compare(a, b), "Median RT")
    assert rt["status"] == "incompatible" and rt["rows"] == []
    assert "in ms" in rt["reason"] and "in s" in rt["reason"]


def test_a_panel_one_session_lacks_is_reported():
    short = LiveMonitorSpec(panels=[SPEC.panels[0]])
    result = compare(state(trials([5])), state(trials([5]), spec=short))
    bias = field(result, "Bias by coherence")
    assert bias["status"] == "only_a" and "Session B" in bias["reason"] and bias["rows"] == []


def test_an_empty_panel_says_which_session_is_empty():
    result = compare(state(trials([5])), state([]))
    bias = field(result, "Bias by coherence")
    assert bias["status"] == "empty" and "session B" in bias["reason"]


def test_different_tasks_are_not_paired():
    result = compare(state(trials([5])), state(trials([5]), task="other-task"))
    assert result["status"] == "different_tasks" and result["fields"] == []
    assert "demo-task" in result["reason"] and "other-task" in result["reason"]


def test_a_session_without_a_saved_monitor_is_missing():
    result = compare(state(trials([5])), None)
    assert result["status"] == "missing" and "Session B" in result["reason"]
    assert compare(None, None)["reason"].startswith("Session A and B")


def test_an_older_states_panels_without_a_kind_pair_by_title():
    """A panel with no spec fields (an extra panel, an older file): only its
    title and form say what it is."""
    a, b = state(trials([5, 10])), state(trials([5, 10], bias=1.0))
    for one in (a, b):
        for panel in one["panels"]:
            for name in ("kind", "value", "group"):
                panel.pop(name, None)
    bias = field(compare(a, b), "Bias by coherence")
    assert bias["status"] == "paired" and len(bias["rows"]) == 2


def test_comparing_changes_neither_state():
    a, b = state(trials([5, 10])), state(trials([10, 20]))
    before = copy.deepcopy((a, b))
    compare(a, b)
    assert (a, b) == before


def test_two_panels_measuring_the_same_thing_are_not_guessed_between():
    twice = LiveMonitorSpec(panels=[SPEC.panels[4], SPEC.panels[4].model_copy()])
    fields = session_fields(state(trials([5]), spec=twice))
    assert [f["title"] for f in fields["fields"]].count("Median RT") == 1
    assert "Median RT" in fields["left_out"]


def test_a_condition_carries_the_pages_own_names_and_still_pairs_by_key():
    spec = LiveMonitorSpec(
        panels=[
            LiveMonitorPanel(
                kind="grouped_mean",
                title="Bias by coherence",
                value="bias",
                group="coherence",
                series="side",
            )
        ]
    )
    a, b = (state(trials([5, 10], bias=x), spec=spec) for x in (0.0, 0.5))
    for saved in (a, b):
        data = next(p for p in saved["panels"] if p["title"] == "Bias by coherence")["data"]
        data["x_label"] = "Coherence (%)"
        data["display_series_label"] = "Side"
        for group in data["groups"]:
            group["display_series"] = group["series"].title()
    bias = field(compare(a, b), "Bias by coherence")
    assert bias["series_by"] == "Side" and bias["by_unit"] == "%"
    assert {row["series"] for row in bias["rows"]} == {"Left", "Right"}
    assert {row["key"][0] for row in bias["rows"]} == {"left", "right"}
    assert all(row["status"] == "paired" for row in bias["rows"])
    # A page that names nothing leaves the raw key and no unit.
    plain = field(compare(state(trials([5])), state(trials([5]))), "Bias by coherence")
    assert plain["by_unit"] == "" and plain["rows"][0]["label"] == plain["rows"][0]["key"][1]
