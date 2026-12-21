"""A dashboard connected to a library: connecting, the copies, downloading
and uploading an experiment, the account, the assistant, and disconnecting.
The platform is a stand-in on this machine (stand_in_platform.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from dashboard_e2e import COVER, DIALOG, Dashboard, Page, wait_for
from stand_in_platform import TOKEN, Platform

from alhazen.cli.workspace_library import find_uv

UV = find_uv() or "uv"
RUN = "print('a stand-in experiment')\n"
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def platform(browser: object) -> Iterator[Platform]:
    """One for each browser, as the dashboard and the person's folder are."""
    made = Platform()
    yield made
    made.close()


@pytest.fixture(scope="module")
def rig_home(browser: object, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("home") / "Utilisateur d\u00e9mo"


@pytest.fixture(scope="module")
def connected(
    browser: object,
    tmp_path_factory: pytest.TempPathFactory,
    experiment: Path,
    rig_home: Path,
) -> Iterator[Dashboard]:
    """A dashboard of its own, whose person's folder is a throwaway: a
    library's copies are written under it."""
    rig_home.mkdir(parents=True)
    state = tmp_path_factory.mktemp("state") / "Avec biblioth\u00e8que"
    dash = Dashboard(state, env={"USERPROFILE": str(rig_home), "HOME": str(rig_home), "UV": UV})
    dash.start()
    dash.post("/api/manage/register", {"path": str(experiment), "python": ""})
    dash.add_rig("alhazen/mac", default=True)
    yield dash
    dash.stop()


@pytest.fixture
def page(request: pytest.FixtureRequest, browser: object, connected: Dashboard) -> Iterator[Page]:
    opened = Page(browser, connected)
    yield opened
    opened.close(None)


LOCKED = """[project]
name = "{name}"
version = "0.1.0"
requires-python = "=={python}.*"
dependencies = ["alhazen-vision @ {repo}"]
"""
EXPERIMENTS = "#/settings/experiments"
REFRESH = "main [data-do='library-refresh']"


def copy_text(page: Page, copy: str) -> str:
    return page.text(f"main [data-copy='{copy}']")


def library_file(dash: Dashboard) -> dict:
    return json.loads((dash.state / "library.json").read_text(encoding="utf-8"))


def test_before_a_library_is_connected_every_page_says_so(page: Page, connected: Dashboard) -> None:
    page.open(EXPERIMENTS)
    assert "Not connected to a library." in page.text()
    page.open("#/settings/account")
    assert "No library is connected" in page.text()
    page.open("#/settings/rigs")
    assert "Not connected to a platform" in page.text("[data-syncline]")
    page.open("#/settings/servers")
    assert "No library is connected" in page.text("[data-syncline]")
    assert not (connected.state / "library.json").exists()


def test_a_wrong_token_or_address_is_refused_and_nothing_is_saved(
    page: Page, connected: Dashboard, platform: Platform
) -> None:
    page.open(EXPERIMENTS)
    page.open_dialog("library-connect")
    page.fill("url", platform.url)
    page.fill("token", "wrong")
    page.do("library-connect")
    page.wait_text("refused this dashboard's token", DIALOG)
    assert page.value("url") == platform.url, "the typed address stays"
    # A remote platform is only spoken to over HTTPS: a token is not sent in the clear.
    page.fill("url", "http://platform.example.org")
    page.fill("token", TOKEN)
    page.do("library-connect")
    page.wait_text("https", DIALOG)
    # Nothing answers at this address.
    page.fill("url", "http://127.0.0.1:9")
    page.do("library-connect")
    page.wait_text("cannot be reached. Check the address", DIALOG, timeout=40)
    page.close_dialog()
    assert not (connected.state / "library.json").exists()
    assert "Not connected to a library." in page.text()
    page.errors.clear()  # the refusals above, as the browser's console says them


def test_connecting_is_kept_and_every_page_says_where_it_stands(
    page: Page, connected: Dashboard, platform: Platform
) -> None:
    page.open(EXPERIMENTS)
    page.open_dialog("library-connect")
    page.fill("url", platform.url)
    page.fill("token", TOKEN)
    page.fill("label", "Stand-in")
    page.done("library-connect")
    page.wait_text("Connected to Stand-in")
    kept = library_file(connected)
    assert kept["url"] == platform.url and kept["label"] == "Stand-in", kept
    assert TOKEN not in page.page.content(), "the token is never shown again"

    def everywhere() -> None:
        page.open(EXPERIMENTS)
        page.wait_text("Connected to Stand-in")
        assert "An Example, owner" in page.text()
        # The rig configs and the servers sync at once with the new library, so
        # neither page still says there is none.
        page.open("#/settings/rigs")
        page.wait_text("does not keep rig configs yet", "[data-syncline]")
        page.open("#/settings/servers")
        page.wait_text("keeps no upload servers", "[data-syncline]")
        page.open("#/settings/account")
        page.wait_text("someone@example.org")
        text = page.text()
        for said in ("Stand-in", "stand-in rig", "rig token", "example (model-1)", "owner"):
            assert said in text, said

    everywhere()
    # What the platform should not have sent is not passed on to the page.
    assert "sk-must-not-be-shown" not in json.dumps(connected.get("/api/account"))
    page.page.click("main [data-do='account-refresh']")
    page.reload()
    everywhere()
    connected.restart()
    everywhere()
    page.errors.clear()  # the restart, as the browser's console says it


def test_a_copy_is_downloaded_set_up_and_registered(
    page: Page, connected: Dashboard, platform: Platform, rig_home: Path
) -> None:
    project = LOCKED.format(
        name="dots",
        python=f"{sys.version_info.major}.{sys.version_info.minor}",
        repo=REPO.as_uri(),
    )
    # uv writes the way to a local package relative to the lockfile, so the lock
    # is made as deep under the person's folder as the copy will be written.
    twin = rig_home / "locking" / "dots-1"
    twin.mkdir(parents=True)
    (twin / "pyproject.toml").write_text(project, encoding="utf-8")
    subprocess.run([UV, "lock"], cwd=twin, check=True, capture_output=True)
    files = {"run.py": RUN, "pyproject.toml": project}
    lock = (twin / "uv.lock").read_text(encoding="utf-8")
    platform.add_copy("dots-1", "Dots", {**files, "uv.lock": lock}, "b1")
    platform.add_copy("nolock-1", "No lock", files, "b1")
    page.open(EXPERIMENTS)
    page.page.click(REFRESH)
    page.wait_text("Not downloaded", "main [data-copy='dots-1']")
    page.act("do", "dots-1", "main [data-copy='dots-1']")
    page.act("do", "nolock-1", "main [data-copy='nolock-1']")
    wait_for(
        lambda: (
            "On this machine" in copy_text(page, "dots-1")
            and "failed" in copy_text(page, "nolock-1")
        ),
        "the two downloads end",
        timeout=400,
    )
    copies = rig_home / "alhazen-experiments"
    assert "not set up" not in copy_text(page, "dots-1")
    assert (copies / "dots-1" / "run.py").read_text(encoding="utf-8") == RUN
    assert (copies / "dots-1" / ".venv").is_dir()
    marker = json.loads((copies / "dots-1" / ".alhazen-hub" / "source.json").read_text("utf-8"))
    assert marker["bundle"] == "b1" and marker["files"] == ["pyproject.toml", "run.py", "uv.lock"]
    listed = {p["title"]: p for p in connected.projects()}
    assert Path(listed["dots"]["path"]) == copies / "dots-1" and listed["dots"]["available"]
    # A copy with no lockfile is written, and the reason its environment was not
    # built is said with what uv said; nothing half-registered is left behind.
    failed = copy_text(page, "nolock-1")
    assert "Unable to find lockfile" in failed and "Set up" in failed
    assert (copies / "nolock-1" / "run.py").is_file()
    assert "No lock" not in listed
    connected.restart()
    page.open(EXPERIMENTS)
    page.wait_text("On this machine", "main [data-copy='dots-1']")
    page.errors.clear()


def test_a_newer_revision_updates_the_files_and_asks_before_touching_data(
    page: Page, connected: Dashboard, platform: Platform, rig_home: Path
) -> None:
    folder = rig_home / "alhazen-experiments" / "dots-1"
    files = {
        name: (folder / name).read_text(encoding="utf-8") for name in ("pyproject.toml", "uv.lock")
    }
    platform.add_copy("dots-1", "Dots", {**files, "run.py": RUN + "# second\n"}, "b2")
    page.open(EXPERIMENTS)
    page.page.click(REFRESH)
    page.wait_text("Newer revision in the library", "main [data-copy='dots-1']")
    page.act("do", "dots-1", "main [data-copy='dots-1']")
    wait_for(lambda: "On this machine" in copy_text(page, "dots-1"), "the update ends", 300)
    assert (folder / "run.py").read_text(encoding="utf-8").endswith("# second\n")
    # With a session's data in the folder, the page asks first; keeping leaves it.
    run = folder / "data" / "sub-01" / "ses-01"
    run.mkdir(parents=True)
    (run / "session.json").write_text("{}", encoding="utf-8")
    platform.add_copy("dots-1", "Dots", {**files, "run.py": RUN + "# third\n"}, "b3")
    page.page.click(REFRESH)
    page.wait_text("Keep as it is", "main [data-copy='dots-1']")
    assert "1 saved session" in copy_text(page, "dots-1")
    page.act("lib-keep", "dots-1")
    assert "Keep as it is" not in copy_text(page, "dots-1")
    assert (folder / "run.py").read_text(encoding="utf-8").endswith("# second\n")
    page.reload()
    page.wait_text("Keep as it is", "main [data-copy='dots-1']")
    page.page.click("main [data-copy='dots-1'] [data-do='library-download'][data-replace]")
    wait_for(lambda: "On this machine" in copy_text(page, "dots-1"), "the update ends", 300)
    assert (folder / "run.py").read_text(encoding="utf-8").endswith("# third\n")
    assert (run / "session.json").is_file(), "the data stays"


def test_an_experiment_is_uploaded_without_its_data_or_environment(
    page: Page, connected: Dashboard, platform: Platform
) -> None:
    page.open(EXPERIMENTS)
    page.page.click("main [data-do='open-project']:has-text('audit_scaffold')")
    page.wait_text("audit_scaffold", "header")
    page.go(EXPERIMENTS)
    page.page.click("main [data-do='library-upload-open']")
    page.wait_text("A private listing only you can see.", DIALOG, timeout=60)
    COVER["dialogs"].add("library-upload")
    page.done("library-upload")
    wait_for(lambda: len(platform.uploads) == 1, "the upload reaches the platform", 120)
    names = platform.uploads[0]["names"]
    assert any(n.endswith("run.py") for n in names), names
    for kept_here in (".venv/", "/data/", "__pycache__", ".git/"):
        assert not any(kept_here in n for n in names), (kept_here, names)
    page.wait_text("Uploaded to Stand-in as v0.1.1. Only you can see it.", timeout=60)
    page.wait_text("In your library")
    connected.restart()
    page.open(EXPERIMENTS)
    page.page.click("main [data-do='open-project']:has-text('audit_scaffold')")
    page.wait_text("audit_scaffold", "header")
    page.go(EXPERIMENTS)
    page.wait_text("In your library")
    page.errors.clear()
    # A platform that takes no uploads: the dialog says so, and offers none.
    platform.takes_uploads = False
    page.page.click(REFRESH)
    page.settle(1500)
    page.page.click("main [data-do='library-upload-open']")
    page.settle(1500)
    assert not page.page.locator(f"{DIALOG} [data-do='library-upload']").count()
    said = page.dialog_text()
    page.close_dialog()
    platform.takes_uploads = True
    page.page.click(REFRESH)
    assert len(platform.uploads) == 1, said


def test_ask_ai_answers_through_the_platform_and_says_a_refusal(
    page: Page, platform: Platform
) -> None:
    page.open("#/setup")
    page.page.click("header [data-name='ai']")
    page.page.wait_for_selector(DIALOG)
    COVER["dialogs"].add("ai")
    question = f"{DIALOG} [name=ai-q]"
    page.page.fill(question, "what is this?")
    page.act("ai-ask", within=DIALOG)
    page.wait_text("You asked: what is this?", DIALOG, timeout=40)
    assert platform.chats[-1]["messages"][-1]["text"] == "what is this?"
    page.page.fill(question, "refuse me")
    page.act("ai-ask", within=DIALOG)
    page.wait_text("the monthly limit is reached", DIALOG, timeout=40)
    page.act("ai-new", within=DIALOG)
    assert "You asked" not in page.dialog_text()
    page.close_dialog()
    page.errors.clear()  # the refusal, as the browser's console says it


def test_a_platform_that_stops_answering_is_said_and_nothing_is_lost(
    page: Page, connected: Dashboard, platform: Platform
) -> None:
    platform.down = True
    try:
        page.open(EXPERIMENTS)
        page.page.click(REFRESH)
        page.wait_text("Not reached", timeout=40)
        assert "Dots" in page.text(), "the copies read before are still listed"
    finally:
        platform.down = False
    page.page.click(REFRESH)
    page.wait_text("Connected to Stand-in", timeout=40)
    page.errors.clear()


def test_disconnecting_forgets_the_library_and_keeps_the_folders(
    page: Page, connected: Dashboard, rig_home: Path
) -> None:
    page.open(EXPERIMENTS)
    page.page.click("main [data-menu='library']")
    page.open_dialog("library-connect", within="body")
    page.done("library-disconnect")
    page.wait_text("Not connected to a library.")
    assert not (connected.state / "library.json").exists()
    assert (rig_home / "alhazen-experiments" / "dots-1" / "run.py").is_file()
    assert "dots" in {p["title"] for p in connected.projects()}

    def nowhere() -> None:
        page.open("#/settings/rigs")
        page.wait_text("Not connected to a platform", "[data-syncline]")
        page.open("#/settings/servers")
        page.wait_text("No library is connected", "[data-syncline]")
        page.open("#/settings/account")
        page.wait_text("No library is connected")

    nowhere()
    connected.restart()
    nowhere()
    page.errors.clear()
