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
    assert 'keeps its plots, under **Ready** and "no trial yet"' in doc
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


def test_the_documented_addresses_are_the_ones_the_page_takes():
    doc = _doc()
    shell, boot = _asset("workspace_shell.js"), _asset("workspace_boot.js")
    for page in ("experiments", "rigs", "servers", "account"):
        assert f"`#/settings/{page}`" in doc
        assert f"      {page}: ['" in shell, page
    for page in ("overview", "live", "sessions", "results", "general", "data"):
        assert f"`{page}`" in doc or f"`#/{page}`" in doc, page
        assert f"'{page}'" in shell, page
    assert "`#/setup?project=<id>`" in doc
    assert "const pq = (id) => `project=${enc(id)}`;" in boot
    # The one old address still taken.
    assert "`/?view=rigs` is still taken" in doc
    assert "get('view') === 'rigs'" in boot
    old = [word for word in doc.split() if "?view=" in word and "view=rigs" not in word]
    assert old == [], old
    rigs = (ROOT / "docs/rigs.md").read_text(encoding="utf-8")
    assert "?view=" not in rigs


def test_the_documented_default_state_folder_is_the_one_the_command_uses():
    doc = _doc()
    assert "By default, state is under `~/.alhazen/dashboard/`" in doc
    assert "`~/.alhazen/live_monitor/`" not in doc
    source = (ROOT / "src/alhazen/cli/dashboard.py").read_text(encoding="utf-8")
    assert 'Path.home() / ".alhazen" / "dashboard"' in source


def test_the_wired_back_keys_are_documented_where_the_page_draws_them():
    doc = _doc()
    assert "**Open the Live monitor in a new tab**" in doc
    assert 'data-act="r4-monitor">Open the Live monitor in a new tab<' in _asset(
        "workspace_shell.js"
    )
    assert "offer *Cancel upload*" in doc
    assert "'Cancel upload'" in _asset("workspace_upload.js")


def test_what_is_read_again_when_a_tab_is_come_back_to_is_documented():
    doc = " ".join(_doc().split())
    assert "when it regains focus or becomes visible" in doc
    source = _asset("workspace_actions.js")
    assert "window.addEventListener('focus'" in source
    assert "document.addEventListener('visibilitychange'" in source
    regain = "['experiments', 'rig_configs', 'servers', 'subjects', 'sessions', 'session_rig']"
    assert f"K.REGAIN = {regain}" in source


def test_a_stale_rig_draft_is_documented_with_the_page_s_own_words():
    doc = " ".join(_doc().split())
    source = _asset("workspace_actions.js")
    assert "STALE_DRAFT = 'This config changed since your draft'" in source
    assert "*This config changed since your draft*" in doc
    for key in ("Reload", "Keep my draft"):
        assert f">{key}</button>" in source
        assert f"**{key}**" in doc
