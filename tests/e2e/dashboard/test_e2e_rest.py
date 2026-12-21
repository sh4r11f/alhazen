"""The keys the other files leave: project settings and Re-check, an earlier
version of a rig config, what is copied, a failed launch dismissed, the rig
measurements a Measure run takes, a recording site used again, a column
removed, a pop-out closed, and the note about a rig brought over from 3.5.0."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import REPO, Dashboard, Page, read_yaml, wait_for
from playwright.sync_api import Error as PlaywrightError
from test_e2e_rigs import RIGS, drop, edit, rig_file
from test_e2e_sessions import launch, put, setup

# What alhazen imports, without the renderer.
CORE = (
    "numpy",
    "pandas",
    "pyyaml",
    "pillow",
    "matplotlib",
    "pydantic",
    "paramiko",
    "cryptography",
    "keyring",
)


def unfold(page: Page) -> None:
    page.page.evaluate("document.querySelectorAll('main details').forEach(d => { d.open = true })")


def put_site(page: Page, name: str, value: str) -> None:
    """A field of the recording site. The page draws its fold shut again for as long
    as no site is set, so the fold is opened until the field takes the value."""

    def filled() -> bool:
        unfold(page)
        try:
            page.page.locator(f"main [name={name}]").first.fill(value, timeout=1000)
        except PlaywrightError:
            return False
        return True

    wait_for(filled, f"the recording site's {name}", 30)
    page.page.locator(f"main [name={name}]").first.dispatch_event("change")
    page.settle(200)


def copied(page: Page) -> str:
    return page.page.evaluate("navigator.clipboard.readText()")


def may_copy(page: Page) -> None:
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])


def test_project_settings_keep_the_interpreter_and_recheck_reads_it_again(
    page: Page, dashboard: Dashboard
) -> None:
    project = dashboard.project("audit_scaffold")
    page.open(f"#/settings/experiments?project={project['id']}")
    page.menu("audit_scaffold", "Project settings")
    assert project["path"] in page.dialog_text()
    was = page.value("python")
    assert Path(was).is_file()
    page.page.click("#u5dialog [data-do=recheck]")
    wait_for(lambda: "Environment re-checked" in page.said(), "the re-check to be said")
    assert page.dialog_open()
    # An interpreter that is not there is refused, and the saved one stays.
    page.fill("python", str(Path(was).with_name("no-python.exe")))
    page.do("project-save")
    assert page.dialog_open()
    assert dashboard.project("audit_scaffold")["python"] == project["python"]
    page.fill("python", was)
    page.done("project-save")
    assert dashboard.project("audit_scaffold")["python"] == project["python"]
    page.menu("audit_scaffold", "Re-check environment")
    wait_for(lambda: "Environment re-checked" in page.said(), "the re-check to be said")


def test_an_earlier_version_is_shown_and_the_folder_path_is_copied(
    page: Page, dashboard: Dashboard
) -> None:
    drop(dashboard, "bench")
    dashboard.add_rig("alhazen/mac", "bench")
    try:
        edit(page, "bench")
        page.fill("monitor.distance_cm", "61")
        page.done("cfg-update")
        page.menu("bench", "History")
        page.page.click("#u5dialog [data-act=open][data-name=rig-version]")
        page.wait_text("distance_cm: 45", "#u5dialog")
        assert read_yaml(rig_file(dashboard, "bench"))["monitor"]["distance_cm"] == 61
        page.close_dialog()
        may_copy(page)
        # What the dashboard answered in full is there to be copied.
        edit(page, "bench")
        page.act("u5-view", "text", within="#u5dialog")
        text = page.page.input_value("#u5-text")
        page.page.fill("#u5-text", text.rstrip() + chr(10) + "bogus: 1" + chr(10))
        page.page.dispatch_event("#u5-text", "change")
        page.do("cfg-check")
        page.page.click("#u5dialog .derr summary")
        page.page.click("#u5dialog .derr [data-act=copy-from]")
        wait_for(lambda: "Copied" in page.said(), "the copy to be said")
        assert "bogus" in copied(page)
        page.close_dialog()
        page.menu("bench", "Copy its folder path")
        wait_for(lambda: "Path copied" in page.said(), "the copy to be said")
        assert copied(page) == dashboard.rig("bench")["folder"]
    finally:
        drop(dashboard, "bench")


def test_a_launch_that_was_refused_is_said_and_dismissed(page: Page, dashboard: Dashboard) -> None:
    setup(page, dashboard, "simulate")
    put(page, "extra", "--no-such-option")
    run = dashboard.wait_run(launch(page, dashboard)["id"], 120)
    assert run["status"] != "completed", run["status"]
    page.wait_text("Unrecognized arguments: --no-such-option", "main .out")
    page.page.click("main [data-act=r4-dismiss]")
    page.settle()
    assert page.page.locator("main [data-act=r4-dismiss]").count() == 0
    page.reload()
    assert page.page.locator("main [data-act=r4-dismiss]").count() == 0
    put(page, "extra", "")


def test_a_measure_run_takes_the_measurements_that_are_ticked(
    page: Page, dashboard: Dashboard
) -> None:
    pid = setup(page, dashboard, "measure")
    ticked = (
        "[...document.querySelectorAll('main [data-measure]')]"
        ".filter(b => b.checked).map(b => b.dataset.measure)"
    )
    was = page.page.evaluate(ticked)
    box = page.page.locator("main [data-measure='input.keys']")
    assert not box.is_checked()
    box.check()
    page.settle()
    assert page.page.evaluate(ticked) == [*was, "input.keys"] or set(
        page.page.evaluate(ticked)
    ) == {*was, "input.keys"}
    page.reload()
    page.page.wait_for_selector("main [data-measure]")
    assert "input.keys" in page.page.evaluate(ticked)
    page.page.locator("main [data-measure='input.keys']").uncheck()
    page.settle()
    assert set(page.page.evaluate(ticked)) == set(was)
    assert pid


def test_the_note_about_a_rig_from_3_5_0_is_dismissed_for_good(
    browser: Any, tmp_path: Path, dashboard: Dashboard
) -> None:
    """A machine that has the one rig file 3.5.0 kept: it becomes the first
    config, the Rigs page says so once, and Dismiss is remembered."""
    state = tmp_path / "state"
    old = state / "machine-rig"
    old.mkdir(parents=True)
    source = rig_file(dashboard, "mac").read_text(encoding="utf-8")
    (old / "rig-oldbench.yaml").write_text(source, encoding="utf-8")
    other = Dashboard(state)
    other.start()
    try:
        page = Page(browser, other)
        try:
            page.open(RIGS)
            page.wait_text("is now the config")
            assert "oldbench" in page.text("main [data-migrated]")
            assert (old / "rig-oldbench.yaml").read_text(encoding="utf-8") == source
            page.page.click("main [data-act=mig-dismiss]")
            assert page.page.locator("main [data-migrated]").count() == 0
            page.reload()
            page.wait_text("oldbench")
            assert page.page.locator("main [data-migrated]").count() == 0
            assert page.errors == [], page.errors
        finally:
            page.close()
    finally:
        other.stop()


def test_tables_are_pooled_in_the_dialog_and_downloaded(page: Page, dashboard: Dashboard) -> None:
    pid = setup(page, dashboard, "simulate")
    run = dashboard.wait_run(launch(page, dashboard)["id"], 180)
    assert run["status"] == "completed", run["status"]
    page.open(f"#/data?project={pid}")
    page.open_dialog("pool")
    page.wait_text("trial_index", "#u5dialog [data-pool]")
    with page.page.expect_download() as got:
        page.do("pool-download")
    assert got.value.suggested_filename.endswith("_pooled.csv")
    lines = Path(got.value.path()).read_text(encoding="utf-8").splitlines()
    assert "trial_index" in lines[0] and len(lines) > 1


def test_the_site_of_the_last_session_is_used_again(page: Page, dashboard: Dashboard) -> None:
    setup(page, dashboard, "simulate")
    put(page, "usubject", "s01")
    put(page, "uinitials", "AB")
    put(page, "trials", "1")
    for name, value in (("x", "3.5"), ("y", "-2"), ("size", "1.5"), ("area", "V4")):
        put_site(page, f"site-{name}", value)
    run = dashboard.wait_run(launch(page, dashboard)["id"], 180)
    assert run["status"] == "completed", run["status"]
    page.reload()
    page.page.wait_for_selector("main [data-act=r4-start]")
    put(page, "usubject", "s01")
    unfold(page)
    # A site is this launch's alone: a reload empties it, and Use brings the last one back.
    assert page.page.input_value("main [name=site-x]") == ""
    wait_for(
        lambda: unfold(page) or page.page.locator("main [data-act=r4-site-last]").is_visible(),
        "the last site to be offered",
    )
    page.page.click("main [data-act=r4-site-last]")
    page.settle()
    got = [page.page.input_value(f"main [name=site-{k}]") for k in ("x", "y", "size", "area")]
    assert got == ["3.5", "-2", "1.5", "V4"], got
    page.page.click("main [data-act=r4-site-clear]")


def test_a_group_that_is_no_group_is_said_and_edit_goes_to_its_field(
    page: Page, dashboard: Dashboard
) -> None:
    drop(dashboard, "bench")
    dashboard.add_rig("alhazen/mac", "bench")
    try:
        was = rig_file(dashboard, "bench").read_bytes()
        page.open(RIGS)
        page.menu("bench", "Edit as text\u2026")
        page.page.wait_for_selector("#u5-text:visible")
        text = page.page.input_value("#u5-text")
        assert "devices: {}" in text
        page.page.fill(
            "#u5-text", text.replace("devices: {}", "devices:" + chr(10) + "  eyetracker: 5")
        )
        page.page.dispatch_event("#u5-text", "change")
        page.do("cfg-check")
        page.wait_text("devices.eyetracker: not a group of settings", "#u5dialog .derr")
        page.page.click("#u5dialog .derr [data-act=u5-goto]")
        page.settle()
        assert not page.page.locator("#u5-text").is_visible()
        at = page.page.evaluate("document.activeElement.closest('[data-fld]')?.dataset.fld || ''")
        assert at.startswith("devices.eyetracker."), at
        page.close_dialog()
        assert rig_file(dashboard, "bench").read_bytes() == was
    finally:
        drop(dashboard, "bench")


def test_a_rig_file_that_does_not_load_is_said_and_edit_opens_its_setting(
    page: Page, dashboard: Dashboard
) -> None:
    drop(dashboard, "bench")
    dashboard.add_rig("alhazen/mac", "bench")
    try:
        file = rig_file(dashboard, "bench")
        text = file.read_text(encoding="utf-8")
        assert "distance_cm: 45" in text
        file.write_text(text.replace("distance_cm: 45", "distance_cm: -3"), encoding="utf-8")
        page.open(RIGS)
        page.wait_text("Rig config bench does not load")
        page.page.click("main [data-act=rig-field]")
        page.page.wait_for_selector("#u5dialog")
        page.settle()
        at = page.page.evaluate("document.activeElement.closest('[data-fld]')?.dataset.fld || ''")
        # The error names the group, so the editor opens on the group's first setting.
        assert at.startswith("monitor."), at
        assert page.value("monitor.distance_cm") in ("-3", "-3.0")
        page.fill("monitor.distance_cm", "52")
        page.done("cfg-update")
        assert read_yaml(file)["monitor"]["distance_cm"] == 52
        page.reload()
        page.go(RIGS)
        assert page.page.locator("main [data-act=rig-field]").count() == 0
    finally:
        drop(dashboard, "bench")


def test_a_pop_out_is_closed_by_its_own_key_and_the_dialog_stays(
    page: Page, dashboard: Dashboard
) -> None:
    setup(page, dashboard, "simulate")
    page.open_dialog("r4-params")
    page.page.click("#u5dialog [data-pop=saveas]")
    page.page.wait_for_selector("#pop-saveas:visible")
    page.page.click("#u5dialog [data-act=u5-popclose]:visible")
    page.settle()
    assert not page.page.locator("#pop-saveas").is_visible()
    assert page.dialog_open()
    page.close_dialog()


def test_a_column_added_to_a_subject_is_removed_again(page: Page, dashboard: Dashboard) -> None:
    pid = dashboard.project("audit_scaffold")["id"]
    page.open(f"#/general?project={pid}")
    page.open_dialog("subject")
    page.fill("code", "p01")
    for key, value in (("handedness", "left"), ("cage", "7")):
        page.page.click("#u5dialog [data-act=u5-pair-add]")
        row = page.page.locator("#u5dialog .pairs5-row").last
        row.locator("[data-part=k]").fill(key)
        row.locator("[data-part=v]").fill(value)
    page.page.locator("#u5dialog .pairs5-row").first.locator("[data-act=u5-pair-del]").click()
    assert page.page.locator("#u5dialog .pairs5-row").count() == 1
    page.done("subject-save")
    page.wait_text("sub-p01")
    people = dashboard.get(f"/api/manage/people?project={pid}")
    kept = next(s for s in people["subjects"] if s["code"] == "p01")
    assert kept["extra"] == [["cage", "7"]], kept


def test_an_interpreter_with_no_psychopy_is_said_and_headless_simulate_is_one_key_away(
    page: Page, dashboard: Dashboard, tmp_path: Path
) -> None:
    # Python 3.12 on Windows is the environment PsychoPy does not install into.
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv.exe")
    if not Path(uv).is_file():
        pytest.skip("uv is needed to build an environment that has alhazen and no PsychoPy")
    env = tmp_path / "env"
    bare = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    for command in (
        [uv, "venv", "-q", "--python", "3.12", str(env)],
        [uv, "pip", "install", "-q", "--python", str(bare), "--no-deps", "-e", str(REPO)],
        [uv, "pip", "install", "-q", "--python", str(bare), *CORE],
    ):
        subprocess.run(command, check=True, capture_output=True, timeout=900)
    project = dashboard.project("audit_scaffold")

    def interpreter(path: str) -> None:
        page.open(f"#/settings/experiments?project={project['id']}")
        page.menu("audit_scaffold", "Project settings")
        page.fill("python", path)
        page.done("project-save")

    interpreter(str(bare))
    try:
        assert dashboard.project("audit_scaffold")["psychopy_version"] is None
        setup(page, dashboard, "test")
        page.wait_text("this experiment’s interpreter has no PsychoPy")
        page.page.click("main [data-act=r4-headless]")
        page.settle()
        assert page.page.input_value("main [name=mode]") == "simulate"
        assert page.page.locator("main input[name=headless]").is_checked()
        assert page.page.locator("main [data-act=r4-headless]").count() == 0
    finally:
        interpreter(project["python"])
    assert dashboard.project("audit_scaffold")["psychopy_version"] == project["psychopy_version"]
    assert project["psychopy_version"]
