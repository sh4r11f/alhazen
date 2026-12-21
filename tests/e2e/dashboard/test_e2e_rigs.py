"""Rig configs (Settings, Rigs): added from every preset, every section edited,
the text and the file views, default, rename, remove, history and the
machine's name, each checked on the page, in the file, after a reload and
after the dashboard is started again."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import Dashboard, Page, read_yaml

RIGS = "#/settings/rigs"
PRESETS = ["lab", "lab-rehearsal", "laptop", "mac", "vpixx"]


def rig_file(dashboard: Dashboard, name: str) -> Path:
    return Path(dashboard.rig(name)["folder"]) / f"rig-{name}.yaml"


def names(dashboard: Dashboard) -> list[str]:
    return [r["name"] for r in dashboard.rigs()]


def drop(dashboard: Dashboard, name: str) -> None:
    if name in names(dashboard):
        dashboard.post("/api/machine-rigs/delete", {"id": dashboard.rig(name)["id"]})


@pytest.fixture
def rig(dashboard: Dashboard) -> Any:
    """A rig config of this test's own, from the mac preset."""
    drop(dashboard, "bench")
    made = dashboard.add_rig("alhazen/mac", "bench")
    yield made
    for name in ("bench", "bench_2"):
        drop(dashboard, name)


def edit(page: Page, name: str) -> None:
    page.open(RIGS)
    page.page.click(f"main [data-act=open][data-name=rig-settings][data-arg='{name}']")
    page.wait_text("Refresh rate", "#u5dialog")


@pytest.mark.parametrize("preset", PRESETS)
def test_a_rig_config_is_added_from_each_preset(
    page: Page, dashboard: Dashboard, preset: str
) -> None:
    name = f"from-{preset}"
    drop(dashboard, name)
    page.open(RIGS)
    page.open_dialog("rig-add")
    page.choose("from", f"alhazen/{preset}")
    page.fill("name", name)
    assert page.refusals() == {}
    page.done("rig-add")
    try:
        page.wait_text(name)
        made = rig_file(dashboard, name)
        assert made.is_file()
        written = read_yaml(made)
        assert written["monitor"]["width_px"] > 0
        assert isinstance(written["real_data"], bool)
        page.reload()
        page.wait_text(name)
        # The same name a second time is said in the dialog, and nothing is added.
        page.open_dialog("rig-add")
        page.choose("from", f"alhazen/{preset}")
        page.fill("name", name)
        assert "already on this machine" in page.dialog_text()
        page.close_dialog()
        assert names(dashboard).count(name) == 1
    finally:
        drop(dashboard, name)


def test_every_section_is_edited_and_update_config_writes_the_file(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    edit(page, "bench")
    page.fill("monitor.width_px", "1920")
    page.fill("monitor.height_px", "1080")
    page.fill("monitor.width_cm", "53.5")
    page.fill("monitor.distance_cm", "57")
    page.fill("monitor.refresh_rate_hz", "120")
    page.fill("display.warmup_flips", "30")
    page.choose("display.frame_qa.policy", "Warn")
    page.choose("devices.eyetracker.backend", "Mouse as gaze")
    page.choose("devices.reward.backend", "Simulated")
    page.choose("devices.sync.backend", "Simulated")
    page.fill("devices.sync.pulse_ms", "7")
    page.fill("live_monitor.port", "8911")
    page.field("live_monitor.auto_open").locator("input[type=checkbox]").uncheck(force=True)
    page.field("database.enabled").locator("input[type=checkbox]").uncheck(force=True)
    assert page.refusals() == {}
    changed = set(page.changed())
    assert {"monitor.width_px", "display.warmup_flips", "live_monitor.port"} <= changed, changed
    page.done("cfg-update")

    def check() -> None:
        on_disk = read_yaml(rig_file(dashboard, "bench"))
        assert on_disk["monitor"]["width_px"] == 1920
        assert on_disk["monitor"]["height_px"] == 1080
        assert on_disk["monitor"]["width_cm"] == 53.5
        assert on_disk["monitor"]["distance_cm"] == 57
        assert on_disk["monitor"]["refresh_rate_hz"] == 120
        assert on_disk["display"]["warmup_flips"] == 30
        assert on_disk["display"]["frame_qa"]["policy"] == "warn"
        assert on_disk["devices"]["eyetracker"]["backend"] == "mouse_sim"
        assert on_disk["devices"]["reward"]["backend"] == "simulated"
        assert on_disk["devices"]["sync"]["backend"] == "simulated"
        assert on_disk["devices"]["sync"]["pulse_ms"] == 7
        assert on_disk["live_monitor"]["port"] == 8911
        assert on_disk["live_monitor"]["auto_open"] is False
        assert on_disk["database"]["enabled"] is False
        assert on_disk["real_data"] is False

    def shown() -> None:
        edit(page, "bench")
        assert page.value("monitor.width_px") == "1920"
        assert page.value("monitor.refresh_rate_hz") == "120"
        assert page.value("display.warmup_flips") == "30"
        assert page.value("devices.sync.pulse_ms") == "7"
        assert page.value("live_monitor.port") == "8911"
        assert page.changed() == []
        page.close_dialog()
        assert not page.leaving()

    check()
    page.wait_text("1920 × 1080 px · 120 Hz · mouse_sim")
    shown()
    page.reload()
    shown()
    page.forget()
    dashboard.restart()
    check()
    shown()


def test_a_wrong_value_is_said_at_its_field_and_nothing_is_written(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    before = rig_file(dashboard, "bench").read_bytes()
    edit(page, "bench")
    page.fill("monitor.refresh_rate_hz", "-5")
    page.fill("monitor.width_px", "")
    page.do("cfg-update")
    assert page.dialog_open()
    said = page.refusals()
    assert "monitor.width_px" in said, said
    assert "monitor.refresh_rate_hz" in said, said
    assert rig_file(dashboard, "bench").read_bytes() == before
    page.close_dialog()


def test_reset_and_reset_all_put_the_saved_values_back(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    edit(page, "bench")
    page.fill("monitor.distance_cm", "80")
    page.fill("display.warmup_flips", "12")
    assert set(page.changed()) == {"monitor.distance_cm", "display.warmup_flips"}
    page.field("monitor.distance_cm").locator("[data-act=u5-reset]").click()
    assert page.changed() == ["display.warmup_flips"]
    assert page.value("monitor.distance_cm") == "45"
    page.act("u5-resetall", within="#u5dialog")
    assert page.changed() == []
    assert page.value("display.warmup_flips") == "240"
    page.close_dialog()
    assert not page.leaving()


def test_search_narrows_the_fields_and_clears(page: Page, rig: Any) -> None:
    edit(page, "bench")
    count = (
        "[...document.querySelectorAll('#u5dialog [data-fld]')].filter(n => n.offsetParent).length"
    )
    every = page.page.evaluate(count)
    page.page.fill("#u5dialog [data-u5-find]", "refresh")
    page.page.wait_for_timeout(300)
    some = page.page.evaluate(count)
    assert 0 < some < every, (some, every)
    page.page.fill("#u5dialog [data-u5-find]", "no such setting anywhere")
    page.page.wait_for_timeout(300)
    assert page.page.evaluate(count) == 0
    page.page.fill("#u5dialog [data-u5-find]", "")
    page.page.wait_for_timeout(300)
    assert page.page.evaluate(count) == every
    page.close_dialog()
    assert not page.leaving()


def test_the_text_view_edits_the_same_config(page: Page, dashboard: Dashboard, rig: Any) -> None:
    edit(page, "bench")
    page.act("u5-view", "text", within="#u5dialog")
    text = page.page.input_value("#u5-text")
    assert "distance_cm: 45" in text
    page.page.fill("#u5-text", text.replace("distance_cm: 45", "distance_cm: 61"))
    page.page.dispatch_event("#u5-text", "change")
    page.act("u5-view", "fields", within="#u5dialog")
    assert page.value("monitor.distance_cm") == "61"
    assert page.changed() == ["monitor.distance_cm"]
    # Text that cannot be read is said, and Update config does not write it.
    page.act("u5-view", "text", within="#u5dialog")
    page.page.fill("#u5-text", "monitor: [unclosed")
    page.page.dispatch_event("#u5-text", "change")
    page.do("cfg-update")
    assert page.dialog_open()
    assert read_yaml(rig_file(dashboard, "bench"))["monitor"]["distance_cm"] == 45
    page.page.fill("#u5-text", text.replace("distance_cm: 45", "distance_cm: 62"))
    page.page.dispatch_event("#u5-text", "change")
    page.done("cfg-update")
    assert read_yaml(rig_file(dashboard, "bench"))["monitor"]["distance_cm"] == 62


def test_a_value_the_text_view_made_wrong_is_shown_in_its_field(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    edit(page, "bench")
    page.act("u5-view", "text", within="#u5dialog")
    text = page.page.input_value("#u5-text")
    # The dashboard refuses a setting it does not know, and says so at the top.
    page.page.fill("#u5-text", text.rstrip() + chr(10) + "bogus: 1" + chr(10))
    page.page.dispatch_event("#u5-text", "change")
    page.do("cfg-check")
    page.wait_text("Unknown setting: bogus", "#u5dialog .derr")
    # A port no computer has is refused by the page: its field is shown, the old answer goes.
    page.page.fill("#u5-text", text.replace("port: 0", "port: 70000"))
    page.page.dispatch_event("#u5-text", "change")
    page.do("cfg-check")
    page.settle()
    assert page.page.locator("#u5dialog .derr").count() == 0
    assert page.page.is_visible("#u5dialog [data-view=fields]")
    assert page.page.evaluate("document.activeElement.name") == "live_monitor.port"
    assert "from 1024 to 65535" in page.refusals()["live_monitor.port"]
    page.close_dialog()


def test_the_file_view_keeps_comments(page: Page, dashboard: Dashboard, rig: Any) -> None:
    page.open(RIGS)
    page.menu("bench", "Edit the file")
    box = "#u5dialog textarea[name=text]"
    text = page.page.input_value(box)
    assert text.lstrip().startswith("#")
    page.page.fill(box, text.replace("distance_cm: 45", "distance_cm: 70  # measured"))
    page.do("rig-file-check")
    page.wait_text("valid", "body")
    page.done("rig-file-save")
    written = rig_file(dashboard, "bench").read_text(encoding="utf-8")
    assert "distance_cm: 70  # measured" in written
    assert written.lstrip().startswith("#")
    # A file that does not read is refused, and the one on disk is the last good one.
    page.menu("bench", "Edit the file")
    page.page.fill(box, "monitor: {width_px: many}")
    page.do("rig-file-save")
    assert page.dialog_open()
    assert rig_file(dashboard, "bench").read_text(encoding="utf-8") == written
    page.close_dialog()


def test_default_rename_history_and_remove(page: Page, dashboard: Dashboard, rig: Any) -> None:
    was = next(r["name"] for r in dashboard.rigs() if r["default"])
    page.open(RIGS)
    try:
        page.menu("bench", "Use by default")
        assert dashboard.rig("bench")["default"] is True
        page.reload()
        assert dashboard.rig("bench")["default"] is True
    finally:
        dashboard.post("/api/machine-rigs/default", {"id": dashboard.rig(was)["id"]})
    page.reload()
    # A name the launcher's --rig cannot take is said at the field; one it can is taken.
    page.menu("bench", "Rename")
    page.fill("name", "Banc d’essai é")
    assert "name" in page.refusals()
    page.do("rig-rename")
    assert page.dialog_open()
    page.close_dialog()
    assert "bench" in names(dashboard)
    new = "bench_2"
    page.menu("bench", "Rename")
    page.fill("name", new)
    page.done("rig-rename")
    page.wait_text(new)
    assert "bench" not in names(dashboard)
    moved = rig_file(dashboard, new)
    assert moved.is_file()
    page.forget()
    dashboard.restart()
    page.open(RIGS)
    page.wait_text(new)
    # A name another config has is refused.
    page.menu(new, "Rename")
    page.fill("name", was)
    page.do("rig-rename")
    assert page.dialog_open()
    page.close_dialog()
    assert new in names(dashboard)
    page.menu(new, "History")
    page.wait_text("Created", "#u5dialog")
    page.close_dialog()
    # Keep it keeps it; Remove removes it, file and all.
    page.menu(new, "Remove")
    page.page.click("#u5dialog button:has-text('Keep it')")
    assert new in names(dashboard)
    page.menu(new, "Remove")
    page.done("rig-delete")
    assert new not in names(dashboard)
    assert not moved.exists()
    page.reload()
    assert new not in page.text()


def test_real_data_is_a_setting_and_the_page_says_which(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    edit(page, "bench")
    page.field("real_data").locator("input[type=checkbox]").check(force=True)
    page.done("cfg-update")
    assert read_yaml(rig_file(dashboard, "bench"))["real_data"] is True
    page.wait_text("real data")
    edit(page, "bench")
    page.field("real_data").locator("input[type=checkbox]").uncheck(force=True)
    page.done("cfg-update")
    assert read_yaml(rig_file(dashboard, "bench"))["real_data"] is False
    page.wait_text("rehearsal data only")


def test_a_config_changed_on_disk_meanwhile_is_not_overwritten(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    edit(page, "bench")
    page.fill("monitor.distance_cm", "90")
    path = rig_file(dashboard, "bench")
    other = path.read_text(encoding="utf-8").replace("distance_cm: 45", "distance_cm: 50")
    path.write_text(other, encoding="utf-8")
    page.do("cfg-update")
    assert page.dialog_open(), "a save over a file changed meanwhile went through"
    assert read_yaml(path)["monitor"]["distance_cm"] == 50
    page.close_dialog()


def test_the_machine_is_named_and_the_name_stays(page: Page, dashboard: Dashboard) -> None:
    page.open(RIGS)
    page.open_dialog("machine-name")
    page.fill("name", "Poste d’essai é")
    page.done("machine-name")
    try:
        page.wait_text("Poste d’essai é")
        assert dashboard.get("/api/machine-rigs")["machine"]["label"] == "Poste d’essai é"
        page.forget()
        dashboard.restart()
        page.open(RIGS)
        page.wait_text("Poste d’essai é")
        page.open_dialog("machine-name")
        page.fill("name", "")
        page.do("machine-name")
        assert page.dialog_open()
        page.close_dialog()
    finally:
        page.open_dialog("machine-name")
        page.fill("name", "bench machine")
        page.done("machine-name")


def test_the_screens_own_size_is_offered_before_a_launch(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    """Where the system tells the one screen's drawing size (Windows included), a
    fullscreen config of another size says so in its editor and offers the numbers."""
    shown = dashboard.rig("bench").get("display")
    if not shown:
        pytest.skip("this machine does not tell its screen's drawing size (several monitors?)")
    width, height = shown["surface"]
    assert (width, height) != (3024, 1964) and "fullscreen drawing surface" in shown["problem"]
    edit(page, "bench")
    key = page.page.locator("#u5dialog [data-act=rig-use-size]")
    assert key.inner_text().strip() == f"Use {width} x {height}"
    key.click()
    assert page.value("monitor.width_px") == str(width)
    assert page.value("monitor.height_px") == str(height)
    page.do("cfg-update")
    on_disk = read_yaml(rig_file(dashboard, "bench"))["monitor"]
    assert (on_disk["width_px"], on_disk["height_px"]) == (width, height)
    assert dashboard.rig("bench")["display"]["problem"] is None
    page.reload()
    edit(page, "bench")
    assert page.page.locator("#u5dialog [data-act=rig-use-size]").count() == 0
    page.close_dialog()
