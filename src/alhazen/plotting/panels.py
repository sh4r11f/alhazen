"""One live-monitor panel, drawn as a publication figure.

The live monitor computes every mark in Python (``live_monitor/panels.py``)
and hands the page a finished payload: bins, points, means with their
intervals. This module draws that same payload with matplotlib, so the figure
saved for a paper and the chart the experimenter watched are the same
numbers, never a second analysis of the data.

``draw_panel`` never raises for a payload's content. A form it does not know,
or one whose fields are not what they should be, is drawn as a short note in
the panel's place: a figure with a hole in it is worth more than no figures.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from alhazen.plotting import theme


def draw_panel(ax: Any, title: str, data: Mapping[str, Any] | None, *, reserve: int = 0) -> float:
    """Draw one panel's payload onto ``ax`` under ``title``.

    ``reserve`` is how many lines to leave under the title for headline
    numbers and a caveat, whether or not this panel has them: a figure passes
    the most any of its panels needs, so the titles of a row sit on one line.
    Returns how far above the axis the title sits, in pt.
    """
    form = (data or {}).get("form")
    renderer = _RENDERERS.get(str(form))
    pad = TITLE_PAD_PT + LEADING_PT * reserve
    if not data or renderer is None:
        ax.set_title(str(title), pad=pad)
        _note(ax, _finished(str((data or {}).get("message") or f"No drawing for a '{form}' panel")))
        return pad
    try:
        renderer(ax, data)
        return _heading(ax, str(title), data, reserve)
    except Exception as problem:  # a malformed payload must not lose the other panels
        ax.clear()
        ax.set_title(str(title), pad=pad)
        _note(ax, f"This panel could not be drawn ({type(problem).__name__})")
        return pad


# The title's distance above the axis, and the leading of each line under it.
TITLE_PAD_PT = 5.5
LEADING_PT = theme.SMALL_PT + 1.5


# A figure carries its title and one line of headline numbers. Everything
# else a panel has to say (further numbers, what was left off the axis or
# assumed) goes in the figure's caption file: see ``caption``.
HEADLINE_STATS = 3


def _stats(data: Mapping[str, Any]) -> list[str]:
    return [
        f"{_stat_label(stat.get('label', ''))} {stat.get('value', '')}".strip()
        for stat in data.get("stats") or []
        if isinstance(stat, Mapping)
    ]


def _heading_lines(data: Mapping[str, Any] | None) -> list[str]:
    """What goes under the title: the panel's first few headline numbers, as
    the page shows them (``n 12   Median error 1.54°``)."""
    if not data or str(data.get("form")) not in _RENDERERS:
        return []
    stats = _stats(data)
    return ["   ".join(stats[:HEADLINE_STATS])] if stats else []


def caption(data: Mapping[str, Any] | None) -> str:
    """A panel's caption: all its headline numbers, then its caveat. What a
    figure legend would say and the figure itself does not."""
    if not data:
        return ""
    try:
        parts = ["; ".join(_stats(data))] if data.get("stats") else []
        if data.get("form") == "empty" and data.get("message"):
            parts.append(_finished(str(data["message"])))
        if data.get("note"):
            parts.append(_sentence(data["note"]))
        return ". ".join(part.rstrip(".") for part in parts if part)
    except Exception:
        return ""


def heading_height(data: Mapping[str, Any] | None) -> int:
    """How many lines a panel needs under its title; none for a payload too
    malformed to say, which ``draw_panel`` then reports in the panel's place."""
    try:
        return len(_heading_lines(data))
    except Exception:
        return 0


def _heading(ax: Any, title: str, data: Mapping[str, Any], reserve: int = 0) -> float:
    """The title, and under it the headline numbers and the caveat."""
    from matplotlib.transforms import ScaledTranslation

    lines = _heading_lines(data)
    room = max(reserve, len(lines))
    pad = TITLE_PAD_PT + LEADING_PT * room
    ax.set_title(title, pad=pad)
    if lines:
        # Hung from the title, not stood on the axis: a panel with fewer
        # lines than its neighbour still reads title, then numbers.
        lift = ScaledTranslation(0, (pad - 1.5) / 72, ax.figure.dpi_scale_trans)
        ax.text(
            0.0,
            1.0,
            "\n".join(lines),
            transform=ax.transAxes + lift,
            ha="left",
            va="top",
            fontsize=theme.SMALL_PT,
            color=theme.SECONDARY,
            linespacing=1.3,
        )
    return pad


def _finished(message: str) -> str:
    """An empty panel's message as a finished run should say it: the page's
    advice on what to press next is dropped, and "yet" is over."""
    said = message.split(" \u2014 ")[0].strip()
    return said[: -len(" yet")] + " in this run" if said.endswith(" yet") else said


def _number(value: Any) -> str:
    """A value as a label: thousands grouped, never an exponent."""
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:.3g}"


def _stat_label(label: object) -> str:
    """``n`` stays lower case, as a count is written; other labels start
    with a capital."""
    text = str(label).strip()
    return text if text == "n" else _sentence(text)


def _note(ax: Any, message: str) -> None:
    """A panel with nothing to plot says why, in its place."""
    ax.set_axis_off()
    ax.text(
        0.5,
        0.5,
        message,
        transform=ax.transAxes,
        ha="center",
        va="center",
        color=theme.REFERENCE,
        fontsize=theme.FONT_PT,
        wrap=True,
    )


def _labels(ax: Any, data: Mapping[str, Any]) -> None:
    if data.get("x_label"):
        ax.set_xlabel(_sentence(data["x_label"]))
        if str(data["x_label"]).strip().lower() == "trial":
            _trial_axis(ax)
    if data.get("y_label"):
        ax.set_ylabel(_sentence(data["y_label"]))
    domain = data.get("y_domain")
    if isinstance(domain, Sequence) and len(domain) == 2:
        ax.set_ylim(float(domain[0]), float(domain[1]))


def _sentence(label: object) -> str:
    """An axis label starts with a capital, whoever wrote it."""
    text = str(label).strip()
    return text[:1].upper() + text[1:]


def _trial_axis(ax: Any) -> None:
    """Trials are counted: whole-number ticks, and room around a lone one."""
    from matplotlib.ticker import MaxNLocator

    ax.xaxis.set_major_locator(MaxNLocator(integer=True, min_n_ticks=1))
    low, high = ax.get_xlim()
    if high - low < 2:
        middle = (low + high) / 2
        ax.set_xlim(middle - 1.5, middle + 1.5)


def _name(entry: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = entry.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _colour(index: int) -> str:
    return theme.CYCLE[index % len(theme.CYCLE)]


def _series_colour(entry: Mapping[str, Any], index: int) -> str:
    """A series' colour, chosen as the live monitor's page chooses it: its
    step on the ramp when it is an ordered level, else its slot's hue."""
    step = entry.get("ramp")
    if isinstance(step, int):
        return theme.RAMP[min(len(theme.RAMP) - 1, max(0, step))]
    slot = entry.get("slot")
    return _colour(slot - 1 if isinstance(slot, int) and slot > 0 else index)


def _legend(ax: Any, handles: Sequence[Any], title: object = None) -> None:
    """The key, in a row under the axes as on the page: never over the data."""
    if not handles:
        return
    ax.legend(
        handles=list(handles),
        title=_sentence(title) if title else None,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.2),
        ncols=min(len(handles), 4),
        columnspacing=1.2,
        handletextpad=0.4,
    )


def _key(shape: str, colour: str, name: str) -> Any:
    """One legend entry: a ``dot``, ``diamond``, ``ring``, ``line`` or ``box``."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    if shape == "box":
        return Patch(facecolor=colour, alpha=0.18, linewidth=0, label=name)
    if shape == "line":
        return Line2D([], [], color=colour, linewidth=theme.DATA_LINE_PT, label=name)
    marker = {"dot": "o", "diamond": "D", "ring": "o"}[shape]
    return Line2D(
        [],
        [],
        linestyle="none",
        marker=marker,
        markersize=theme.MARKER_PT + (1.5 if shape == "ring" else 0.5),
        markerfacecolor="none" if shape == "ring" else colour,
        markeredgecolor=theme.INK if shape != "dot" else "none",
        markeredgewidth=theme.AXIS_LINE_PT,
        label=name,
    )


def _line(ax: Any, data: Mapping[str, Any]) -> None:
    keys = []
    series = list(data.get("series") or [])
    for index, entry in enumerate(series):
        points = entry.get("points") or []
        if not points:
            continue
        colour = _series_colour(entry, index)
        x, y = zip(*[(p[0], p[1]) for p in points], strict=True)
        if not entry.get("line", True) or entry.get("marker"):
            # Raw observations: every one is a mark, joined or not.
            ax.scatter(x, y, s=theme.MARKER_PT**2, color=colour, linewidths=0, zorder=2)
        if not entry.get("line", True):
            keys.append(_key("dot", colour, _name(entry, "display_name", "name")))
            continue
        if entry.get("step"):
            ax.step(x, y, where="post", color=colour)
        else:
            ax.plot(x, y, color=colour)
        # The last value is the one read off a running tally: mark and name it.
        ax.plot(
            [x[-1]],
            [y[-1]],
            marker="o",
            color=colour,
            markersize=theme.MARKER_PT - 0.5,
            clip_on=False,
            zorder=3,
        )
        ax.annotate(
            _number(y[-1]),
            xy=(x[-1], y[-1]),
            xytext=(3, 0),
            textcoords="offset points",
            va="center",
            fontsize=theme.SMALL_PT,
        )
        keys.append(_key("line", colour, _name(entry, "display_name", "name")))
    band = data.get("band")
    if isinstance(band, Mapping) and band.get("points"):
        colour = _series_colour(band, 0)
        x, low, high = zip(*[(p[0], p[1], p[2]) for p in band["points"]], strict=True)
        ax.fill_between(x, low, high, color=colour, alpha=0.14, linewidth=0, zorder=0.6)
        keys.append(_key("box", colour, _name(band, "display_name", "name") or "95% CI"))
    marks = [m for m in data.get("marks") or [] if isinstance(m, Mapping)]
    if marks:
        # A delivery that failed: a cross where it should have paid.
        ax.plot(
            [m["x"] for m in marks],
            [m["y"] for m in marks],
            linestyle="none",
            marker="x",
            markersize=theme.MARKER_PT + 1.5,
            markeredgewidth=1.0,
            color=theme.BAD,
            zorder=3,
        )
        keys.append(_failure_key())
    _labels(ax, data)
    ax.margins(x=0.08)
    if len(keys) > 1:
        _legend(ax, keys)


def _failure_key() -> Any:
    from matplotlib.lines import Line2D

    return Line2D(
        [],
        [],
        linestyle="none",
        marker="x",
        markersize=theme.MARKER_PT + 1.5,
        markeredgewidth=1.0,
        color=theme.BAD,
        label="Failed delivery",
    )


def _positions(labels: Sequence[str], data: Mapping[str, Any]) -> list[float]:
    """Where each level sits along the axis: evenly, or, on a ``log`` axis
    whose levels are distinct positive numbers, by the log of its value."""
    even = [float(index) for index in range(len(labels))]
    if data.get("x_scale") != "log" or len(labels) < 2:
        return even
    try:
        values = [float(str(label).replace("\u2212", "-").replace(",", "")) for label in labels]
    except ValueError:
        return even
    if any(not math.isfinite(v) or v <= 0 for v in values) or len(set(values)) != len(values):
        return even
    logs = [math.log10(v) for v in values]
    low, high = min(logs), max(logs)
    return [(v - low) / (high - low) * (len(labels) - 1) for v in logs]


def _bars(ax: Any, data: Mapping[str, Any]) -> None:
    items = list(data.get("items") or [])
    names = [_name(item, "display_label", "label") for item in items]
    values = [float(item.get("value", 0)) for item in items]
    positions = list(range(len(items)))
    # Horizontal, largest on top: category names are read, not tilted.
    ax.barh(positions, values, color=theme.PALETTE["blue"], height=0.55)
    ax.set_yticks(positions, names)
    # At least five rows' worth of room, so two categories are not two slabs.
    ax.set_ylim(max(len(items), 5) - 0.5, -0.5)
    total = float(data.get("total") or sum(values) or 1.0)
    for position, value in zip(positions, values, strict=True):
        ax.annotate(
            f"{value:g} ({value / total:.0%})",
            xy=(value, position),
            xytext=(3, 0),
            textcoords="offset points",
            va="center",
            fontsize=theme.SMALL_PT,
        )
    ax.set_xlabel(_sentence(data.get("value_label") or "Count"))
    ax.set_xlim(0, max(values, default=1.0) * 1.3 or 1.0)
    ax.tick_params(axis="y", length=0)


def _baseline(ax: Any, data: Mapping[str, Any]) -> None:
    """Rule the panel's reference value and keep it in view; without one,
    rule zero when the axis spans it."""
    baseline = data.get("baseline")
    low, high = ax.get_ylim()
    if isinstance(baseline, (int, float)) and math.isfinite(baseline):
        if not low < baseline < high:
            pad = 0.05 * (max(high, baseline) - min(low, baseline))
            ax.set_ylim(min(low, baseline - pad), max(high, baseline + pad))
        theme.zero_line(ax, value=float(baseline))
        low, high = ax.get_ylim()
        if baseline == 0:
            return
    if low < 0 < high:
        theme.zero_line(ax)


def _dots_by_series(ax: Any, data: Mapping[str, Any]) -> None:
    """An interaction plot: one position per level on the axis, and at each
    a mark per series, the marks of a series joined across the axis."""
    groups = list(data.get("groups") or [])
    levels = list(dict.fromkeys(_name(g, "display_label", "label") for g in groups))
    said = [str(level) for level in data.get("levels") or []]
    if said:
        shown = {_name(g, "display_label", "label"): str(g.get("label")) for g in groups}
        levels.sort(key=lambda name: said.index(shown[name]) if shown[name] in said else len(said))
    names = list(dict.fromkeys(_name(g, "display_series", "series") for g in groups))
    at = _positions(levels, data)
    gaps = [b - a for a, b in zip(sorted(at), sorted(at)[1:], strict=False)]
    dodge = min(0.12, min(gaps, default=1.0) / (len(names) + 1))
    spread = dodge * (len(names) - 1)
    keys = []
    for index, name in enumerate(names):
        mine = [g for g in groups if _name(g, "display_series", "series") == name]
        nudge = -spread / 2 + dodge * index
        xs = [at[levels.index(_name(g, "display_label", "label"))] + nudge for g in mine]
        means = [float(g["mean"]) for g in mine]
        reach = [
            [_reach(g, m, "low") for g, m in zip(mine, means, strict=True)],
            [_reach(g, m, "high") for g, m in zip(mine, means, strict=True)],
        ]
        colour = _colour(index)
        ax.errorbar(
            xs,
            means,
            yerr=reach,
            fmt="o-",
            color=colour,
            markersize=theme.MARKER_PT + 1,
            ecolor=colour,
            elinewidth=theme.DATA_LINE_PT,
            capsize=2.0,
        )
        keys.append(_key("line", colour, name))
    ax.set_xticks(at, levels)
    ax.set_xlim(-0.6, len(levels) - 0.4)
    _labels(ax, data)
    _baseline(ax, data)
    _legend(ax, keys, data.get("display_series_label") or data.get("series_label"))


def _dots(ax: Any, data: Mapping[str, Any]) -> None:
    if data.get("series_label"):
        _dots_by_series(ax, data)
        return
    groups = list(data.get("groups") or [])
    means = [float(group["mean"]) for group in groups]
    # A rate carries its interval's two ends; a mean carries its s.e.m.
    lows = [_reach(g, m, "low") for g, m in zip(groups, means, strict=True)]
    highs = [_reach(g, m, "high") for g, m in zip(groups, means, strict=True)]
    names = [_name(group, "display_label", "label") for group in groups]
    positions = _positions(names, data)
    gaps = [b - a for a, b in zip(sorted(positions), sorted(positions)[1:], strict=False)]
    blue = theme.PALETTE["blue"]
    # Several factors side by side (marginal means): each factor has its own
    # colour and a key, or two factors sharing a level name cannot be told apart.
    factors = list(dict.fromkeys(_name(g, "display_series", "series") for g in groups))
    by_factor = len(factors) > 1
    colours = [_colour(factors.index(_name(g, "display_series", "series"))) for g in groups]
    if data.get("style") == "bars":
        # A proportion or a magnitude grows from zero: a bar, with its
        # interval as a capped whisker in ink.
        ax.bar(
            positions,
            means,
            color=colours if by_factor else blue,
            width=0.5 * min(1.0, min(gaps, default=1.0)),
        )
        ax.errorbar(
            positions,
            means,
            yerr=[lows, highs],
            fmt="none",
            ecolor=theme.INK,
            elinewidth=theme.AXIS_LINE_PT * 1.4,
            capsize=2.0,
            capthick=theme.AXIS_LINE_PT * 1.4,
        )
    else:
        # A signed mean has no baseline to grow from: a dot and a whisker.
        for index in range(len(groups)):
            colour = colours[index] if by_factor else blue
            ax.errorbar(
                positions[index : index + 1],
                means[index : index + 1],
                yerr=[lows[index : index + 1], highs[index : index + 1]],
                fmt="o",
                color=colour,
                markersize=theme.MARKER_PT + 1,
                ecolor=colour,
                elinewidth=theme.DATA_LINE_PT,
                capsize=2.0,
            )
    if by_factor:
        _legend(ax, [_key("dot", _colour(i), _sentence(f)) for i, f in enumerate(factors)])
    labels = []
    for group in groups:
        name = _name(group, "display_label", "label")
        labels.append(f"{name}\nn = {group['n']}" if group.get("n") is not None else name)
    ax.set_xticks(positions, labels)
    ax.set_xlim(-0.6, len(groups) - 0.4)
    _labels(ax, data)
    _baseline(ax, data)
    if data.get("error_label"):
        ax.annotate(
            f"Whiskers: {data['error_label']}",
            xy=(1.0, 1.0),
            xycoords="axes fraction",
            xytext=(0, 2),
            textcoords="offset points",
            ha="right",
            va="bottom",
            fontsize=theme.SMALL_PT,
            color=theme.SECONDARY,
        )


def _reach(group: Mapping[str, Any], mean: float, end: str) -> float:
    """How far a group's whisker reaches from its mean, towards ``end``."""
    if group.get(end) is not None:
        return max(0.0, abs(float(group[end]) - mean))
    sem = group.get("sem")
    return float(sem) if isinstance(sem, (int, float)) and math.isfinite(sem) else 0.0


def _histogram(ax: Any, data: Mapping[str, Any]) -> None:
    bins = list(data.get("bins") or [])
    lefts = [float(b["x0"]) for b in bins]
    widths = [float(b["x1"]) - float(b["x0"]) for b in bins]
    counts = [float(b["count"]) for b in bins]
    # A hairline of paper between bars, so neighbours read as separate bins.
    ax.bar(
        lefts,
        counts,
        width=widths,
        align="edge",
        color=theme.PALETTE["blue"],
        edgecolor="white",
        linewidth=0.4,
    )
    median = data.get("median")
    inside = (
        isinstance(median, (int, float))
        and math.isfinite(median)
        and bool(bins)
        and lefts[0] <= median <= lefts[-1] + widths[-1]
    )
    if inside:
        ax.axvline(median, color=theme.INK, linewidth=theme.AXIS_LINE_PT)
        unit = _unit_of(data.get("x_label"))
        valued = f"Median {_number(median)}{' ' + unit if unit and unit != '°' else unit}"
        # The value is said once: in the headline when it is there.
        headline = " ".join(_heading_lines(data)).lower()
        ax.annotate(
            "Median" if "median" in headline else valued,
            xy=(median, 1.0),
            xycoords=("data", "axes fraction"),
            xytext=(2, -1),
            textcoords="offset points",
            ha="left",
            va="top",
            fontsize=theme.SMALL_PT,
        )
    _labels(ax, data)
    ax.set_ylim(bottom=0)


def _unit_of(label: object) -> str:
    """The unit an axis label ends with: ``RT (ms)`` -> ``ms``."""
    text = str(label or "")
    if text.endswith(")") and "(" in text:
        return text[text.rindex("(") + 1 : -1]
    return ""


def _square(ax: Any) -> None:
    """A space where a degree across is a degree up, in a square frame."""
    ax.set_box_aspect(1)
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    half = max(x1 - x0, y1 - y0) / 2
    ax.set_xlim((x0 + x1) / 2 - half, (x0 + x1) / 2 + half)
    ax.set_ylim((y0 + y1) / 2 - half, (y0 + y1) / 2 + half)


def _cloud(ax: Any, series: Sequence[Mapping[str, Any]]) -> list[Any]:
    """Every series' points, and a legend entry for each."""
    keys = []
    ordered = any("ramp" in entry for entry in series)
    for index, entry in enumerate(series):
        # Levels folded into "Other" have no step on the ramp: grey, as on
        # the page, so they are not read as one more level.
        folded = ordered and "ramp" not in entry
        colour = theme.REFERENCE if folded else _series_colour(entry, index)
        x, y = zip(*[(p[0], p[1]) for p in entry["points"]], strict=True)
        ax.scatter(x, y, s=(theme.MARKER_PT + 0.5) ** 2, color=colour, linewidths=0, zorder=2)
        keys.append(_key("dot", colour, _name(entry, "display_name", "name") or "Landing"))
    return keys


def _regions(
    ax: Any, shapes: Sequence[Mapping[str, Any]], series: Sequence[Mapping[str, Any]]
) -> None:
    """Outlines the landings are judged against (inducers, windows), each in
    the colour of the series that showed it, or grey when several did. They
    count towards the axis limits: a region off the cloud is still drawn."""
    from matplotlib.patches import Circle, Rectangle

    ordered = any("ramp" in entry for entry in series)
    for shape in shapes:
        colour = theme.REFERENCE
        for index, entry in enumerate(series):
            if shape.get("series") is not None and entry.get("name") == shape.get("series"):
                folded = ordered and "ramp" not in entry
                colour = theme.REFERENCE if folded else _series_colour(entry, index)
        x, y = float(shape["x"]), float(shape["y"])
        style: dict[str, Any] = {
            "fill": False,
            "edgecolor": colour,
            "linewidth": theme.AXIS_LINE_PT * 1.4,
        }
        if shape.get("kind") == "circle":
            half_w = half_h = float(shape["r"])
            ax.add_patch(Circle((x, y), half_w, zorder=1.5, **style))
        else:
            half_w, half_h = float(shape["width"]) / 2, float(shape["height"]) / 2
            ax.add_patch(
                Rectangle((x - half_w, y - half_h), 2 * half_w, 2 * half_h, zorder=1.5, **style)
            )
        ax.update_datalim([(x - half_w, y - half_h), (x + half_w, y + half_h)])
    if shapes:
        ax.autoscale_view()


def _scatter(ax: Any, data: Mapping[str, Any]) -> None:
    series = [entry for entry in data.get("series") or [] if entry.get("points")]
    targets = [t for t in data.get("targets") or [] if isinstance(t, Sequence) and len(t) == 2]
    shapes = [shape for shape in data.get("shapes") or [] if isinstance(shape, Mapping)]
    _regions(ax, shapes, series)
    keys = _cloud(ax, series)
    # The target: a ring with a cross at its centre, over the points.
    for x, y in targets:
        ax.plot(
            [x],
            [y],
            marker="o",
            markersize=theme.MARKER_PT * 2.4,
            markerfacecolor="none",
            markeredgecolor=theme.SECONDARY,
            markeredgewidth=theme.AXIS_LINE_PT * 1.6,
            zorder=3,
        )
        ax.plot([x], [y], marker="+", markersize=theme.MARKER_PT, color=theme.SECONDARY, zorder=3)
    # Each level's mean landing: a diamond in its colour, edged in ink.
    means = False
    for index, entry in enumerate(series):
        centroid = entry.get("centroid")
        if not (isinstance(centroid, Sequence) and len(centroid) == 2):
            continue
        means = True
        ax.plot(
            [centroid[0]],
            [centroid[1]],
            marker="D",
            markersize=theme.MARKER_PT + 1.5,
            markerfacecolor=_series_colour(entry, index),
            markeredgecolor=theme.INK,
            markeredgewidth=theme.AXIS_LINE_PT * 1.4,
            zorder=4,
        )
    ax.margins(0.12)
    if data.get("equal_aspect"):
        _square(ax)
    low, high = ax.get_xlim()
    if low < 0 < high:
        theme.zero_line(ax, axis="x")
    low, high = ax.get_ylim()
    if low < 0 < high:
        theme.zero_line(ax, axis="y")
    _labels(ax, data)
    if means:
        keys.append(_key("diamond", theme.SECONDARY, "Mean landing"))
    if targets:
        keys.append(_key("ring", theme.SECONDARY, "Target"))
    if shapes:
        from matplotlib.patches import Patch

        keys.append(
            Patch(
                facecolor="none",
                edgecolor=theme.REFERENCE,
                linewidth=theme.AXIS_LINE_PT * 1.4,
                label=_sentence(data.get("shapes_label") or "Regions"),
            )
        )
    _legend(ax, keys, data.get("display_color_label") or data.get("color_label"))


def _vectors(ax: Any, data: Mapping[str, Any]) -> None:
    from matplotlib.patches import Circle

    series = [entry for entry in data.get("series") or [] if entry.get("points")]
    reach = float(data.get("radius") or 1.0)
    rings = [float(ring) for ring in data.get("rings") or []]
    unit = _unit_of(data.get("x_label"))
    # Rings of equal amplitude and a cross through fixation, in place of a
    # boxed pair of axes: the eye moved outward from one point.
    for index, ring in enumerate(rings):
        ax.add_patch(
            Circle((0, 0), ring, fill=False, edgecolor=theme.MUTED, linewidth=theme.AXIS_LINE_PT)
        )
        ax.annotate(
            f"{ring:g}{unit if index == len(rings) - 1 else ''}",
            xy=(0, ring),
            xytext=(2, 1.5),
            textcoords="offset points",
            fontsize=theme.SMALL_PT,
            color=theme.SECONDARY,
        )
    for xs, ys in (((-reach, reach), (0, 0)), ((0, 0), (-reach, reach))):
        ax.plot(xs, ys, color=theme.MUTED, linewidth=theme.AXIS_LINE_PT, zorder=0.5)
    # A faint ray from fixation to each landing, so direction is seen at once.
    for index, entry in enumerate(series):
        colour = _series_colour(entry, index)
        for x, y in ((p[0], p[1]) for p in entry["points"]):
            ax.plot([0, x], [0, y], color=colour, alpha=0.22, linewidth=theme.AXIS_LINE_PT)
    keys = _cloud(ax, series)
    ax.plot([0], [0], marker="+", markersize=theme.MARKER_PT + 2, color=theme.SECONDARY, zorder=3)
    ax.annotate(
        _sentence(data.get("origin_label") or "Origin"),
        xy=(0, 0),
        xytext=(4, -7),
        textcoords="offset points",
        fontsize=theme.SMALL_PT,
        color=theme.SECONDARY,
    )
    ax.set_xlim(-reach * 1.04, reach * 1.04)
    ax.set_ylim(-reach * 1.04, reach * 1.04)
    ax.set_box_aspect(1)
    for side in ("left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.set_xticks([])
    ax.set_yticks([])
    _labels(ax, data)
    _legend(ax, keys, data.get("display_color_label") or data.get("color_label"))


def _juice(ax: Any, data: Mapping[str, Any]) -> None:
    trials = list(data.get("trials") or [])
    kinds = list(data.get("kinds") or [])
    xs = [float(t["x"]) for t in trials]
    bottoms = [0.0] * len(trials)
    keys = []
    for index, kind in enumerate(kinds):
        heights = [float(t.get(kind["key"], 0.0) or 0.0) for t in trials]
        if not any(heights):
            continue
        ax.bar(xs, heights, bottom=bottoms, width=0.7, color=_colour(index))
        bottoms = [b + h for b, h in zip(bottoms, heights, strict=True)]
        keys.append(_key("box", _colour(index), _sentence(kind["name"])))
        keys[-1].set_alpha(1.0)
    _labels(ax, data)
    ax.set_ylim(bottom=0)
    cumulative = data.get("cumulative") or []
    if cumulative:
        twin = ax.twinx()
        twin.spines["right"].set_visible(True)
        x, total = zip(*[(p[0], p[1]) for p in cumulative], strict=True)
        twin.step(x, total, where="post", color=theme.INK, linewidth=theme.DATA_LINE_PT)
        twin.set_ylabel(_sentence(data.get("y2_label") or "Cumulative"))
        twin.set_ylim(bottom=0)
        keys.append(_key("line", theme.INK, "Cumulative"))
    failures = [float(trial) for trial in data.get("failures") or []]
    for trial in failures:
        # A delivery that failed: a dashed line at its trial.
        ax.axvline(
            trial, color=theme.BAD, linewidth=theme.AXIS_LINE_PT * 1.4, linestyle=(0, (3, 2))
        )
    if failures:
        keys.append(_failure_key())
    _legend(ax, keys)


def _stat(ax: Any, data: Mapping[str, Any]) -> None:
    ax.set_axis_off()
    value = f"{data.get('value', '')} {data.get('unit') or ''}".strip()
    ax.text(0.5, 0.58, value, transform=ax.transAxes, ha="center", va="center", fontsize=14)
    caption = " · ".join(str(data[k]) for k in ("label", "secondary") if data.get(k))
    ax.text(
        0.5,
        0.3,
        caption,
        transform=ax.transAxes,
        ha="center",
        va="center",
        fontsize=theme.FONT_PT,
        color=theme.REFERENCE,
    )


_RENDERERS = {
    "line": _line,
    "bars": _bars,
    "dots": _dots,
    "histogram": _histogram,
    "scatter": _scatter,
    "vectors": _vectors,
    "juice": _juice,
    "stat": _stat,
}
