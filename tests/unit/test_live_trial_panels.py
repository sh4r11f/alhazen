"""Task-defined response names and keyboard/log-axis presentation contracts."""

import pytest

from alhazen.live_monitor.panels import panel_payload
from alhazen.live_monitor.presentation import present
from alhazen.live_monitor.spec import LiveMonitorPanel, LiveMonitorSpec


def test_choice_labels_are_display_twins_not_data_mutations():
    panel = LiveMonitorPanel(kind="responses", title="Response", value="response_key")
    payload = panel_payload(
        panel,
        [{"response_key": "f"}, {"response_key": "j"}],
        [],
        choice_labels={"f": "Interval 1", "j": "Interval 2"},
    )
    assert {i["label"]: i["display_label"] for i in payload["items"]} == {
        "f": "Interval 1",
        "j": "Interval 2",
    }
    assert present(payload, choice_labels={"f": "Interval 1", "j": "Interval 2"}) == payload


def test_other_category_panels_do_not_use_choice_names():
    panel = LiveMonitorPanel(kind="outcomes", title="Outcomes")
    payload = panel_payload(
        panel, [{"outcome": "CORRECT"}], [], choice_labels={"CORRECT": "Wrong name"}
    )
    assert payload["items"][0]["display_label"] != "Wrong name"


def test_keyboard_defaults_leave_explicit_gaze_panel_alone():
    custom = LiveMonitorPanel(kind="scatter", title="Task spatial data", x="x", y="y")
    panels = LiveMonitorSpec(panels=(custom,)).resolved_panels(
        ("condition",), has_eye_tracker=False
    )
    assert panels[-1] == custom
    assert not any(p.kind == "vectors" for p in panels)
    assert not any(p.value == "endpoint_error_dva" for p in panels)
    assert any(p.kind == "responses" for p in panels)
    assert len(LiveMonitorSpec().resolved_panels()) > len(
        LiveMonitorSpec().resolved_panels(has_eye_tracker=False)
    )


def test_grouped_log_axis_carries_numeric_levels():
    panel = LiveMonitorPanel(
        kind="grouped_mean", title="CSF", value="sensitivity", group="frequency", x_scale="log"
    )
    data = panel_payload(panel, [{"frequency": f, "sensitivity": 2 * f} for f in [1, 2, 8]], [])
    assert data["x_scale"] == "log"
    assert [g["label"] for g in data["groups"]] == ["1", "2", "8"]
    for bad in [0, -1, "absent", "nan", "inf"]:
        data = panel_payload(panel, [{"frequency": bad, "sensitivity": 5}], [])
        assert data["form"] == "empty"
        assert "positive numeric" in data["message"]


@pytest.mark.parametrize(
    "kw",
    [
        dict(kind="responses"),
        dict(kind="grouped_mean", value="rt", group=("a", "b")),
        dict(kind="grouped_rate", group="a"),
    ],
)
def test_log_axis_refuses_non_numeric_grouping_contracts(kw):
    with pytest.raises(ValueError, match="x_scale"):
        LiveMonitorPanel(title="No categorical logs", x_scale="log", **kw)


def test_grouped_rate_value_column_uses_wilson_intervals():
    panel = LiveMonitorPanel(
        kind="grouped_rate", title="False alarms", value="false_alarm", group="cue"
    )
    rows = [{"cue": "valid", "false_alarm": v, "success": True} for v in (0, 1, True, False)]
    rows.append({"cue": "valid", "false_alarm": 0.5})
    data = panel_payload(panel, rows, [])
    assert data["groups"][0]["mean"] == 0.5 and data["groups"][0]["n"] == 4
    assert data["y_label"] == "Proportion false alarm"
    default = panel_payload(
        LiveMonitorPanel(kind="grouped_rate", title="Acc", group="cue"), rows[:4], []
    )
    assert default["groups"][0]["mean"] == 1.0
