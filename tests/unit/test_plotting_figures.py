"""A run's figures: one per section of its saved live monitor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from test_plotting_panels import PAYLOADS

from alhazen.cli.main import main
from alhazen.plotting import theme
from alhazen.plotting.figures import by_section, file_stem, section_figure, section_figures


def _panel(section: str | None, title: str, form: str = "bars") -> dict:
    return {"section": section, "kind": "x", "title": title, "data": PAYLOADS[form]}


STATE = {
    "panels": [
        _panel("Session", "Performance", "line"),
        _panel("Session", "Outcomes"),
        _panel("Behaviour", "Reaction time", "histogram"),
        _panel("Gaze", "Saccade landings", "scatter"),
        _panel("Eye tracker", "Validation", "stat"),
        _panel(None, "Unfiled"),
    ]
}


def test_panels_are_grouped_by_section_in_todays_spelling():
    grouped = by_section(STATE["panels"])
    assert list(grouped) == ["Session", "Behavior", "Gaze", "Eye tracker"]
    assert [p["title"] for p in grouped["Session"]] == ["Performance", "Outcomes", "Unfiled"]
    assert file_stem("Eye tracker") == "eye_tracker"


def test_one_figure_per_section_in_each_format(tmp_path: Path):
    written = section_figures(STATE, tmp_path)
    assert sorted(p.name for p in written) == sorted(
        f"{stem}.{ext}"
        for stem in ("session", "behavior", "gaze", "eye_tracker")
        for ext in ("pdf", "svg", "png", "txt")
    )
    assert all(p.stat().st_size > 0 for p in written)
    assert "Reaction time" in (tmp_path / "behavior.svg").read_text(encoding="utf-8")
    assert "Reaction time" in (tmp_path / "behavior.txt").read_text(encoding="utf-8")
    assert section_figures({"panels": []}, tmp_path / "none") == []


@pytest.mark.parametrize(
    ("count", "grid", "width_mm"),
    [(1, (1, 1), 89), (2, (1, 2), 183), (4, (2, 2), 183), (3, (2, 2), 183), (5, (3, 2), 183)],
)
def test_a_sections_panels_are_laid_out_on_a_journal_page(count, grid, width_mm):
    with theme.context():
        fig = section_figure([_panel("S", f"p{i}") for i in range(count)])
    spec = fig.axes[0].get_gridspec()
    assert (spec.nrows, spec.ncols) == grid
    assert fig.get_size_inches()[0] * theme.MM_PER_INCH == pytest.approx(width_mm)
    letters = [t.get_text() for ax in fig.axes for t in ax.texts if len(t.get_text()) == 1]
    assert letters == ([] if count == 1 else [chr(97 + i) for i in range(count)])


def _run(tmp_path: Path, *, manifest: bool = True) -> Path:
    run = tmp_path / "run-01"
    (run / "figures").mkdir(parents=True)
    (run / "figures" / "live_monitor_state.json").write_text(json.dumps(STATE), encoding="utf-8")
    if manifest:
        (run / "manifest.yaml").write_text(
            yaml.safe_dump({"schema_version": 2, "artifacts": []}), encoding="utf-8"
        )
    return run


def test_the_cli_draws_a_past_runs_figures_and_records_them(tmp_path: Path, capsys):
    run = _run(tmp_path)
    assert main(["figures", "--run", str(run), "--format", "svg"]) == 0
    assert (run / "figures" / "gaze.svg").is_file()
    assert not (run / "figures" / "gaze.pdf").exists()
    assert "gaze.svg" in capsys.readouterr().out
    assert "figures/gaze.svg" in (run / "manifest.yaml").read_text(encoding="utf-8")


def test_the_cli_can_write_elsewhere_and_leaves_the_run_alone(tmp_path: Path):
    run = _run(tmp_path)
    before = (run / "manifest.yaml").read_text(encoding="utf-8")
    assert main(["figures", "--run", str(run), "--out", str(tmp_path / "paper")]) == 0
    assert (tmp_path / "paper" / "session.pdf").is_file()
    assert (run / "manifest.yaml").read_text(encoding="utf-8") == before
    assert sorted(p.name for p in (run / "figures").iterdir()) == ["live_monitor_state.json"]


def test_the_cli_says_when_a_run_saved_no_live_monitor(tmp_path: Path, capsys):
    assert main(["figures", "--run", str(tmp_path)]) == 1
    assert "CANNOT READ RUN" in capsys.readouterr().err


def test_a_malformed_heading_does_not_lose_the_other_panels():
    bad = {"title": "Bad", "section": "S", "data": {"form": "histogram", "stats": 1}}
    with theme.context():
        fig = section_figure([bad, _panel("S", "good")])
    assert len(fig.axes) == 2
