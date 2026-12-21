"""The run page's own controls: the rig and calibration editors opened from
it (for this run only, or saved), the form's resets, Simulate first and the
side panel."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import COVER, Dashboard, Page, read_yaml, wait_for
from test_e2e_sessions import choose_rig, launch, put, setup, switch


@pytest.fixture
def rig(dashboard: Dashboard) -> Iterator[Any]:
    made = dashboard.add_rig("alhazen/mac", "runpage")
    yield made
    dashboard.post("/api/machine-rigs/delete", {"id": made["id"]})


def editor(page: Page, name: str) -> None:
    page.page.click(f"main [data-act=open][data-name='{name}']")
    page.page.wait_for_selector("#u5dialog[open]")
    page.settle()
    COVER["dialogs"].add(name)


def unfold(page: Page) -> None:
    page.page.evaluate("document.querySelectorAll('main details').forEach(d => { d.open = true })")


def newest_run(experiment: Path, subject: str) -> Path:
    return sorted((experiment / "data-rehearsal").glob(f"*/sub-{subject}/ses-*/run-*/"))[-1]


def test_a_rig_setting_is_changed_for_one_run_then_saved(
    page: Page, dashboard: Dashboard, experiment: Path, rig: Any
) -> None:
    file = Path(rig["file"])
    assert read_yaml(file)["monitor"]["distance_cm"] == 45.0
    setup(page, dashboard, "simulate")
    choose_rig(page, "runpage")

    # For this run only: the config file is not touched.
    editor(page, "r4-rig")
    page.fill("monitor.distance_cm", "57")
    assert page.changed() == ["monitor.distance_cm"]
    page.done("cfg-use")
    assert read_yaml(file)["monitor"]["distance_cm"] == 45.0
    # Open again: it holds what was kept, with nothing more to save or to ask about.
    editor(page, "r4-rig")
    assert page.value("monitor.distance_cm") == "57"
    page.close_dialog(discard=False)
    assert not page.dialog_open(), "closing an editor nothing was typed in asked about changes"

    unfold(page)
    put(page, "usubject", "g01")
    put(page, "uinitials", "AB")
    put(page, "trials", "1")
    switch(page, "headless", True)
    done = dashboard.wait_run(launch(page, dashboard)["id"])
    assert done["status"] == "completed", done["log"][-1500:]
    kept = newest_run(experiment, "g01")
    ran = read_yaml(next(kept.glob("*rig.yaml")))
    assert ran["monitor"]["distance_cm"] == 57.0, ran["monitor"]
    assert read_yaml(file)["monitor"]["distance_cm"] == 45.0

    # Saved to the config: the file holds it, through a reload and a restart.
    setup(page, dashboard, "simulate")
    choose_rig(page, "runpage")
    editor(page, "r4-rig")
    page.fill("monitor.distance_cm", "60")
    page.done("cfg-update")
    assert read_yaml(file)["monitor"]["distance_cm"] == 60.0

    def shown() -> str:
        setup(page, dashboard, "simulate")
        choose_rig(page, "runpage")
        editor(page, "r4-rig")
        held = page.value("monitor.distance_cm")
        page.close_dialog()
        return held

    page.reload()
    assert shown() == "60"
    dashboard.restart()
    assert read_yaml(file)["monitor"]["distance_cm"] == 60.0
    assert shown() == "60"
    # The dashboard was down for a moment: what the page asked for meanwhile was refused.
    page.errors[:] = [e for e in page.errors if "ERR_CONNECTION_REFUSED" not in e]
    assert page.errors == [], page.errors


def test_a_calibration_preset_is_changed_for_one_run_then_saved(
    page: Page, dashboard: Dashboard, experiment: Path
) -> None:
    file = experiment / "configs" / "calibration.yaml"
    before = file.read_bytes() if file.exists() else None
    try:
        setup(page, dashboard, "simulate")
        editor(page, "r4-cal")
        page.page.click("#u5dialog [data-act=u5-chip]:text-is('Large 36 px')")
        assert page.value("target.dot_size_px") == "36"
        assert page.changed() == ["target.dot_size_px"]
        page.done("cfg-use")
        assert (file.read_bytes() if file.exists() else None) == before
        editor(page, "r4-cal")
        assert page.value("target.dot_size_px") == "36"
        page.page.click("#u5dialog [data-act=u5-chip]:text-is('Amber')")
        page.done("cfg-update")
        kept = file.read_text(encoding="utf-8")
        assert "36" in kept, kept
        page.reload()
        setup(page, dashboard, "simulate")
        editor(page, "r4-cal")
        assert page.value("target.dot_size_px") == "36"
        assert page.changed() == []
        page.close_dialog()
    finally:
        if before is None:
            file.unlink(missing_ok=True)
        else:
            file.write_bytes(before)
    assert page.errors == [], page.errors


def held(page: Page, name: str) -> str:
    return page.page.locator(f"main [name={name}]").first.input_value()


def test_reset_puts_one_choice_back_and_reset_all_the_whole_form(
    page: Page, dashboard: Dashboard
) -> None:
    setup(page, dashboard, "simulate")
    unfold(page)
    trials, seed = held(page, "trials"), held(page, "seed")
    put(page, "trials", "7")
    put(page, "seed", "4242")
    page.wait_text("Changed from the last run")
    page.page.click("main [data-act=s5-reset][data-arg=trials]")
    page.settle(300)
    assert held(page, "trials") == trials
    assert held(page, "seed") == "4242"
    # What is typed is this browser's until a run: a reload keeps it.
    page.reload()
    setup(page, dashboard, "simulate")
    unfold(page)
    assert held(page, "seed") == "4242"
    page.act("s5-resetall")
    page.settle(300)
    assert held(page, "seed") == seed
    assert "Changed from the last run" not in page.text("main")
    assert page.page.locator("main [data-act=s5-resetall]").count() == 0
    assert page.errors == [], page.errors


def test_simulate_first_runs_the_same_choices_with_a_simulated_subject(
    page: Page, dashboard: Dashboard
) -> None:
    setup(page, dashboard, "test")
    unfold(page)
    put(page, "usubject", "g02")
    put(page, "uinitials", "AB")
    put(page, "trials", "1")
    before = {r["id"] for r in dashboard.runs()}
    page.act("r4-simfirst")
    new = wait_for(
        lambda: [r for r in dashboard.runs() if r["id"] not in before], "the run to start", 30
    )[0]
    assert new["mode"] == "simulate", new
    done = dashboard.wait_run(new["id"])
    assert done["status"] == "completed", done["log"][-1500:]
    # The form is still the test session's.
    assert "mode=test" in page.page.url or held(page, "usubject") == "g02"


def test_the_side_panel_folds_and_the_fold_is_kept(page: Page, dashboard: Dashboard) -> None:
    def open_() -> bool:
        return not page.page.evaluate("document.body.classList.contains('side-folded')")

    def said() -> str:
        return page.page.get_attribute("#side-toggle", "aria-expanded") or ""

    setup(page, dashboard, "simulate")
    shown = open_()
    assert said() == str(shown).lower()
    page.act("r4-side")
    assert open_() != shown
    assert said() == str(not shown).lower()
    page.reload()
    setup(page, dashboard, "simulate")
    assert open_() != shown, "the fold was not kept"
    page.act("r4-side")
    assert open_() == shown

    # Narrow: the panel lies over the page when asked for, and that is not remembered.
    page.page.set_viewport_size({"width": 390, "height": 800})
    page.settle(400)
    assert not open_()
    page.act("r4-side")
    assert open_()
    page.act("r4-side")
    assert not open_()
    page.page.set_viewport_size({"width": 1280, "height": 900})
    page.settle(400)
    assert open_() == shown
    assert page.errors == [], page.errors
