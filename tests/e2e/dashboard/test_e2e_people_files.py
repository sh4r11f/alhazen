"""The lists as files (General): subjects and experimenters imported from a
file the operator chose, read back from the exported copy after an edit,
read back from the data folder's participants file, exported again; an
experimenter removed from the experiment and assigned back."""

from __future__ import annotations

from pathlib import Path

from dashboard_e2e import COVER, Dashboard, Page, wait_for
from test_e2e_people import experimenter, people, rows, subject


def general(page: Page, dashboard: Dashboard) -> None:
    page.open(f"#/general?project={dashboard.project('audit_scaffold')['id']}")
    page.page.wait_for_selector("[data-menu='subjects-file']")


def importer(page: Page, kind: str = "subjects") -> None:
    page.pick(f"{kind}-file", "Import from a file")
    page.page.wait_for_selector("dialog[open] input[type=file]")
    COVER["dialogs"].add("import-csv")


def preview(page: Page, file: Path) -> str:
    page.page.set_input_files("dialog[open] input[type=file]", str(file))
    page.do("csv-preview")
    page.page.wait_for_selector("dialog[open] [data-do=csv-again]")
    page.settle()
    return page.dialog_text()


def test_subjects_are_imported_from_a_chosen_file(
    page: Page, dashboard: Dashboard, tmp_path: Path
) -> None:
    engine = page.context.browser.browser_type.name[:1]
    one, two = f"i{engine}1", f"i{engine}2"
    # As a spreadsheet on Windows saves it: a byte-order mark and CRLF line ends.
    chosen = tmp_path / "Sujets \u00e0 importer.csv"
    text = f"participant_id,initials,age,sex\r\n{one},\u00c9B,31,female\r\n{two},,,\r\n"
    chosen.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    general(page, dashboard)

    # Without a file there is nothing to preview, and the dialog says so.
    importer(page)
    page.do("csv-preview")
    assert page.dialog_open() and page.page.locator("dialog[open] input[type=file]").count() == 1
    shown = preview(page, chosen)
    assert f"Add sub-{one}" in shown and f"Add sub-{two}" in shown, shown
    # Seen, not written: closing the preview changes nothing.
    assert subject(dashboard, one) is None
    page.page.click("dialog[open] [data-act=close]:text-is('Cancel')")
    assert not page.dialog_open() and subject(dashboard, one) is None

    # Choose another file… goes back to the chooser; the import is applied from the preview.
    importer(page)
    preview(page, chosen)
    page.do("csv-again")
    page.page.wait_for_selector("dialog[open] input[type=file]")
    preview(page, chosen)
    page.done("csv-apply")

    def check() -> None:
        page.wait_text(f"sub-{one}")
        kept = subject(dashboard, one)
        assert kept and (kept["initials"], kept["age"], kept["sex"]) == ("\u00c9B", "31", "female")
        assert subject(dashboard, two) is not None
        line = next(
            r for r in rows(people(dashboard)["files"]["subjects"]) if r["subject_id"] == one
        )
        assert (line["initials"], line["age"], line["sex"]) == ("\u00c9B", "31", "female")

    check()
    page.reload()
    check()

    # The same file again matches the records: nothing to apply.
    importer(page)
    shown = preview(page, chosen)
    assert "The file matches the records." in shown, shown
    assert page.page.locator("dialog[open] [data-do=csv-apply]").count() == 0
    page.close_dialog()

    # A file that is not a list of subjects is refused with the reason, in the dialog.
    wrong = tmp_path / "notes.csv"
    wrong.write_text("colour,weight\nred,3\n", encoding="utf-8")
    importer(page)
    page.page.set_input_files("dialog[open] input[type=file]", str(wrong))
    page.do("csv-preview")
    page.settle(800)
    said = page.dialog_text() + page.said()
    assert "participant_id" in said or "column" in said, said
    assert page.dialog_open()
    page.close_dialog()
    refused = "console: Failed to load resource: the server responded with a status of 400"
    assert [e for e in page.errors if not e.startswith(refused)] == [], page.errors


def test_the_exported_copy_is_read_back_after_an_edit(page: Page, dashboard: Dashboard) -> None:
    engine = page.context.browser.browser_type.name[:1]
    code = f"x{engine}1"
    general(page, dashboard)
    page.open_dialog("subject")
    page.fill("code", code)
    page.fill("initials", "AB")
    page.done("subject-save")
    copy = Path(people(dashboard)["files"]["subjects"])
    before = copy.read_bytes()
    assert f"{code},".encode() in before or code.encode() in before
    # Edited outside the dashboard, as a spreadsheet would: the initials of one subject.
    edited = "\r\n".join(
        line.replace("AB", "CD", 1) if f",{code}," in line else line
        for line in before.decode("utf-8-sig").split("\r\n")
    )
    assert edited.count("CD") == 1, edited
    copy.write_bytes(b"\xef\xbb\xbf" + edited.encode("utf-8"))

    importer(page)
    page.do("csv-copy")
    page.page.wait_for_selector("dialog[open] [data-do=csv-apply]")
    shown = page.dialog_text()
    assert f"Update sub-{code}: initials" in shown and "the exported copy" in shown, shown
    # Nothing else was edited, whatever columns the other subjects have.
    assert shown.count("Update sub-") == 1, shown
    kept = subject(dashboard, code)
    assert kept and kept["initials"] == "AB"
    page.done("csv-apply")
    wait_for(lambda: subject(dashboard, code)["initials"] == "CD", "the edit to be taken")
    page.reload()
    assert "CD" in page.page.locator("main tr", has_text=f"sub-{code}").inner_text()

    # The copies are written again when asked, the same as the records.
    copy.unlink()
    page.pick("subjects-file", "Export the CSV copies")
    wait_for(copy.exists, "the CSV copy to be written again")
    line = next(r for r in rows(str(copy)) if r["subject_id"] == code)
    assert line["initials"] == "CD"

    # The experimenters' copy, unedited, matches the records.
    page.pick("experimenters-file", "Read back the edited file")
    page.page.wait_for_selector("dialog[open] [data-do=csv-again]")
    page.settle()
    assert "The file matches the records." in page.dialog_text(), page.dialog_text()
    page.close_dialog()
    assert page.errors == [], page.errors


def test_the_data_folders_participants_file_is_read_back(
    page: Page, dashboard: Dashboard, experiment: Path
) -> None:
    engine = page.context.browser.browser_type.name[:1]
    code = f"p{engine}1"
    root = experiment / "data-rehearsal"
    root.mkdir(exist_ok=True)
    file = root / "participants.tsv"
    had = file.read_text(encoding="utf-8") if file.exists() else "participant_id\n"
    file.write_text(had.rstrip("\n") + f"\nsub-{code}\n", encoding="utf-8", newline="\n")
    general(page, dashboard)
    page.pick("subjects-file", "Read back the edited file")
    page.page.wait_for_selector("dialog[open] [data-do=readback]")
    COVER["dialogs"].add("readback")
    shown = page.dialog_text()
    assert str(file) in shown and f"sub-{code}" in shown, shown
    assert subject(dashboard, code) is None
    page.done("readback")
    wait_for(lambda: subject(dashboard, code) is not None, "the subject to be taken")
    page.wait_text(f"sub-{code}")
    assert page.errors == [], page.errors


def test_an_experimenter_is_removed_from_the_experiment_and_assigned_back(
    page: Page, dashboard: Dashboard
) -> None:
    who = f"Ana {page.context.browser.browser_type.name.title()}"
    general(page, dashboard)
    page.open_dialog("experimenter")
    page.fill("name", who)
    page.done("experimenter-save")

    def assigned() -> bool:
        """As the experiment's own copy of its experimenters says it."""
        files = people(dashboard)["files"]
        line = next(r for r in rows(files["assigned"]) if who in r.values())
        return line["assignment_status"] == "active"

    assert assigned()
    page.menu(who, "Remove from this experiment")
    wait_for(lambda: not assigned(), "the experimenter to be removed from the experiment")
    assert experimenter(dashboard, who)["status"] == "active"
    page.reload()
    page.menu(who, "Assign to this experiment")
    wait_for(assigned, "the experimenter to be assigned again")
    page.menu(who, "Archive")
    assert page.errors == [], page.errors
