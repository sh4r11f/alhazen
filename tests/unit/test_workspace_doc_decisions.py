"""docs/workspace.md says what the dashboard's code does, where the two once disagreed."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).parents[2]
ASSETS = ROOT / "src/alhazen/cli/assets"


def _doc() -> str:
    return " ".join((ROOT / "docs/workspace.md").read_text(encoding="utf-8").split())


def _asset(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf-8")


def test_live_session_with_no_run_is_documented_as_the_page_draws_it():
    doc = _doc()
    assert "keeps its plots, under **Ready** and \"no trial yet\"" in doc
    assert "belong to a live run only" in doc
    # What the page draws with no report from a live run.
    assert "{line: 'no trial yet', value: '–', label: 'Trials done'}" in _asset("workspace_feed.js")


def test_the_mode_menu_is_documented_to_open_on_the_last_launchs_mode():
    doc = _doc()
    assert "opens on the mode of the experiment's last launch, else on Simulate" in doc
    assert "opens on Preview images" not in doc
    # The form's defaults: the last launch's mode when the experiment still has it.
    assert "mode: K.modes.some((m) => m.id === L.mode) ? L.mode : 'simulate'" in _asset(
        "workspace_kit.js"
    )
