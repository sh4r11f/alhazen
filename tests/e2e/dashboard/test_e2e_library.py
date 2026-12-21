"""Experiments: register, register again, reload, archive, delete from the dashboard."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from dashboard_e2e import COVER, DIALOG, Dashboard, Page, Refused, answer_chooser, scaffold


def registry(dashboard: Dashboard) -> list[dict]:
    return json.loads((dashboard.state / "projects.json").read_text(encoding="utf-8"))


def names(dashboard: Dashboard) -> list[str]:
    return [p["name"] for p in dashboard.projects()]


@pytest.fixture
def other(home: Path, dashboard: Dashboard) -> Iterator[Path]:
    """A second experiment, not registered; forgotten again afterwards."""
    folder = scaffold(home, "second_task")
    yield folder
    for project in dashboard.projects():
        if project["name"] == folder.name:
            dashboard.post("/api/projects/remove", {"id": project["id"]})
    shutil.rmtree(folder, ignore_errors=True)


def register_by_typing(page: Page, folder: str, action: str = "register") -> None:
    page.go("#/overview")
    page.open_dialog("r4-register")
    page.type_path("folder", folder)
    page.do(action)


def test_register_by_typed_path_is_kept(page: Page, dashboard: Dashboard, other: Path) -> None:
    register_by_typing(page, str(other), "check-folder")
    assert page.dialog_open()
    assert "second_task" not in names(dashboard), "Check folder registers nothing"
    assert page.page.input_value(f"{DIALOG} [data-fld='folder'] .path5 input") == str(other)
    page.done("register")
    # The page, the file, a reload, a restart.
    page.wait_text("second_task", "#tree")
    saved = [p for p in registry(dashboard) if p["name"] == "second_task"]
    assert len(saved) == 1 and Path(saved[0]["path"]) == other
    page.reload()
    page.wait_text("second_task", "#tree")
    dashboard.restart()
    assert "second_task" in names(dashboard)
    assert page.errors == []


@pytest.mark.skipif(sys.platform != "win32", reason="File Explorer's chooser is Windows'")
def test_browse_opens_explorers_chooser_and_takes_the_folder_chosen(
    page: Page, dashboard: Dashboard, other: Path
) -> None:
    """Browse… with the real chooser on the real desktop, to a folder whose path has a space
    and a letter outside ASCII; then Cancel, which leaves the box as it was."""
    page.go("#/overview")
    page.open_dialog("r4-register")
    box = page.page.locator(f"{DIALOG} [data-fld='folder'] .path5 input")
    browse = page.page.locator(f"{DIALOG} [data-fld='folder'] [data-act='u5-browse']")
    assert browse.is_enabled(), page.dialog_text()

    answering = answer_chooser(str(other))
    browse.click()
    COVER["acts"].add("u5-browse")
    answering.join(60)
    page.page.wait_for_function(
        "([b, v]) => b.value === v", arg=[box.element_handle(), str(other)], timeout=30000
    )
    assert browse.inner_text() == "Browse…" and browse.is_enabled()

    answering = answer_chooser(None)
    browse.click()
    answering.join(60)
    page.page.wait_for_function("b => !b.disabled", arg=browse.element_handle(), timeout=30000)
    assert box.input_value() == str(other), "Cancel keeps what the box held"
    assert "second_task" not in names(dashboard), "choosing a folder registers nothing"

    page.done("register")
    page.wait_text("second_task", "#tree")
    saved = [p for p in registry(dashboard) if p["name"] == "second_task"]
    assert len(saved) == 1 and Path(saved[0]["path"]) == other
    assert page.errors == [] and page.failed == []


@pytest.mark.parametrize("how", ["lower", "slashes", "trailing"])
def test_the_same_folder_spelled_differently_is_one_experiment(
    dashboard: Dashboard, other: Path, how: str
) -> None:
    dashboard.post("/api/manage/register", {"path": str(other), "python": ""})
    spelled = {
        "lower": str(other).lower(),
        "slashes": str(other).replace("\\", "/"),
        "trailing": str(other) + "\\",
    }[how]
    dashboard.post("/api/manage/register", {"path": spelled, "python": ""})
    assert names(dashboard).count("second_task") == 1


@pytest.mark.skipif(sys.platform != "win32", reason="a share of this machine's own drive")
def test_a_folder_on_a_network_share_is_registered_and_runs(
    dashboard: Dashboard, other: Path
) -> None:
    """The drive's own share stands in for a file server: the same folder by a UNC path."""
    here = str(other.resolve())
    share = chr(92) * 2 + "localhost" + chr(92) + here.replace(":", "$", 1)
    if not Path(share).is_dir():
        pytest.skip("this machine does not share its drive")
    made = dashboard.post("/api/manage/register", {"path": share, "python": ""})
    assert registry(dashboard)[-1]["path"] == share
    project = dashboard.project("second_task")
    run = dashboard.post(
        "/api/runs",
        {
            "project": made["id"],
            "mode": "simulate",
            "trials": 1,
            "headless": True,
            "task": project.get("default_task"),
            "parameter_set": project.get("default_parameter_set"),
            "extra_args": "",
        },
    )
    done = dashboard.wait_run(run["id"], 180)
    assert done["status"] == "completed", done["log"][-1500:]


def test_a_folder_that_is_no_experiment_is_refused(page: Page, dashboard: Dashboard, home: Path):
    before = registry(dashboard)
    empty = home / "pas une expérience"
    empty.mkdir(exist_ok=True)
    for folder, reason in ((empty, "No run.py"), (home / "nowhere", "No run.py")):
        register_by_typing(page, str(folder))
        assert page.dialog_open(), "the dialog stays open on a refusal"
        assert reason in page.dialog_text()
        page.close_dialog()
    assert registry(dashboard) == before


def test_registering_again_reads_the_folder_afresh(page: Page, dashboard: Dashboard, other: Path):
    dashboard.post("/api/manage/register", {"path": str(other), "python": ""})
    assert [s["label"] for s in dashboard.project("second_task")["parameter_sets"]] == ["task"]
    shutil.copy(other / "configs" / "task.yaml", other / "configs" / "task_long.yaml")
    register_by_typing(page, str(other))
    page.page.wait_for_selector("#u5dialog[open]", state="detached")
    sets = [s["params"] for s in dashboard.project("second_task")["parameter_sets"]]
    assert "configs/task_long.yaml" in sets
    assert names(dashboard).count("second_task") == 1


def test_reload_from_disk_reads_a_new_parameter_file(page: Page, dashboard: Dashboard, other: Path):
    dashboard.post("/api/manage/register", {"path": str(other), "python": ""})
    page.reload()
    shutil.copy(other / "configs" / "task.yaml", other / "configs" / "task_short.yaml")
    page.go("#/overview")
    page.menu("second_task", "Reload from disk")
    sets = [s["params"] for s in dashboard.project("second_task")["parameter_sets"]]
    assert "configs/task_short.yaml" in sets


@pytest.mark.parametrize("where", ["overview", "experiments", "general"])
def test_delete_from_the_dashboard_keeps_the_folder(
    page: Page, dashboard: Dashboard, other: Path, where: str
) -> None:
    made = dashboard.post("/api/manage/register", {"path": str(other), "python": ""})
    page.reload()
    if where == "general":
        page.go(f"#/general?project={made['id']}")
        page.open_dialog("unregister")
    else:
        page.go("#/overview" if where == "overview" else "#/settings/experiments")
        page.menu("second_task", "Delete from dashboard")
    assert str(other) in page.dialog_text()
    page.close_dialog()
    assert "second_task" in names(dashboard), "Keep it / Escape deletes nothing"
    if where == "general":
        page.open_dialog("unregister")
    else:
        page.menu("second_task", "Delete from dashboard")
    page.done("unregister")
    assert "second_task" not in names(dashboard)
    assert "second_task" not in page.text("#tree")
    assert (other / "run.py").is_file()
    assert all(p["name"] != "second_task" for p in registry(dashboard))
    assert page.errors == []


def test_archive_hides_and_show_archived_brings_back(page: Page, dashboard: Dashboard, other: Path):
    made = dashboard.post("/api/manage/register", {"path": str(other), "python": ""})
    page.reload()
    page.go("#/settings/experiments")
    page.menu("second_task", "Archive")
    page.done("archive")
    assert "second_task" not in page.text("main")
    assert next(p for p in registry(dashboard) if p["id"] == made["id"])["archived"] is True
    page.page.check("main input[name='f-arch']")
    assert "second_task" in page.text("main")
    page.menu("second_task", "Restore")
    assert not next(p for p in registry(dashboard) if p["id"] == made["id"]).get("archived")


def test_an_interpreter_that_does_not_exist_is_refused(dashboard: Dashboard, other: Path) -> None:
    with pytest.raises(Refused) as refused:
        dashboard.post(
            "/api/manage/register", {"path": str(other), "python": str(other / "python.exe")}
        )
    assert "does not exist" in refused.value.reason


def test_a_broken_venv_falls_back_to_the_dashboards_python(dashboard: Dashboard, other: Path):
    (other / ".venv" / "Scripts").mkdir(parents=True)
    made = dashboard.post("/api/manage/register", {"path": str(other), "python": ""})
    assert not made["python"].startswith(str(other))
    assert made["alhazen_version"]
