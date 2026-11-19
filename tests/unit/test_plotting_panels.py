"""A live-monitor payload drawn as a figure panel: every form, and bad input."""

from __future__ import annotations

import pytest

from alhazen.plotting import theme
from alhazen.plotting.panels import draw_panel

PAYLOADS = {
    "line": {
        "form": "line",
        "series": [{"name": "cumulative", "points": [[1, 0.5], [2, 0.75]], "line": True}],
        "band": {"name": "95% CI", "points": [[1, 0.2, 0.8], [2, 0.4, 0.9]]},
        "x_label": "trial",
        "y_label": "proportion correct",
        "y_domain": [0.0, 1.0],
    },
    "bars": {
        "form": "bars",
        "items": [
            {"label": "CORRECT", "display_label": "Correct", "value": 3, "share": 0.75},
            {"label": "NO_SACCADE", "value": 1, "share": 0.25},
        ],
        "total": 4,
        "value_label": "trials",
    },
    "dots": {
        "form": "dots",
        "groups": [
            {"label": "0.1", "mean": -0.2, "low": -0.4, "high": 0.0, "n": 5},
            {"label": "0.8", "mean": 0.5, "low": 0.3, "high": 0.7, "n": 5},
        ],
        "x_label": "Contrast",
        "y_label": "Signed bias (°)",
        "error_label": "Mean ± s.e.m.",
    },
    "histogram": {
        "form": "histogram",
        "bins": [{"x0": 100, "x1": 200, "count": 2}, {"x0": 200, "x1": 300, "count": 5}],
        "median": 230.0,
        "x_label": "RT (ms)",
        "y_label": "trials",
    },
    "scatter": {
        "form": "scatter",
        "series": [
            {"name": "0.1", "points": [[-10, 0.2]], "centroid": [-10, 0.2], "ramp": 0},
            {"name": "0.8", "points": [[-9.5, 1.0], [-10.2, 0.6]], "ramp": 1},
        ],
        "targets": [[-10.0, 0.0]],
        "equal_aspect": True,
        "color_label": "contrast",
        "x_label": "Endpoint x (°)",
        "y_label": "Endpoint y (°)",
    },
    "vectors": {
        "form": "vectors",
        "series": [{"name": "all", "points": [[-9, 1], [-10, 0]]}],
        "rings": [5.0, 10.0],
        "radius": 10.4,
        "x_label": "Horizontal displacement (°)",
        "y_label": "Vertical displacement (°)",
    },
    "juice": {
        "form": "juice",
        "trials": [
            {"x": 1, "outcome": 2.0, "manual": 0.0},
            {"x": 2, "outcome": 2.0, "manual": 1.0},
        ],
        "kinds": [{"key": "outcome", "name": "outcome"}, {"key": "manual", "name": "manual"}],
        "cumulative": [[1, 2.0], [2, 5.0]],
        "x_label": "Trial",
        "y_label": "Per trial (pulses)",
        "y2_label": "Cumulative (pulses)",
    },
    "stat": {"form": "stat", "value": "0.42", "unit": "°", "label": "Mean error"},
}


def _axes():
    return theme.figure("single", height_mm=55)


@pytest.mark.parametrize("form", sorted(PAYLOADS))
def test_every_form_is_drawn(form):
    with theme.context():
        fig, ax = _axes()
        draw_panel(ax, "A panel", PAYLOADS[form])
        fig.canvas.draw()
    assert ax.get_title(loc="left") == "A panel"
    drawn = ax.lines or ax.patches or ax.collections or ax.containers
    assert drawn or form == "stat"
    assert not any("could not be drawn" in text.get_text() for text in ax.texts)


def test_axis_labels_start_with_a_capital_and_trials_are_whole_numbers():
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Performance", PAYLOADS["line"])
    assert ax.get_xlabel() == "Trial" and ax.get_ylabel() == "Proportion correct"
    assert ax.get_ylim() == (0.0, 1.0)
    assert all(float(tick).is_integer() for tick in ax.get_xticks())


def test_a_signed_mean_gets_a_zero_line_and_names_its_whiskers():
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Bias", PAYLOADS["dots"])
    flat = [line for line in ax.lines if len(set(line.get_ydata())) == 1]
    assert any(line.get_ydata()[0] == 0 and line.get_color() == theme.MUTED for line in flat)
    assert any(text.get_text() == "Whiskers: Mean ± s.e.m." for text in ax.texts)
    assert [label.get_text() for label in ax.get_xticklabels()] == ["0.1\nn = 5", "0.8\nn = 5"]


def test_a_second_factor_is_drawn_as_joined_series():
    groups = [
        {"label": level, "series": sign, "mean": mean, "sem": 0.1, "n": 4}
        for sign, means in (("-1", (0.0, 0.4)), ("1", (0.1, 0.5)))
        for level, mean in zip(("0.1", "0.8"), means, strict=True)
    ]
    payload = {**PAYLOADS["dots"], "groups": groups, "series_label": "direction sign"}
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Bias by contrast", payload)
    assert [label.get_text() for label in ax.get_xticklabels()] == ["0.1", "0.8"]
    legend = ax.get_legend()
    assert legend.get_title().get_text() == "Direction sign"
    assert [t.get_text() for t in legend.get_texts()] == ["-1", "1"]
    joined = [line for line in ax.lines if len(line.get_xdata()) == 2 and line.get_marker() == "o"]
    assert [list(line.get_ydata()) for line in joined] == [[0.0, 0.4], [0.1, 0.5]]


def test_a_means_whisker_is_its_sem_when_no_interval_is_given():
    from alhazen.plotting.panels import _reach

    assert _reach({"mean": 2.0, "sem": 0.5}, 2.0, "low") == 0.5
    assert _reach({"low": 1.2, "high": 3.0}, 2.0, "low") == pytest.approx(0.8)
    assert _reach({}, 2.0, "high") == 0.0


def test_the_headline_numbers_sit_under_the_title():
    payload = {
        **PAYLOADS["histogram"],
        "stats": [{"label": "n", "value": "12"}, {"label": "median", "value": "288 ms"}],
    }
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Reaction time", payload)
    assert any(text.get_text() == "n 12   Median 288 ms" for text in ax.texts)
    assert any(text.get_text() == "Median" for text in ax.texts)


def test_landings_are_drawn_as_the_page_draws_them():
    from matplotlib.colors import to_hex

    payload = {
        **PAYLOADS["scatter"],
        "series": [*PAYLOADS["scatter"]["series"], {"name": "Other", "points": [[-9.0, 0.0]]}],
    }
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Landings", payload)
    legend = ax.get_legend()
    assert legend.get_title().get_text() == "Contrast"
    assert [t.get_text() for t in legend.get_texts()] == [
        "0.1",
        "0.8",
        "Other",
        "Mean landing",
        "Target",
    ]
    # Ordered levels step along the ramp; the folded remainder is grey.
    colours = [to_hex(c.get_facecolor()[0][:3]).upper() for c in ax.collections]
    assert colours == [theme.RAMP[0], theme.RAMP[1], theme.REFERENCE]
    assert sum(line.get_marker() == "D" for line in ax.lines) == 1
    low, high = ax.get_xlim()
    assert high - low == pytest.approx(ax.get_ylim()[1] - ax.get_ylim()[0])


def test_displacement_is_drawn_on_rings_not_boxed_axes():
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Displacement", PAYLOADS["vectors"])
    assert list(ax.get_xticks()) == [] and list(ax.get_yticks()) == []
    said = [text.get_text() for text in ax.texts]
    assert "5" in said and "10°" in said and "Origin" in said


@pytest.mark.parametrize(
    ("payload", "says"),
    [
        ({"form": "empty", "message": "No rt_ms recorded yet"}, "No rt_ms recorded in this run"),
        ({"form": "hologram"}, "No drawing for a 'hologram' panel"),
        (None, "No drawing"),
        ({"form": "dots", "groups": [{"label": "a"}]}, "could not be drawn (KeyError)"),
        ({"form": "histogram", "bins": [{"x0": "x"}]}, "could not be drawn"),
    ],
)
def test_a_panel_with_nothing_to_draw_says_so_and_never_raises(payload, says):
    with theme.context():
        fig, ax = _axes()
        draw_panel(ax, "A panel", payload)
        fig.canvas.draw()
    assert any(says in text.get_text() for text in ax.texts)
    assert ax.get_title(loc="left") == "A panel"


# -- what the page shows and a figure must not lose --------------------------


def test_raw_observations_are_all_drawn_not_only_the_last():
    payload = {
        "form": "line",
        "series": [
            {
                "name": "RT",
                "slot": 1,
                "line": False,
                "marker": True,
                "points": [[1, 3], [2, 5], [3, 4]],
            }
        ],
        "x_label": "trial",
        "y_label": "RT (ms)",
    }
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "RT", payload)
    (cloud,) = ax.collections
    assert cloud.get_offsets().tolist() == [[1, 3], [2, 5], [3, 4]]
    low, high = ax.get_ylim()
    assert low <= 3 and high >= 5


def test_a_log_axis_places_levels_by_their_log():
    from alhazen.plotting.panels import _positions

    assert _positions(["1", "10", "100"], {"x_scale": "log"}) == [0.0, 1.0, 2.0]
    assert _positions(["1", "2", "100"], {"x_scale": "log"})[1] == pytest.approx(0.30103, abs=1e-4)
    # Not numbers, not positive, or not asked for: evenly.
    assert _positions(["near", "far"], {"x_scale": "log"}) == [0.0, 1.0]
    assert _positions(["0", "2", "4"], {"x_scale": "log"}) == [0.0, 1.0, 2.0]
    assert _positions(["1", "2", "100"], {}) == [0.0, 1.0, 2.0]

    groups = [{"label": level, "mean": 1.0, "sem": 0.1, "n": 3} for level in ("1", "2", "100")]
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Set size", {**PAYLOADS["dots"], "groups": groups, "x_scale": "log"})
    ticks = list(ax.get_xticks())
    assert ticks[1] - ticks[0] < ticks[2] - ticks[1]


def test_marginal_means_name_their_factor():
    groups = [
        {"label": "near", "series": "separation", "mean": 1.0, "sem": 0.1, "n": 4},
        {"label": "far", "series": "separation", "mean": 2.0, "sem": 0.1, "n": 4},
        {"label": "near", "series": "depth", "mean": 1.5, "sem": 0.1, "n": 4},
    ]
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Bias", {**PAYLOADS["dots"], "groups": groups})
    assert [t.get_text() for t in ax.get_legend().get_texts()] == ["Separation", "Depth"]


def test_regions_are_drawn_and_kept_in_view():
    from matplotlib.patches import Circle, Rectangle

    payload = {
        **PAYLOADS["scatter"],
        "equal_aspect": False,
        "shapes": [
            {"kind": "circle", "x": 30.0, "y": 0.0, "r": 2.0},
            {"kind": "rect", "x": -10.0, "y": 0.0, "width": 2.0, "height": 1.0},
        ],
        "shapes_label": "inducers",
    }
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Landings", payload)
    assert sum(isinstance(patch, Circle) for patch in ax.patches) == 1
    assert sum(type(patch) is Rectangle for patch in ax.patches) == 1
    assert ax.get_xlim()[1] >= 32.0
    assert "Inducers" in [t.get_text() for t in ax.get_legend().get_texts()]


def test_a_panels_caveat_goes_in_its_caption_not_on_the_figure():
    from alhazen.plotting.panels import caption

    stats = [{"label": f"s{i}", "value": str(i)} for i in range(5)]
    payload = {
        **PAYLOADS["histogram"],
        "stats": stats,
        "note": "3 trials outside the axis (full range 90 to 2,400 ms)",
    }
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Reaction time", payload)
    drawn = " ".join(text.get_text() for text in ax.texts)
    assert "outside the axis" not in drawn
    assert "S2 2" in drawn and "S3 3" not in drawn  # one line, the first three
    said = caption(payload)
    assert "S4 4" in said and "3 trials outside the axis" in said


def test_failed_deliveries_are_marked():
    line = {
        "form": "line",
        "series": [{"name": "earned", "slot": 1, "step": True, "points": [[1, 0.1], [2, 0.2]]}],
        "marks": [{"x": 2, "y": 0.2, "kind": "failure"}],
        "x_label": "trial",
        "y_label": "s",
    }
    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Reward earned", line)
    crosses = [one for one in ax.lines if one.get_marker() == "x"]
    assert [list(one.get_xdata()) for one in crosses] == [[2]]
    assert "Failed delivery" in [t.get_text() for t in ax.get_legend().get_texts()]

    with theme.context():
        _, ax = _axes()
        draw_panel(ax, "Juice", {**PAYLOADS["juice"], "failures": [2]})
    dashed = [one for one in ax.lines if list(one.get_xdata()) == [2, 2]]
    assert len(dashed) == 1


def test_a_panels_baseline_stays_in_view_when_every_mean_is_on_one_side():
    groups = [{"label": level, "mean": -0.8, "sem": 0.02, "n": 2} for level in ("0.1", "0.8")]
    for baseline, shown in ((None, False), (0.0, True)):
        payload = {**PAYLOADS["dots"], "groups": groups}
        if baseline is not None:
            payload["baseline"] = baseline
        with theme.context():
            _, ax = _axes()
            draw_panel(ax, "Bias", payload)
        low, high = ax.get_ylim()
        assert bool(low < 0 < high) is shown


def test_a_finished_runs_figure_drops_the_pages_advice_and_exponents():
    from alhazen.plotting.panels import _finished, _number

    said = "No validation yet \u2014 press V while paused, or the live monitor's Validate button"
    assert _finished(said) == "No validation in this run"
    assert _finished("This task is answered by saccade") == "This task is answered by saccade"
    assert _number(1326.4) == "1,326"
    assert _number(289.3) == "289"


def test_a_figures_titles_sit_on_one_line_whatever_is_under_them():
    from alhazen.plotting.figures import section_figure

    panels = [
        {"title": "A", "section": "S", "data": {**PAYLOADS["histogram"], "note": "a caveat"}},
        {"title": "B", "section": "S", "data": {"form": "empty", "message": "nothing"}},
    ]
    with theme.context():
        fig = section_figure(panels)
        fig.canvas.draw()
        heights = [ax.title.get_window_extent().y0 for ax in fig.axes[:2]]
    assert heights[0] == pytest.approx(heights[1], abs=0.5)
