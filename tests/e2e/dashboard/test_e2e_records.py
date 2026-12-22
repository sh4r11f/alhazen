"""What a finished session leaves to read: its record (files, tables, launch
records, notes, the saved live monitor), its results set against another
session's, and the run page's panels once the run has ended."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from dashboard_e2e import COVER, Dashboard, Page, wait_for
from test_e2e_sessions import launch, put, setup, switch


def simulated(page: Page, dashboard: Dashboard, subject: str) -> str:
    setup(page, dashboard, "simulate")
    put(page, "usubject", subject)
    put(page, "uinitials", "AB")
    put(page, "trials", "1")
    switch(page, "headless", True)
    done = dashboard.wait_run(launch(page, dashboard)["id"])
    assert done["status"] == "completed", done["log"][-1500:]
    return done["id"][:8]


@pytest.fixture(scope="module")
def pair(browser: object, dashboard: Dashboard) -> list[str]:
    """Two finished simulated sessions of the scaffold, each with data."""
    page = Page(browser, dashboard)
    try:
        return [simulated(page, dashboard, name) for name in ("r01", "r02")]
    finally:
        page.close()


def folder(experiment: Path, subject: str) -> Path:
    """The newest run folder of a subject."""
    return sorted((experiment / "data-rehearsal").glob(f"*/sub-{subject}/ses-*/run-*/"))[-1]


def drawn(page: Page) -> None:
    """Everything the page asked for has arrived and is drawn: no part still says "Reading…"."""
    page.page.wait_for_function(
        "() => !document.querySelector('main p.muted[role=status]:not([hidden])')"
    )


def unfold(page: Page) -> None:
    closed = page.page.locator("main details:not([open]) > summary")
    while closed.count():
        closed.first.click()
    page.settle(200)


def read(page: Page, name: str, arg: str) -> str:
    page.page.click(f"main [data-act=open][data-name='{name}'][data-arg='{arg}']")
    page.page.wait_for_selector("dialog[open]")
    page.settle()
    COVER["dialogs"].add(name)
    return page.dialog_text()


def test_a_record_shows_each_file_as_it_is_on_disk(
    page: Page, dashboard: Dashboard, experiment: Path, pair: list[str]
) -> None:
    rid, kept = pair[0], folder(experiment, "r01")
    page.open(f"#/sessions/{rid}")
    page.wait_text("Data files")
    page.settle(1500)  # what the record reads late redraws the page once
    unfold(page)

    # A text record, read in place: the file's own words.
    params = next(kept.glob("*params.yaml"))
    shown = read(page, "text", f"{rid}|params.yaml")
    first = params.read_text(encoding="utf-8").splitlines()[0]
    assert first in shown, shown[:400]
    with page.page.expect_download() as got:
        page.page.click("dialog[open] a:text-is('Download the file')")
    assert Path(got.value.path()).read_bytes() == params.read_bytes()
    page.close_dialog()

    # A table: its header and every row.
    trials = next(kept.glob("*_trials.csv"))
    rows = list(csv.reader(io.StringIO(trials.read_text(encoding="utf-8"))))
    shown = read(page, "table", f"{rid}|trials")
    assert rows[0][0] in shown and rows[0][-1] in shown, shown[:400]
    assert page.page.locator("dialog[open] tbody tr").count() == len(rows) - 1
    page.close_dialog()

    # What the dashboard kept of the launch.
    shown = read(page, "launch-text", f"{rid}|console.log")
    assert "mode: simulate" in shown, shown[:400]
    page.close_dialog()
    shown = read(page, "launch-text", f"{rid}|launch.json")
    assert '"mode": "simulate"' in shown or "simulate" in shown, shown[:400]
    page.close_dialog()

    # The trials table, downloaded from the record and from the Sessions row.
    with page.page.expect_download() as got:
        page.page.click("main a:text-is('Download trials (CSV)')")
    assert Path(got.value.path()).read_bytes() == trials.read_bytes()
    page.open("#/sessions")
    with page.page.expect_download() as got:
        page.menu(run_name(page, rid), "Download trials (CSV)")
    assert Path(got.value.path()).read_bytes() == trials.read_bytes()
    assert page.errors == [], page.errors


def run_name(page: Page, rid: str) -> str:
    label = page.page.locator(
        f"main tr:has(a[href^='#/sessions/{rid}']) button[aria-label^='More actions for']"
    ).first.get_attribute("aria-label")
    return label.removeprefix("More actions for ")


def test_notes_are_kept_beside_the_run_and_emptied_away(
    page: Page, dashboard: Dashboard, experiment: Path, pair: list[str]
) -> None:
    rid, kept = pair[0], folder(experiment, "r01")
    notes = kept.parent / f"{kept.name}.notes.md"
    words = "Électrode déplacée; reward line re-primed.\nSecond line."
    box = f"main textarea[name='notes-{rid}']"

    page.open(f"#/sessions/{rid}")
    page.page.wait_for_selector(box)
    assert page.page.input_value(box) == "" and not notes.exists()
    # Clicked in, and the page is drawn again as a read arrives: the box keeps the keyboard.
    page.page.click(box)
    page.page.evaluate("window.K.rerender(true)")
    page.page.keyboard.type("typed as the page was drawn again")
    assert page.page.input_value(box) == "typed as the page was drawn again"
    drawn(page)
    page.page.fill(box, words)
    page.page.click(f"main [data-do=notes-save][data-arg='{rid}']")
    wait_for(notes.exists, "the notes file")
    assert notes.read_text(encoding="utf-8").strip() == words
    # No stray file is left in the run folder, which holds what its manifest lists.
    assert not list(kept.glob("*.notes.md")) and not list(kept.parent.glob("*.tmp"))

    page.reload()
    page.page.wait_for_selector(box)
    assert page.page.input_value(box).strip() == words
    dashboard.restart()
    page.open(f"#/results/{rid}")
    page.page.wait_for_selector(box)
    assert page.page.input_value(box).strip() == words
    # The page asked while the dashboard was down, and the browser says so when it likes.
    page.page.wait_for_timeout(500)
    page.errors.clear()

    # Typed and not saved: nothing changes on disk.
    page.page.fill(box, "never saved")
    page.open(f"#/sessions/{rid}")
    page.page.wait_for_selector(box)
    assert page.page.input_value(box).strip() == words
    assert notes.read_text(encoding="utf-8").strip() == words

    # Saved empty: the file goes.
    page.page.fill(box, "")
    page.page.click(f"main [data-do=notes-save][data-arg='{rid}']")
    wait_for(lambda: not notes.exists(), "the notes file to go")
    page.reload()
    page.page.wait_for_selector(box)
    assert page.page.input_value(box) == ""
    assert page.errors == [], page.errors


def test_the_saved_live_monitor_opens_in_a_tab_of_its_own(
    page: Page, dashboard: Dashboard, experiment: Path, pair: list[str]
) -> None:
    rid = pair[0]
    page.open(f"#/sessions/{rid}")
    page.page.wait_for_selector(f"main [data-do=open-page][data-arg='{rid}']")
    with page.context.expect_page() as opened:
        page.page.click(f"main [data-do=open-page][data-arg='{rid}']")
    tab = opened.value
    tab.wait_for_load_state()
    assert "/data-page/" in tab.url, tab.url
    assert tab.locator("body").inner_text().strip(), "the saved monitor is an empty page"
    tab.close()
    assert page.errors == [], page.errors


def test_two_sessions_are_set_against_each_other(
    page: Page, dashboard: Dashboard, experiment: Path, pair: list[str]
) -> None:
    a, b = pair
    page.open(f"#/results/{a}")
    page.page.wait_for_selector("main select[name=results-session]")
    assert page.page.input_value("main select[name=results-session]") == f"#/results/{a}"
    # The select goes to the other session's results.
    page.page.select_option("main select[name=results-session]", f"#/results/{b}")
    wait_for(lambda: f"#/results/{b}" in page.page.url, "the other session's results")
    page.page.select_option("main select[name=results-session]", f"#/results/{a}")
    wait_for(lambda: f"#/results/{a}" in page.page.url, "the first session's results")

    page.page.click("main [data-cmp-open]")
    page.wait_text("Choose a second session to set against session A.")
    assert page.page.locator("main [data-cmp-swap]").get_attribute("aria-disabled") == "true"
    page.page.select_option("main select[name=compare-b]", f"#/results/{a}/compare/{a}")
    page.wait_text("A and B are the same session.")
    page.page.select_option("main select[name=compare-b]", f"#/results/{a}/compare/{b}")
    wait_for(
        lambda: (
            page.page.locator("main [data-cmp-root] .cmp-note").count() == 0
            and page.text("main [data-cmp-root]").strip() != ""
        ),
        "the comparison",
    )
    words = page.text("main [data-cmp-root]")
    assert "could not" not in words.lower(), words
    chooser = page.page.locator("main [data-cmp-choose]")
    if chooser.count() > 1:
        chooser.nth(1).check()
        page.settle()
        assert chooser.nth(1).is_checked()
    page.page.click("main [data-cmp-swap]")
    wait_for(lambda: f"#/results/{b}/compare/{a}" in page.page.url, "the sessions to swap")
    page.settle()
    assert page.page.input_value("main select[name=compare-a]").endswith(f"{b}/compare/{a}")
    page.reload()
    page.page.wait_for_selector("main select[name=compare-b]")
    assert page.page.input_value("main select[name=compare-b]").endswith(f"{b}/compare/{a}")
    page.page.click("main a:text-is('Back to session A’s results')")
    wait_for(lambda: page.page.url.split("?")[0].endswith(f"#/results/{b}"), "session A's results")
    assert page.errors == [], page.errors


def test_an_ended_run_keeps_its_panels_and_tabs(
    page: Page, dashboard: Dashboard, experiment: Path, pair: list[str]
) -> None:
    rid = pair[1]
    page.open(f"#/live?run={rid}")
    page.page.wait_for_selector("main [data-act=monsec]")
    for section in ("Gaze", "Behavior", "all"):
        page.act("monsec", section, "main")
        on = page.page.locator(f"main [data-act=monsec][data-arg='{section}']")
        assert "true" in (on.get_attribute("aria-pressed"), on.get_attribute("aria-selected")), (
            on.evaluate("n => n.outerHTML")
        )
    for tab in ("media", "results", "console"):
        page.act("r4-otab", tab, "main")
        assert not page.page.locator(f"main #op-{tab}").is_hidden()
        assert f"out={tab}" in page.page.url
    assert "mode: simulate" in page.text("main #op-console")
    page.page.reload()
    page.page.wait_for_selector("main #op-console")
    assert not page.page.locator("main #op-console").is_hidden()
    assert page.errors == [], page.errors
