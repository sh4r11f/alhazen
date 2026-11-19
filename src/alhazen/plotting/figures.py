"""A run's figures: one per section of its live monitor.

``section_figures`` takes the state the live monitor saved at the end of a
session (``figures/live_monitor_state.json``) and writes a figure for each
section of it (Session, Behavior, Gaze, Conditions, Reward, Eye tracker),
every panel of the section drawn from the payload the page drew
(``plotting.panels``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from alhazen.plotting import theme
from alhazen.plotting.panels import caption, draw_panel, heading_height

# Panels a row holds, and each row's height in mm.
MAX_COLUMNS = 2
ROW_HEIGHT_MM = 58.0
# A row holding a square space (landings, displacement) with its key below.
SQUARE_ROW_HEIGHT_MM = 84.0
SQUARE_FORMS = frozenset({"scatter", "vectors"})
# Sections saved by an older alhazen under another spelling.
_SECTION_NAMES = {"Behaviour": "Behavior"}
DEFAULT_SECTION = "Session"


def section_of(panel: Mapping[str, Any]) -> str:
    """The section a panel is filed under, in today's spelling."""
    name = str(panel.get("section") or DEFAULT_SECTION)
    return _SECTION_NAMES.get(name, name)


def file_stem(section: str) -> str:
    """A section's file name: ``Eye tracker`` -> ``eye_tracker``."""
    return re.sub(r"[^a-z0-9]+", "_", section.lower()).strip("_") or "figure"


def by_section(panels: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """Panels grouped by section, in the order the sections first appear."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for panel in panels:
        grouped.setdefault(section_of(panel), []).append(panel)
    return grouped


def section_figure(panels: Sequence[Mapping[str, Any]]) -> Any:
    """One figure holding a section's panels, lettered a, b, c. Call inside
    ``theme.context()``."""
    count = len(panels)
    # Four panels read better as two rows of two than as three and one.
    columns = 2 if count == 4 else min(MAX_COLUMNS, count)
    rows = math.ceil(count / columns)
    width: theme.Width = "single" if columns == 1 else "double"
    square = any((panel.get("data") or {}).get("form") in SQUARE_FORMS for panel in panels)
    row = SQUARE_ROW_HEIGHT_MM if square else ROW_HEIGHT_MM
    height = min(theme.MAX_HEIGHT_MM, rows * row)
    fig, axes = theme.figure(width, height, nrows=rows, ncols=columns, squeeze=False)
    flat = [ax for row in axes for ax in row]
    # Each panel leaves the room the fullest heading in its row needs, so
    # titles and panel letters sit on one line across the row.
    needs = [heading_height(panel.get("data")) for panel in panels]
    for index, (ax, panel) in enumerate(zip(flat, panels, strict=False)):
        start = index - index % columns
        reserve = max(needs[start : start + columns])
        pad = draw_panel(ax, str(panel.get("title") or ""), panel.get("data"), reserve=reserve)
        if count > 1:
            theme.panel_label(ax, chr(ord("a") + index), pad)
    for ax in flat[count:]:
        ax.set_axis_off()
    return fig


def _write_captions(panels: Sequence[Mapping[str, Any]], path: Path) -> Path:
    """The figure's legend, one line per panel: the numbers and caveats kept
    off the figure so it carries only what is needed to read it."""
    lines = []
    for index, panel in enumerate(panels):
        letter = f"{chr(ord('a') + index)}  " if len(panels) > 1 else ""
        said = caption(panel.get("data"))
        lines.append(f"{letter}{panel.get('title') or ''}{'. ' + said if said else ''}".rstrip())
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def section_figures(
    state: Mapping[str, Any],
    out_dir: str | Path,
    formats: Sequence[str] = theme.FORMATS,
) -> list[Path]:
    """Write one figure per section of a saved live-monitor state into
    ``out_dir`` (``session.pdf``, ``behavior.svg``, ...). Returns the paths."""
    out = Path(out_dir)
    written: list[Path] = []
    with theme.context():
        for section, panels in by_section(list(state.get("panels") or [])).items():
            fig = section_figure(panels)
            written.extend(theme.save(fig, out / file_stem(section), formats))
            written.append(_write_captions(panels, out / f"{file_stem(section)}.txt"))
    return written
