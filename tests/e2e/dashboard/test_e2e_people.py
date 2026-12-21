"""Subjects and experimenters (General): every write seen on the page, in the
file, after a reload and after the dashboard is started again."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import Dashboard, Page

NOTES = 'left-handed, "careful"\nsecond line \u2014 caf\u00e9'


def people(dashboard: Dashboard) -> dict[str, Any]:
    return dashboard.get(f"/api/manage/people?project={dashboard.project('audit_scaffold')['id']}")


def rows(path: str) -> list[dict[str, str]]:
    """A CSV copy as a spreadsheet reads it: UTF-8 with a byte-order mark."""
    raw = Path(path).read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), (
        "the CSV copy opens in Excel only with its byte-order mark"
    )
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))


def subject(dashboard: Dashboard, code: str) -> dict[str, Any] | None:
    return next((s for s in people(dashboard)["subjects"] if s["code"] == code), None)


def experimenter(dashboard: Dashboard, name: str) -> dict[str, Any] | None:
    return next((e for e in people(dashboard)["experimenters"] if e["name"] == name), None)


@pytest.fixture
def general(page: Page, dashboard: Dashboard) -> Page:
    page.open(f"#/general?project={dashboard.project('audit_scaffold')['id']}")
    return page


def add_subject(page: Page, code: str, initials: str = "") -> None:
    page.open_dialog("subject")
    page.fill("code", code)
    if initials:
        page.fill("initials", initials)
    page.done("subject-save")


def test_a_subject_is_added_with_every_field(general: Page, dashboard: Dashboard) -> None:
    page = general
    page.open_dialog("subject")
    page.fill("code", "a01")
    page.fill("initials", "\u00c9k")
    page.fill("age", "31.5")
    page.choose("sex", "Female")
    page.fill("notes", NOTES)
    page.page.click("#u5dialog [data-act=u5-pair-add]")
    page.page.fill("#u5dialog .pairs5-row [data-part=k]", "handedness")
    page.page.fill("#u5dialog .pairs5-row [data-part=v]", "left")
    assert page.refusals() == {}
    page.done("subject-save")

    def check() -> None:
        page.wait_text("sub-a01")
        row = page.page.locator("main tr", has_text="sub-a01").inner_text()
        widths = page.page.evaluate(
            "[...document.querySelectorAll('main table')]"
            ".map(t => [...t.rows].map(r => r.cells.length))"
        )
        assert all(len(set(table)) == 1 for table in widths), f"rows and headings differ: {widths}"
        for shown in ("\u00c9K", "31.5", "Female", "handedness: left"):
            assert shown in row, row
        kept = subject(dashboard, "a01")
        assert kept is not None
        assert (kept["initials"], kept["age"], kept["sex"]) == ("\u00c9K", "31.5", "female")
        assert kept["notes"] == NOTES and kept["extra"] == [["handedness", "left"]]
        line = next(
            r for r in rows(people(dashboard)["files"]["subjects"]) if r["subject_id"] == "a01"
        )
        assert (line["initials"], line["age"], line["sex"]) == ("\u00c9K", "31.5", "female")
        assert line["notes"] == NOTES and line["handedness"] == "left"

    check()
    page.reload()
    check()
    page.forget()
    dashboard.restart()
    page.open(f"#/general?project={dashboard.project('audit_scaffold')['id']}")
    check()
    assert page.errors == []


def test_editing_a_subject_changes_only_what_was_changed(
    general: Page, dashboard: Dashboard
) -> None:
    page = general
    add_subject(page, "a02", "HD")
    page.pick("sub-a02", "Edit")
    assert page.value("code") == "a02" and page.value("initials") == "HD"
    assert page.changed() == []
    page.fill("age", "40")
    assert page.changed() == ["age"]
    page.done("subject-save")
    kept = subject(dashboard, "a02")
    assert kept and (kept["age"], kept["initials"], kept["revision"]) == ("40", "HD", 2)
    line = next(r for r in rows(people(dashboard)["files"]["subjects"]) if r["subject_id"] == "a02")
    assert line["age"] == "40" and line["initials"] == "HD"
    page.reload()
    assert "40" in page.page.locator("main tr", has_text="sub-a02").inner_text()


def test_cancel_and_escape_discard_and_ask_only_when_something_changed(
    general: Page, dashboard: Dashboard
) -> None:
    page = general
    add_subject(page, "a03", "AB")
    # Nothing changed: Escape closes, and nothing is asked.
    page.pick("sub-a03", "Edit")
    page.page.keyboard.press("Escape")
    page.page.wait_for_timeout(300)
    assert not page.leaving() and not page.dialog_open()
    # Something changed: Escape asks; Keep editing keeps the edit, Discard drops it.
    page.pick("sub-a03", "Edit")
    page.fill("initials", "ZZ")
    page.page.keyboard.press("Escape")
    page.page.wait_for_timeout(300)
    assert page.leaving()
    page.page.click("#u5leave [data-leave=stay]")
    assert page.dialog_open() and page.value("initials") == "ZZ"
    page.page.click("#u5dialog [data-act=close]")
    page.page.wait_for_timeout(300)
    assert page.leaving(), "Cancel over an edit asks, as Escape does"
    page.page.click("#u5leave [data-leave=go]")
    page.page.wait_for_timeout(300)
    assert not page.dialog_open()
    kept = subject(dashboard, "a03")
    assert kept and (kept["initials"], kept["revision"]) == ("AB", 1)
    # The dialog opened again is the saved subject, not the dropped edit.
    page.pick("sub-a03", "Edit")
    assert page.value("initials") == "AB"
    page.close_dialog()


def test_a_subject_that_cannot_be_is_refused_in_the_dialog(
    general: Page, dashboard: Dashboard
) -> None:
    page = general
    add_subject(page, "a04")
    before = len(people(dashboard)["subjects"])
    page.open_dialog("subject")
    assert page.refusals() == {}, "an untouched dialog complains about nothing"
    page.do("subject-save")
    assert page.dialog_open() and "code" in page.refusals()
    for bad, field in (("a 05", "code"), ("a-05", "code")):
        page.fill("code", bad)
        assert field in page.refusals(), bad
    page.fill("code", "a05")
    page.fill("initials", "H1")
    assert "1 to 5 letters" in page.refusals()["initials"]
    page.fill("initials", "")
    page.fill("age", "130")
    assert "age" in page.refusals()
    page.fill("age", "")
    assert page.refusals() == {}
    # A subject id that is already there: the server refuses it, in words, in the dialog.
    page.fill("code", "a04")
    page.do("subject-save")
    assert page.dialog_open()
    assert "a04" in page.dialog_text() and "already" in page.dialog_text().lower()
    assert len(people(dashboard)["subjects"]) == before
    page.close_dialog()


def test_archiving_a_subject_hides_it_and_it_comes_back(
    general: Page, dashboard: Dashboard
) -> None:
    page = general
    add_subject(page, "a06")
    page.pick("sub-a06", "Archive")
    kept = subject(dashboard, "a06")
    assert kept and kept["status"] == "archived"
    line = next(r for r in rows(people(dashboard)["files"]["subjects"]) if r["subject_id"] == "a06")
    assert line["status"] == "archived"
    page.reload()
    page.pick("sub-a06", "Restore")
    kept = subject(dashboard, "a06")
    assert kept and kept["status"] == "active"


def test_two_tabs_editing_one_subject_do_not_lose_an_edit(
    general: Page, dashboard: Dashboard, browser: object
) -> None:
    first = general
    add_subject(first, "a07", "AA")
    second = Page(browser, dashboard)
    try:
        second.open(f"#/general?project={dashboard.project('audit_scaffold')['id']}")
        first.pick("sub-a07", "Edit")
        second.pick("sub-a07", "Edit")
        first.fill("age", "20")
        first.done("subject-save")
        second.fill("initials", "BB")
        second.do("subject-save")
        kept = subject(dashboard, "a07")
        assert kept is not None
        if second.dialog_open():
            # Refused: the first edit stands, and the second tab says why.
            assert (kept["age"], kept["initials"]) == ("20", "AA")
            said = second.dialog_text().lower()
            assert "changed" in said or "reload" in said, said
        else:
            assert (kept["age"], kept["initials"]) == ("20", "BB"), (
                "one tab's save undid the other's"
            )
    finally:
        second.close()


def test_an_experimenter_is_added_edited_archived(general: Page, dashboard: Dashboard) -> None:
    page = general
    who = "Zo\u00eb Test"
    page.open_dialog("experimenter")
    page.fill("name", who)
    page.fill("initials", "ZT")
    page.fill("notes", "trains on Mondays")
    page.done("experimenter-save")

    def check(initials: str) -> None:
        page.wait_text(who)
        kept = experimenter(dashboard, who)
        assert kept and kept["initials"] == initials
        files = people(dashboard)["files"]
        for name in ("experimenters", "assigned"):
            assert any(who in r.values() for r in rows(files[name])), name

    check("ZT")
    page.menu(who, "Edit")
    page.fill("initials", "ZO")
    page.done("experimenter-save")
    check("ZO")
    page.reload()
    check("ZO")
    page.forget()
    dashboard.restart()
    page.open(f"#/general?project={dashboard.project('audit_scaffold')['id']}")
    check("ZO")
    page.menu(who, "Archive")
    kept = experimenter(dashboard, who)
    assert kept and kept["status"] == "archived"


def test_the_description_and_notes_are_kept(general: Page, dashboard: Dashboard) -> None:
    page = general
    words, notes = "D\u00e9tection \u2014 pilot", "line one\nline two"
    here = f"#/general?project={dashboard.project('audit_scaffold')['id']}"
    page.page.fill("main [name=exp-desc]", words)
    page.page.fill("main [name=exp-notes]", notes)
    page.page.click("main [data-do=meta-save]")
    page.settle()

    def check() -> None:
        project = dashboard.project("audit_scaffold")
        assert (project["meta"]["description"], project["meta"]["notes"]) == (words, notes)
        saved = json.loads((dashboard.state / "projects.json").read_text(encoding="utf-8"))
        assert [p["meta"] for p in saved if p["id"] == project["id"]] == [project["meta"]]
        assert page.page.input_value("main [name=exp-desc]") == words
        assert page.page.input_value("main [name=exp-notes]") == notes

    check()
    # Saved: leaving the page asks nothing.
    page.go("#/overview")
    assert not page.leaving()
    page.go(here)
    check()
    # Typed and not saved: leaving asks; Discard drops what was typed.
    page.page.fill("main [name=exp-notes]", "not saved")
    page.page.evaluate("location.hash = '#/overview'")
    page.page.wait_for_timeout(500)
    assert page.leaving()
    page.page.click("#u5leave [data-leave=go]")
    page.settle()
    page.go(here)
    check()
    page.forget()
    dashboard.restart()
    page.open(here)
    check()
