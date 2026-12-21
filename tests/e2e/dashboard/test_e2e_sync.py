"""Rig configs and upload servers kept in step with a platform that keeps
both: a change made there is taken here, one made on both sides is kept twice
until one is chosen, and an edit that does not load is refused with its reason.
The platform is a stand-in on this machine (stand_in_platform.py)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import Dashboard, Page, wait_for
from stand_in_platform import TOKEN, Platform

RIGS = "#/settings/rigs"
SERVERS = "#/settings/servers"
LINE = "[data-syncline]"
PASSWORD = "a-throwaway-password"


@pytest.fixture(scope="module")
def platform(browser: object, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Platform]:
    made = Platform(tmp_path_factory.mktemp("platform"))
    yield made
    made.close()


@pytest.fixture(scope="module")
def synced(
    browser: object, tmp_path_factory: pytest.TempPathFactory, platform: Platform
) -> Iterator[Dashboard]:
    """A dashboard of its own, connected to the platform."""
    dash = Dashboard(tmp_path_factory.mktemp("state") / "En phase")
    dash.start()
    dash.add_rig("alhazen/mac", "bench", default=True)
    dash.post("/api/library/connect", {"url": platform.url, "token": TOKEN, "label": "Stand-in"})
    yield dash
    dash.stop()


@pytest.fixture
def page(browser: object, synced: Dashboard) -> Iterator[Page]:
    opened = Page(browser, synced)
    yield opened
    opened.close(None)


def text_of(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def rig_file(dash: Dashboard) -> Path:
    return Path(dash.rig("bench")["folder"]) / "rig-bench.yaml"


def distance(text: str, cm: int) -> str:
    changed, n = re.subn(r"(?m)^(\s*distance_cm:\s*)[0-9.]+", rf"\g<1>{cm}", text)
    assert n == 1, text
    return changed


def in_step(dash: Dashboard, platform: Platform) -> None:
    wait_for(
        lambda: (
            platform.rig_config("bench")[1]["text"].replace("\r\n", "\n") == text_of(rig_file(dash))
        ),
        "the platform and this machine to hold the same config",
        40,
    )


def sync_rigs(page: Page) -> None:
    page.open(RIGS)
    page.page.click("main [data-do='rig-sync']")
    page.settle(800)


def test_a_rig_config_changed_on_the_platform_is_taken_here(
    page: Page, synced: Dashboard, platform: Platform
) -> None:
    page.open(RIGS)
    page.wait_text("Synced with the platform (Stand-in)", LINE, timeout=40)
    in_step(synced, platform)

    platform.rig_edit("bench", distance(platform.rig_config("bench")[1]["text"], 61))
    sync_rigs(page)
    wait_for(lambda: "distance_cm: 61" in text_of(rig_file(synced)), "the file to change", 40)
    for again in (None, page.reload, "restart"):
        if again == "restart":
            page.forget()
            synced.restart()
            page.open(RIGS)
        elif again:
            again()
            page.go(RIGS)
        page.wait_text("61 cm away")
        assert "distance_cm: 61" in text_of(rig_file(synced))
    assert page.errors == [], page.errors


def test_a_rig_config_changed_on_both_sides_is_kept_twice_until_one_is_chosen(
    page: Page, synced: Dashboard, platform: Platform
) -> None:
    conflict = "main [aria-label='Sync conflict for bench']"

    def both_change(here: int, there: int) -> None:
        in_step(synced, platform)
        theirs = distance(platform.rig_config("bench")[1]["text"], there)
        platform.down = True
        try:
            rig = synced.rig("bench")
            synced.post(
                "/api/machine-rigs/save",
                {"id": rig["id"], "text": distance(rig["text"], here), "sha256": rig["sha256"]},
            )
            page.open(RIGS)
            page.wait_text("could not be reached", LINE, timeout=40)
            page.wait_text("Changes are kept here and sent at the next sync", LINE)
        finally:
            platform.down = False
        platform.rig_edit("bench", theirs)
        sync_rigs(page)
        page.page.wait_for_selector(conflict, timeout=40000)
        said = page.text(conflict)
        assert "Nothing was overwritten" in said
        assert f"distance_cm: {here}" in said and f"distance_cm: {there}" in said, said
        # Neither side was written over.
        assert f"distance_cm: {here}" in text_of(rig_file(synced))
        assert f"distance_cm: {there}" in platform.rig_config("bench")[1]["text"]

    both_change(62, 63)
    page.reload()
    page.go(RIGS)
    page.page.wait_for_selector(conflict)
    page.page.click(f"{conflict} [data-do='rig-resolve'][data-keep='machine']")
    page.page.wait_for_selector(conflict, state="detached", timeout=40000)
    in_step(synced, platform)
    assert "distance_cm: 62" in text_of(rig_file(synced))

    both_change(64, 65)
    page.page.click(f"{conflict} [data-do='rig-resolve'][data-keep='platform']")
    page.page.wait_for_selector(conflict, state="detached", timeout=40000)
    in_step(synced, platform)
    assert "distance_cm: 65" in text_of(rig_file(synced))
    page.wait_text("65 cm away")
    page.errors.clear()  # the outage, as the browser's console says it


def test_a_platform_edit_that_does_not_load_is_refused_with_its_reason(
    page: Page, synced: Dashboard, platform: Platform
) -> None:
    in_step(synced, platform)
    before = text_of(rig_file(synced))
    platform.rig_edit("bench", before.replace("distance_cm:", "distance_cm: [nonsense\n  x:", 1))
    sync_rigs(page)
    refused = "main [aria-label='Platform edit refused']"
    page.page.wait_for_selector(refused, timeout=40000)
    said = page.text(refused)
    assert "was refused here" in said and "This machine still runs its own version" in said
    assert "Traceback" not in said, said
    assert text_of(rig_file(synced)) == before
    page.reload()
    page.go(RIGS)
    page.page.wait_for_selector(refused)
    # Edited again on the platform, to something that loads: taken, and the refusal goes.
    platform.rig_edit("bench", distance(before, 66))
    sync_rigs(page)
    wait_for(lambda: "distance_cm: 66" in text_of(rig_file(synced)), "the file to change", 40)
    page.page.wait_for_selector(refused, state="detached", timeout=40000)
    assert page.errors == [], page.errors


def servers_file(dash: Dashboard) -> dict[str, Any]:
    return json.loads((dash.state / "upload_servers.json").read_text(encoding="utf-8"))


def kept(dash: Dashboard) -> dict[str, Any]:
    return next(s for s in dash.get("/api/upload/servers")["servers"] if s["name"] == "Archive")


def sync_servers(page: Page) -> None:
    page.open(SERVERS)
    page.page.click("main [data-do='server-sync']")
    page.settle(800)


def test_a_server_is_kept_with_the_account_and_a_change_there_is_taken_here(
    page: Page, synced: Dashboard, platform: Platform
) -> None:
    page.open(SERVERS)
    page.wait_text("In step with your account on Stand-in", LINE, timeout=40)
    page.open_dialog("server")
    page.fill("name", "Archive")
    page.fill("host", "127.0.0.1")
    page.fill("username", "alice")
    page.fill("basePath", "/data/first")
    page.fill("password", PASSWORD)
    assert page.refusals() == {}
    page.done("server-save")
    page.wait_text("Archive", "main")
    wait_for(lambda: platform.has_server("Archive"), "the account to hold it", 40)
    theirs = platform.account_server("Archive")
    assert (theirs["host"], theirs["basePath"], theirs["username"]) == (
        "127.0.0.1",
        "/data/first",
        "alice",
    )
    assert theirs["password"] == PASSWORD, "a machine of the owner sends the credentials"
    assert PASSWORD not in page.page.content()
    assert PASSWORD not in json.dumps(synced.get("/api/upload/servers"))
    assert PASSWORD not in (synced.state / "upload_servers.json").read_text(encoding="utf-8")

    platform.server_edit("Archive", basePath="/data/second")
    sync_servers(page)
    wait_for(lambda: kept(synced)["basePath"] == "/data/second", "the change to be taken", 40)
    for again in (None, page.reload, "restart"):
        if again == "restart":
            page.forget()
            synced.restart()
            page.open(SERVERS)
        elif again:
            again()
            page.go(SERVERS)
        page.wait_text("/data/second")
        assert "/data/second" in json.dumps(servers_file(synced))
    assert page.errors == [], page.errors


def test_a_server_changed_on_both_sides_is_kept_twice_until_one_is_chosen(
    page: Page, synced: Dashboard, platform: Platform
) -> None:
    conflict = "main [aria-label='Sync conflict for Archive']"

    def both_change(here: str, there: str) -> None:
        wait_for(
            lambda: platform.account_server("Archive")["basePath"] == kept(synced)["basePath"],
            "both to hold the same server",
            40,
        )
        platform.down = True
        try:
            page.open(SERVERS)
            sid = kept(synced)["id"]
            page.page.click(f"main [data-act=open][data-name=server][data-arg='{sid}']")
            page.wait_text("Edit the server", "#u5dialog")
            page.settle()
            page.fill("basePath", here)
            page.done("server-save")
            page.wait_text(here, "main")
            page.wait_text("cannot be reached", LINE, timeout=40)
        finally:
            platform.down = False
        platform.server_edit("Archive", basePath=there)
        sync_servers(page)
        page.page.wait_for_selector(conflict, timeout=40000)
        said = page.text(conflict)
        assert "Nothing was overwritten" in said and here in said and there in said, said
        assert kept(synced)["basePath"] == here
        assert platform.account_server("Archive")["basePath"] == there

    both_change("/data/mine", "/data/theirs")
    page.reload()
    page.go(SERVERS)
    page.page.wait_for_selector(conflict)
    page.page.click(f"{conflict} [data-do='server-resolve'][data-keep='machine']")
    page.page.wait_for_selector(conflict, state="detached", timeout=40000)
    wait_for(
        lambda: platform.account_server("Archive")["basePath"] == "/data/mine", "the account", 40
    )
    assert platform.account_server("Archive")["password"] == PASSWORD, "the password is still kept"

    both_change("/data/mine-2", "/data/theirs-2")
    page.page.click(f"{conflict} [data-do='server-resolve'][data-keep='account']")
    page.page.wait_for_selector(conflict, state="detached", timeout=40000)
    wait_for(lambda: kept(synced)["basePath"] == "/data/theirs-2", "this machine", 40)
    assert "/data/theirs-2" in json.dumps(servers_file(synced))
    page.wait_text("/data/theirs-2")
    page.errors.clear()  # the outage, as the browser's console says it
