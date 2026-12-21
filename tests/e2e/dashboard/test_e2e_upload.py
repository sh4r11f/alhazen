"""Upload servers (Settings, Servers) and the Data page: a server added,
edited, tested, made the default and removed; a session uploaded over SFTP to
a stand-in host on this machine and to a folder; tables pooled and downloaded.
Each is checked on the page, in the files, after a reload and a restart."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import REPO, Dashboard, Page, wait_for
from test_e2e_sessions import launch, put, setup, switch

sys.path.insert(0, str(REPO / "tests" / "unit"))
from sftp_standin import StandIn, remote_path  # noqa: E402

from alhazen.data.paths import windows_path_limit  # noqa: E402

SERVERS = "#/settings/servers"
PASSWORD = "correct horse"
JOB = "main [data-upload-job]:visible"


@pytest.fixture(scope="module")
def host() -> Iterator[StandIn]:
    """An SSH host on this machine: one account, a password, no second factor."""
    with StandIn(code=None, password=PASSWORD) as standin:
        yield standin


@pytest.fixture
def archive(tmp_path: Path) -> Path:
    folder = tmp_path / "archive"
    folder.mkdir()
    return folder


def servers(dashboard: Dashboard) -> list[dict[str, Any]]:
    return dashboard.get("/api/upload/servers")["servers"]


def named(dashboard: Dashboard, name: str) -> dict[str, Any]:
    return next(s for s in servers(dashboard) if s["name"] == name)


def kept(dashboard: Dashboard) -> dict[str, Any]:
    return json.loads((dashboard.state / "upload_servers.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def no_servers(dashboard: Dashboard) -> Iterator[None]:
    yield
    for server in servers(dashboard):
        dashboard.post("/api/upload/servers/delete", {"id": server["id"]})
    dashboard.post("/api/upload/login", {"action": "disconnect"})


def add_sftp(page: Page, host: StandIn, archive: Path, name: str, password: str) -> None:
    page.open(SERVERS)
    page.open_dialog("server")
    page.fill("name", name)
    page.fill("host", "127.0.0.1")
    page.fill("port", str(host.port))
    page.fill("username", "alice")
    page.fill("basePath", remote_path(archive))
    page.fill("password", password)
    assert page.refusals() == {}
    page.done("server-save")
    page.wait_text(name, "main")


def edit(page: Page, dashboard: Dashboard, name: str) -> None:
    page.open(SERVERS)
    sid = named(dashboard, name)["id"]
    page.page.click(f"main [data-act=open][data-name=server][data-arg='{sid}']")
    page.wait_text("Edit the server", "#u5dialog")
    page.settle()


def a_session(page: Page, dashboard: Dashboard, experiment: Path) -> str:
    """The experiment's id, with at least one finished session that has data."""
    pid = dashboard.project("audit_scaffold")["id"]
    if not list((experiment / "data-rehearsal").rglob("manifest.yaml")):
        setup(page, dashboard, "simulate")
        put(page, "usubject", "u01")
        put(page, "uinitials", "AB")
        put(page, "trials", "1")
        switch(page, "headless", True)
        done = dashboard.wait_run(launch(page, dashboard)["id"])
        assert done["status"] == "completed", done["log"][-1500:]
    return pid


def job(page: Page) -> str:
    return page.page.locator(JOB).first.inner_text()


def wait_job(page: Page, text: str, timeout: float = 60) -> None:
    wait_for(lambda: text in job(page), f"the upload to say {text!r}", timeout)


def test_a_server_is_added_and_its_password_is_never_in_the_file(
    page: Page, dashboard: Dashboard, host: StandIn, archive: Path
) -> None:
    page.open(SERVERS)
    assert "No upload server yet" in page.text()
    add_sftp(page, host, archive, "Lab archive", PASSWORD)
    for again in (None, page.reload, "restart"):
        if again == "restart":
            page.forget()
            dashboard.restart()
            page.open(SERVERS)
        elif again:
            again()
            page.go(SERVERS)
        text = page.text()
        assert "Lab archive Default" in " ".join(text.split())
        assert f"alice@127.0.0.1:{host.port}:{remote_path(archive)}" in text
        assert "Saved: password" in text and PASSWORD not in page.page.content()
    file = dashboard.state / "upload_servers.json"
    raw = file.read_text(encoding="utf-8")
    assert PASSWORD not in raw
    server = next(iter(kept(dashboard)["servers"].values()))
    assert server["name"] == "Lab archive" and server["port"] == host.port
    assert server["basePath"] == remote_path(archive)
    assert server["sealed"]["password"].startswith("v1:")
    assert named(dashboard, "Lab archive")["hasPassword"] is True
    assert page.errors == [], page.errors


def test_a_server_that_cannot_be_is_refused_in_the_dialog(page: Page, dashboard: Dashboard) -> None:
    file = dashboard.state / "upload_servers.json"
    before = file.read_bytes() if file.exists() else None
    page.open(SERVERS)
    page.open_dialog("server")
    page.fill("host", "archive.example.org")
    page.fill("port", "70000")
    page.fill("username", "a b")
    page.page.click("#u5dialog [data-do='server-save']")
    page.settle()
    said = page.refusals()
    assert said["name"] == "Name is required."
    assert "1 to 65535" in said["port"] and "letters, digits" in said["username"]
    assert page.dialog_open() and servers(dashboard) == []
    # Cancel asks, since something was typed, and discards.
    page.close_dialog(discard=True)
    assert servers(dashboard) == []
    assert (file.read_bytes() if file.exists() else None) == before


def test_a_wrong_password_is_said_and_the_right_one_uploads(
    page: Page, dashboard: Dashboard, experiment: Path, host: StandIn, archive: Path
) -> None:
    pid = a_session(page, dashboard, experiment)
    add_sftp(page, host, archive, "Archive", "not the password")
    sid = named(dashboard, "Archive")["id"]
    # A host never seen: its fingerprint, to be trusted by hand.
    page.open(f"#/data?project={pid}")
    page.page.locator("main [data-act=do][data-do=upload]:visible").first.click()
    wait_job(page, "First connection to 127.0.0.1")
    assert "SHA256:" in job(page)
    page.page.get_by_role("button", name="Trust this host").click()
    wait_job(page, "The host refused the login with the saved password")
    assert "change it on the Servers page" in job(page)
    assert not any(archive.iterdir())
    # The right password, typed over the saved one.
    edit(page, dashboard, "Archive")
    assert "A password is saved" in page.dialog_text()
    page.fill("password", PASSWORD)
    page.done("server-save")
    page.pick(f"srv-{sid}", "Test connection")
    wait_for(lambda: "Connected to 127.0.0.1 as alice" in page.said(), "the test's answer", 30)
    # Preview, then the copy.
    page.open(f"#/data?project={pid}")
    page.page.locator("main [data-act=do][data-do=upload]:visible").first.click()
    wait_job(page, "to copy.")
    preview = job(page)
    assert f"{remote_path(archive)}/audit_scaffold-rehearsal" in preview
    assert "People registry" in preview and not any(archive.iterdir())
    page.page.get_by_role("button", name="Upload now").click()
    wait_job(page, "verified", 120)
    # What is there is what is here, byte for byte.
    there = archive / "audit_scaffold-rehearsal"
    copies = [f for f in there.rglob("*") if f.is_file()]
    assert any(f.name == "manifest.yaml" for f in copies), copies
    # The session's own files are compared byte for byte. The people registry
    # beside them is a snapshot of a database later sessions keep writing to.
    registry = {"experiment.sqlite3", "participants.tsv"}
    assert registry & {f.name for f in copies}
    for copy in copies:
        if copy.parent == there and copy.name in registry:
            continue
        file = experiment / "data-rehearsal" / copy.relative_to(there)
        assert (
            hashlib.sha256(copy.read_bytes()).digest() == hashlib.sha256(file.read_bytes()).digest()
        )
    assert not list(archive.rglob(".alhazen-partial/*"))
    assert (archive / "audit_scaffold" / "people").is_dir()
    receipts = list((experiment / "data-rehearsal" / "uploads").rglob("*.json"))
    # An upload stopped earlier in this folder keeps its own receipt beside this one.
    said = [
        json.loads(r.read_text(encoding="utf-8"))["status"]
        for r in receipts
        if "_shared" not in r.parts
    ]
    assert "verified" in said, said
    for again in (None, page.reload, "restart"):
        if again == "restart":
            page.forget()
            dashboard.restart()
            page.open()
        elif again:
            again()
        page.go(f"#/data?project={pid}")
        page.wait_text("Uploaded and verified", "main")
        assert "Archive" in page.text("#dataruns")
    # The password is kept across the restart, and the host is still trusted.
    page.open(SERVERS)
    page.pick(f"srv-{sid}", "Test connection")
    wait_for(lambda: "Connected to 127.0.0.1 as alice" in page.said(), "the test's answer", 30)
    assert page.errors == [], page.errors


def test_a_second_factor_is_asked_on_the_page_and_an_upload_stops_and_resumes(
    page: Page, dashboard: Dashboard, experiment: Path, archive: Path
) -> None:
    """A host that asks for a code after the saved password: a wrong code is said as
    such (the password was right), the right one connects. A long copy is stopped
    part way and the next upload finishes it."""
    pid = a_session(page, dashboard, experiment)
    run = next((experiment / "data-rehearsal").rglob("manifest.yaml")).parent
    big, chunk = run / "big.bin", os.urandom(1 << 20)
    with big.open("wb") as stream:
        for _ in range(300):
            stream.write(chunk)
    begin = "main [data-act=do][data-do=upload]:visible"
    box, answer = "main [data-up-box]:visible", "main .up-login input"
    try:
        with StandIn(code="246810", password=PASSWORD) as two_step:
            add_sftp(page, two_step, archive, "Two step", PASSWORD)
            page.open(f"#/data?project={pid}")
            page.page.locator(begin).first.click()
            wait_job(page, "First connection to 127.0.0.1")
            page.page.get_by_role("button", name="Trust this host").click()
            wait_job(page, "Second factor")
            page.page.fill(answer, "000000")
            page.page.get_by_role("button", name="Continue").click()
            wait_job(page, "The host refused the answer to")
            assert "Second factor" in job(page) and "saved password" not in job(page), job(page)
            page.page.get_by_role("button", name="Connect to 127.0.0.1").click()
            wait_job(page, "Enter a passcode")
            page.page.fill(answer, "246810")
            page.page.get_by_role("button", name="Continue").click()
            wait_job(page, "to copy.")
            page.page.get_by_role("button", name="Upload now").click()
            page.page.wait_for_selector("main .up-stop")
            page.page.click("main .up-stop")
            wait_job(page, "the next upload resumes")
            assert " stopped. A receipt is kept with each session." in job(page), job(page)
            assert not list(archive.rglob("big.bin"))
            # Again: it finishes, and what is there is what is here.
            page.reload()
            page.go(f"#/data?project={pid}")
            page.page.locator(begin).first.click()
            wait_for(
                lambda: "to copy." in page.page.locator(box).last.inner_text(), "the preview", 60
            )
            page.page.get_by_role("button", name="Upload now").click()
            wait_job(page, "verified", 240)
            copy = next(archive.rglob("big.bin"))
            assert (
                hashlib.sha256(copy.read_bytes()).digest() == hashlib.sha256(chunk * 300).digest()
            )
            assert not list(archive.rglob(".alhazen-partial/*"))
            assert page.errors == [], page.errors
    finally:
        big.unlink()


def test_a_folder_server_is_the_default_then_removed(
    page: Page, dashboard: Dashboard, host: StandIn, archive: Path, tmp_path: Path
) -> None:
    add_sftp(page, host, archive, "First", PASSWORD)
    folder = tmp_path / "Disque de sauvegarde"
    folder.mkdir()
    page.open_dialog("server")
    page.fill("name", "Backup disk")
    page.choose("protocol", "A folder here")
    page.type_path("localPath", str(folder))
    assert page.refusals() == {}
    page.done("server-save")
    page.wait_text("Backup disk", "main")
    backup = named(dashboard, "Backup disk")
    assert backup["protocol"] == "local" and Path(backup["localPath"]) == folder
    assert kept(dashboard)["default"] == named(dashboard, "First")["id"]
    page.pick(f"srv-{backup['id']}", "Test connection")
    wait_for(lambda: page.said() != "", "the test's answer", 30)
    assert "not" not in page.said().lower(), page.said()
    page.pick(f"srv-{backup['id']}", "Use by default")
    wait_for(lambda: kept(dashboard)["default"] == backup["id"], "the default to change")
    page.reload()
    page.go(SERVERS)
    assert "Backup disk Default" in " ".join(page.text().split())
    # Remove asks; Keep it keeps.
    page.pick(f"srv-{backup['id']}", "Remove")
    assert "Nothing on the server is deleted" in page.dialog_text()
    page.close_dialog(discard=False)
    assert backup["id"] in kept(dashboard)["servers"]
    page.pick(f"srv-{backup['id']}", "Remove")
    page.done("server-delete")
    assert [s["name"] for s in servers(dashboard)] == ["First"]
    assert backup["id"] not in kept(dashboard)["servers"]
    page.forget()
    dashboard.restart()
    page.open(SERVERS)
    assert "Backup disk" not in page.text() and "First Default" in " ".join(page.text().split())
    assert page.errors == [], page.errors


def test_every_session_not_yet_uploaded_is_copied_at_once(
    page: Page, dashboard: Dashboard, experiment: Path, tmp_path: Path
) -> None:
    pid = dashboard.project("audit_scaffold")["id"]
    for subject in ("w01", "w02"):
        setup(page, dashboard, "simulate")
        put(page, "usubject", subject)
        put(page, "uinitials", "AB")
        put(page, "trials", "1")
        switch(page, "headless", True)
        done = dashboard.wait_run(launch(page, dashboard)["id"])
        assert done["status"] == "completed", done["log"][-1500:]
    # A folder so deep that Windows could not write the copies is refused with the
    # reason, before anything is written; a folder with room takes every session.
    deep = tmp_path / "profond"
    deep = deep.with_name("profond".ljust(200 - len(str(deep)) + 7, "x"))
    deep.mkdir()
    folder = Path(tempfile.mkdtemp(prefix="Disque de sauvegarde "))
    disks = (("Deep disk", deep), ("Backup disk", folder))
    for name, where in disks:
        page.open(SERVERS)
        page.open_dialog("server")
        page.fill("name", name)
        page.choose("protocol", "A folder here")
        page.type_path("localPath", str(where))
        page.done("server-save")
    try:
        for name, where in disks:
            if where is deep and windows_path_limit() is None:
                continue
            # Upload all goes to the default server, which its plan names.
            sid = named(dashboard, name)["id"]
            if kept(dashboard)["default"] != sid:
                page.open(SERVERS)
                page.pick(f"srv-{sid}", "Use by default")
                wait_for(lambda s=sid: kept(dashboard)["default"] == s, "the default to change")
            page.open(f"#/data?project={pid}")
            page.page.click("main [data-act=do][data-do=upload-all]")
            wait_job(page, "to copy.")
            assert name in job(page) or str(where) in job(page), job(page)
            page.page.get_by_role("button", name="Upload now").click()
            if where is deep:
                wait_job(page, "too long for this computer", 120)
                assert "LongPathsEnabled" in job(page) and "Nothing was copied" in job(page)
                assert not any(deep.iterdir())
                continue
            wait_job(page, "verified", 180)
            here = experiment / "data-rehearsal"
            there = folder / "audit_scaffold-rehearsal"
            for subject in ("w01", "w02"):
                manifest = next(here.rglob(f"sub-{subject}/**/manifest.yaml"))
                copy = there / manifest.relative_to(here)
                assert copy.read_bytes() == manifest.read_bytes()
            # Nothing is left to upload: the key is gone, here and after a reload.
            page.reload()
            page.go(f"#/data?project={pid}")
            page.wait_text("Uploaded and verified", "main")
            assert page.page.locator("main [data-do=upload-all]").count() == 0
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    assert page.errors == [], page.errors


def test_tables_are_pooled_filtered_sorted_and_downloaded(
    page: Page, dashboard: Dashboard, experiment: Path
) -> None:
    pid = a_session(page, dashboard, experiment)
    page.open(f"#/data?project={pid}")
    page.page.wait_for_selector("#dataruns [data-pool-run]")
    assert page.page.locator("[data-act=pool-load]").is_disabled()
    page.page.click("main [data-act=pool-all]")
    shown = page.page.locator("#dataruns [data-pool-run]").count()
    assert page.page.locator("#dataruns [data-pool-run]:checked").count() == shown >= 1
    page.page.click("main [data-act=pool-load]")
    page.page.wait_for_selector("[data-pool-table] tbody tr")
    rows = sum(
        len(f.read_text(encoding="utf-8").splitlines()) - 1
        for f in (experiment / "data-rehearsal").rglob("*_trials.csv")
    )
    assert page.text("[data-pool-count]") == f"{rows:,} of {rows:,} rows"
    with page.page.expect_download() as got:
        page.page.click("main [data-do=pool-csv]")
    assert got.value.suggested_filename == "audit_scaffold_trials_pooled.csv"
    table = list(csv.reader(io.StringIO(Path(got.value.path()).read_text(encoding="utf-8"))))
    assert len(table) == rows + 1
    page.page.click("[data-act=pool-sort][data-arg='0']")
    assert page.page.locator("[data-pool-table] th").first.get_attribute("aria-sort") == "ascending"
    page.page.fill("[data-pool-filter]", "no row holds this")
    page.settle()
    assert page.text("[data-pool-count]") == f"0 of {rows:,} rows"
    assert "No row matches the filter." in page.text("[data-pool-note]")
    page.page.click("main [data-act=pool-none]")
    assert page.page.locator("#dataruns [data-pool-run]:checked").count() == 0
    assert page.page.locator("[data-act=pool-load]").is_disabled()
    assert page.errors == [], page.errors
