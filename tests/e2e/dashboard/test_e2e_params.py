"""Task parameters (Configure a run, Settings beside Task parameters): every
kind of field, and each of the dialog's ways out, checked on the page, in the
file, after a reload and after the dashboard is started again."""

from __future__ import annotations

import contextlib
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from dashboard_e2e import Dashboard, Page, Refused, read_yaml, scaffold

TASK = """\
# The task's own parameters.
fix_size_dva: 0.3
fix_window_dva: 2.0
acquire_timeout: {ms: 2000}
hold_duration: {ms: 500}
iti: {ms: 500}
paradigm:
  kind: sequence
  n_per_condition: 10
"""


@pytest.fixture
def task_file(experiment: Path) -> Iterator[Path]:
    """configs/task.yaml as the scaffold wrote it, before and after each test."""
    path = experiment / "configs" / "task.yaml"
    path.write_text(TASK, encoding="utf-8", newline="\n")
    yield path
    path.write_text(TASK, encoding="utf-8", newline="\n")


@pytest.fixture
def editor(page: Page, dashboard: Dashboard, task_file: Path) -> Page:
    page.open(f"#/setup?project={dashboard.project('audit_scaffold')['id']}")
    page.open_dialog("r4-params")
    page.wait_text("Trials per condition", "#u5dialog")
    return page


def reopen(page: Page) -> None:
    page.open_dialog("r4-params")
    page.wait_text("Trials per condition", "#u5dialog")


def shown(page: Page) -> list[str]:
    """The fields the dialog shows now."""
    return list(
        page.page.evaluate(
            "[...document.querySelectorAll('#u5dialog [data-fld]')]"
            ".filter(n => n.offsetParent).map(n => n.dataset.fld)"
        )
    )


def test_every_kind_of_field_marks_its_change_and_resets(editor: Page, task_file: Path) -> None:
    page = editor
    assert page.changed() == []
    assert page.page.is_disabled("#u5dialog [data-act=u5-resetall]")

    page.fill("fix_size_dva", "0.45")  # a number with a unit
    page.fill("paradigm.n_per_condition", "7")  # a whole number, nested
    page.page.click("#u5dialog [data-fld='paradigm.shuffle'] input")  # a switch
    page.fill("paradigm.item_keys", "level")  # a list
    page.page.click("#u5dialog [data-fld='paradigm.retry'] input[value=random_later]")  # a choice
    page.fill("iti", "750")  # a duration
    page.settle()
    assert sorted(page.changed()) == [
        "fix_size_dva",
        "iti",
        "paradigm.item_keys",
        "paradigm.n_per_condition",
        "paradigm.retry",
        "paradigm.shuffle",
    ]
    assert page.refusals() == {}

    # A value typed back to the saved one is no change.
    page.fill("iti", "500")
    page.fill("fix_size_dva", "0.3")
    page.settle()
    assert "iti" not in page.changed() and "fix_size_dva" not in page.changed()

    # One field's own Reset.
    page.page.click("#u5dialog [data-fld='paradigm.n_per_condition'] [data-act=u5-reset]")
    page.settle()
    assert page.value("paradigm.n_per_condition") == "10"
    assert "paradigm.n_per_condition" not in page.changed()

    page.page.click("#u5dialog [data-act=u5-resetall]")
    page.settle()
    assert page.changed() == []
    assert page.page.is_checked("#u5dialog [data-fld='paradigm.shuffle'] input")
    assert page.value("paradigm.item_keys") == ""
    # Nothing was saved by any of it.
    assert task_file.read_text(encoding="utf-8") == TASK
    page.close_dialog()
    assert not page.leaving()


def test_a_method_shows_its_own_settings_and_says_what_it_needs(
    editor: Page, task_file: Path
) -> None:
    page = editor
    assert "paradigm.n_per_condition" in shown(page)
    assert "paradigm.staircase.start" not in shown(page)
    page.choose("paradigm.kind", "Up-down staircase")
    assert "paradigm.staircase.start" in shown(page)
    assert "paradigm.n_per_condition" not in shown(page)
    assert "paradigm.quest.intensities" not in shown(page)
    page.do("cfg-update")
    said = page.refusals()
    assert said["paradigm.staircase.start"] == "Starting value is required."
    assert said["paradigm.staircase.parameter"] == "Parameter it changes is required."
    assert page.dialog_open()
    assert task_file.read_text(encoding="utf-8") == TASK

    page.choose("paradigm.kind", "QUEST+")
    assert "paradigm.quest.intensities" in shown(page)
    page.choose("paradigm.kind", "Fixed sequence")
    assert page.refusals() == {}


def test_update_config_is_in_the_file_and_stays(
    editor: Page, dashboard: Dashboard, task_file: Path
) -> None:
    page = editor
    page.fill("fix_size_dva", "0.45")
    page.fill("paradigm.n_per_condition", "7")
    page.page.click("#u5dialog [data-fld='paradigm.shuffle'] input")
    page.fill("paradigm.item_keys", "level")
    page.fill("paradigm.min_item_distance", "1")
    page.fill("iti", "750")
    page.page.click("#u5dialog [data-fld='hold_duration'] input[data-part=u][value=frames]")
    page.fill("hold_duration", "30")
    page.done("cfg-update")

    want = {
        "fix_size_dva": 0.45,
        "fix_window_dva": 2,
        "acquire_timeout": {"ms": 2000},
        "hold_duration": {"frames": 30},
        "iti": {"ms": 750},
        "paradigm": {
            "kind": "sequence",
            "n_per_condition": 7,
            "shuffle": False,
            "item_keys": "level",
            "min_item_distance": 1,
        },
    }
    assert read_yaml(task_file) == want

    def check() -> None:
        reopen(page)
        assert page.changed() == []
        assert page.value("fix_size_dva") == "0.45"
        assert page.value("paradigm.n_per_condition") == "7"
        assert not page.page.is_checked("#u5dialog [data-fld='paradigm.shuffle'] input")
        assert page.value("paradigm.item_keys") == "level"
        assert page.value("iti") == "750"
        assert page.value("hold_duration") == "30"
        assert page.page.is_checked("#u5dialog [data-fld='hold_duration'] input[value=frames]")
        page.close_dialog()
        assert not page.leaving()

    check()
    page.reload()
    check()
    dashboard.restart()
    page.open(f"#/setup?project={dashboard.project('audit_scaffold')['id']}")
    check()
    assert read_yaml(task_file) == want


def test_a_value_out_of_range_is_refused_at_the_field(editor: Page, task_file: Path) -> None:
    page = editor
    page.fill("paradigm.n_per_condition", "0")
    page.settle()
    assert page.refusals() == {
        "paradigm.n_per_condition": "Trials per condition must be 1 or more."
    }
    page.fill("paradigm.n_per_condition", "4")
    page.settle()
    assert page.refusals() == {}
    assert task_file.read_text(encoding="utf-8") == TASK


def test_a_save_the_task_refuses_says_which_setting_and_writes_nothing(
    editor: Page, task_file: Path
) -> None:
    page = editor
    page.fill("paradigm.n_per_condition", "")
    page.do("cfg-update")
    page.wait_text("1 setting is missing or invalid", "#u5dialog")
    banner = page.page.inner_text("#u5dialog .derr")
    head = banner.split("Show the full error")[0]
    assert "Trials per condition: not a whole number" in head
    assert "Traceback" not in head and "model_validate" not in head
    assert task_file.read_text(encoding="utf-8") == TASK
    # The dialog and what was typed are still there to be put right.
    page.fill("paradigm.n_per_condition", "6")
    page.done("cfg-update")
    assert read_yaml(task_file)["paradigm"]["n_per_condition"] == 6


def test_use_for_this_run_changes_the_run_and_not_the_file(
    editor: Page, dashboard: Dashboard, task_file: Path
) -> None:
    page = editor
    page.fill("paradigm.n_per_condition", "3")
    page.done("cfg-use")
    assert task_file.read_text(encoding="utf-8") == TASK
    page.wait_text("changed for this run")
    reopen(page)
    assert page.value("paradigm.n_per_condition") == "3"
    assert page.changed() == ["paradigm.n_per_condition"]
    page.page.click("#u5dialog [data-act=u5-resetall]")
    page.done("cfg-use")
    assert "changed for this run" not in page.text()
    assert task_file.read_text(encoding="utf-8") == TASK


def test_save_as_new_keeps_a_named_copy_beside_the_task(
    editor: Page, dashboard: Dashboard, experiment: Path, task_file: Path
) -> None:
    page = editor
    page.fill("fix_window_dva", "3.5")
    page.page.click("#u5dialog button:has-text('Save as new')")
    page.settle(600)
    page.page.fill("[name=saveas-name]:visible", "wide window")
    page.page.click("[data-do=cfg-saveas]:visible")
    kept = experiment / "configs" / "task-presets"
    try:
        # The copy is selected, and the dialog goes on with it.
        page.wait_text("Task parameters “wide window”", "#u5dialog")
        presets = sorted(kept.glob("task-*/preset-*.yaml"))
        assert len(presets) == 1, presets
        assert read_yaml(presets[0])["fix_window_dva"] == 3.5
        assert task_file.read_text(encoding="utf-8") == TASK
        assert page.changed() == []
        page.close_dialog()
        assert not page.leaving()
        labels = [s["label"] for s in dashboard.project("audit_scaffold")["parameter_sets"]]
        assert "wide window" in labels, labels
        page.wait_text("wide window")
        page.reload()
        page.wait_text("wide window")
        # The same name a second time is refused, and nothing is overwritten.
        reopen(page)
        page.page.click("#u5dialog button:has-text('Save as new')")
        page.settle(600)
        page.page.fill("[name=saveas-name]:visible", "Wide Window")
        page.page.click("[data-do=cfg-saveas]:visible")
        page.wait_text("already exists", "body")
        assert len(list(kept.glob("task-*/preset-*.yaml"))) == 1
        page.close_dialog()
    finally:
        shutil.rmtree(kept, ignore_errors=True)


def test_closing_with_a_change_asks_and_cancel_discards(editor: Page, task_file: Path) -> None:
    page = editor
    page.close_dialog()
    assert not page.dialog_open(), "nothing was changed, so nothing is asked"
    reopen(page)
    page.fill("fix_size_dva", "0.9")
    page.page.keyboard.press("Escape")
    page.settle()
    assert page.leaving(), "a change was about to be lost without a word"
    page.page.click("#u5leave [data-leave=stay]")
    page.settle()
    assert page.dialog_open() and page.value("fix_size_dva") == "0.9"
    page.close_dialog(discard=True)
    assert not page.dialog_open()
    assert task_file.read_text(encoding="utf-8") == TASK
    reopen(page)
    assert page.value("fix_size_dva") == "0.3"
    page.close_dialog()


def test_the_text_view_is_the_same_settings(editor: Page, task_file: Path) -> None:
    page = editor
    page.fill("iti", "750")
    page.act("u5-view", "text", "#u5dialog")
    text = page.page.input_value("#u5dialog textarea[name=config-text]")
    assert "iti:\n  ms: 750\n" in text and "frames" not in text
    page.page.fill("#u5dialog textarea[name=config-text]", text.replace("ms: 750", "ms: 800"))
    page.page.dispatch_event("#u5dialog textarea[name=config-text]", "change")
    page.act("u5-view", "fields", "#u5dialog")
    assert page.value("iti") == "800"
    page.done("cfg-update")
    assert read_yaml(task_file)["iti"] == {"ms": 800}


def test_a_file_changed_underneath_is_not_overwritten(
    editor: Page, dashboard: Dashboard, task_file: Path
) -> None:
    """Two tabs, or an editor beside the dashboard: the second save is refused."""
    page = editor
    page.fill("fix_size_dva", "0.5")
    other = TASK.replace("fix_window_dva: 2.0", "fix_window_dva: 4.0")
    task_file.write_text(other, encoding="utf-8", newline="\n")
    page.do("cfg-update")
    page.settle(1500)
    assert page.dialog_open(), "a save went over a file that had changed on disk"
    assert task_file.read_text(encoding="utf-8") == other
    page.close_dialog()


def test_a_file_with_windows_line_ends_opens_and_saves(editor: Page, task_file: Path) -> None:
    page = editor
    page.close_dialog()
    task_file.write_bytes(TASK.replace("\n", "\r\n").encode("utf-8"))
    page.reload()
    reopen(page)
    assert page.value("paradigm.n_per_condition") == "10"
    assert page.changed() == []
    page.fill("paradigm.n_per_condition", "12")
    page.done("cfg-update")
    assert read_yaml(task_file)["paradigm"]["n_per_condition"] == 12


@pytest.fixture(scope="module")
def no_file(home: Path, dashboard: Dashboard) -> Iterator[Path]:
    """An experiment with no configs/task*.yaml: its task names its own
    default file elsewhere, with a setting that has no default in the code."""
    # One per browser's dashboard: the folder is rewritten below.
    into = home / f"sans fichier {len(list(home.glob('sans fichier *'))) + 1}"
    into.mkdir()
    root = scaffold(into, "own_defaults")
    task = root / "src" / "own_defaults" / "task.py"
    code = task.read_text(encoding="utf-8")
    assert '"configs" / "task.yaml"' in code and "    fix_size_dva: float" in code
    code = code.replace('"configs" / "task.yaml"', '"params" / "base.yaml"')
    code = code.replace("    fix_size_dva: float", "    n_blocks: int\n    fix_size_dva: float", 1)
    task.write_text(code, encoding="utf-8", newline="\n")
    (root / "params").mkdir()
    was = (root / "configs" / "task.yaml").read_text(encoding="utf-8")
    (root / "params" / "base.yaml").write_text(
        was + "n_blocks: 3\n", encoding="utf-8", newline="\n"
    )
    (root / "configs" / "task.yaml").unlink()
    dashboard.post("/api/manage/register", {"path": str(root), "python": ""})
    yield root
    with contextlib.suppress(Refused, StopIteration, KeyError):
        dashboard.post("/api/manage/delete", {"project": dashboard.project("own_defaults")["id"]})


def test_a_task_with_no_matching_file_opens_on_its_own_defaults(
    page: Page, dashboard: Dashboard, no_file: Path
) -> None:
    project = dashboard.project("own_defaults")
    assert [s["params"] for s in project["parameter_sets"]] == [None], project["parameter_sets"]
    page.open(f"#/setup?project={project['id']}")
    page.wait_text("the task\u2019s own defaults")
    page.open_dialog("r4-params")
    page.wait_text("Trials per condition", "#u5dialog")
    # The task's default file gives n_blocks; the schema alone has no value for it.
    assert page.value("n_blocks") == "3"
    assert page.changed() == []
    page.fill("n_blocks", "4")
    page.done("cfg-use")
    assert page.errors == []
    assert read_yaml(no_file / "params" / "base.yaml")["n_blocks"] == 3
