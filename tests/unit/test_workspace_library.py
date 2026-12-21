"""The dashboard's library (alhazen.cli.workspace_library): copies listed from the
platform, downloaded on demand after a disk check, built and registered."""

from __future__ import annotations

import hashlib
import json
import platform
from pathlib import Path
from typing import Any

import pytest
from tests.unit.client_support import experiment, zip_of

from alhazen.cli import workspace_library
from alhazen.cli.workspace_library import Library
from alhazen.platform_client import library
from alhazen.platform_client.library import LibraryError, LibrarySource


class FakeWorkspace:
    """The two things the library uses: the registered projects and add()."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.projects: list[dict[str, Any]] = []
        self.added: list[str] = []

    def add(self, path: str, python: str = "") -> dict[str, Any]:
        root = Path(path).resolve()
        self.added.append(str(root))
        project = {
            "id": hashlib.sha256(str(root).encode()).hexdigest()[:16],
            "path": str(root),
            "name": root.name,
            "title": "Dots",
        }
        self.projects = [p for p in self.projects if p["id"] != project["id"]] + [project]
        return project


class FakeClient:
    def __init__(self, forks: dict[str, Any], archives: dict[str, bytes]):
        self._forks, self._archives, self.downloads = forks, archives, 0

    def __call__(self, source: LibrarySource) -> FakeClient:
        return self

    def forks(self) -> dict[str, Any]:
        return self._forks

    def archive(self, handle: str) -> bytes:
        self.downloads += 1
        return self._archives[handle]


def fork(fid: str, bundle: str) -> dict[str, Any]:
    return {
        "title": "Dots",
        "origin": {"title": "Dots", "publisherName": "Lab"},
        "head": {"id": bundle, "path": f"F~{fid}~{bundle}"},
        "updatedAt": 1,
    }


@pytest.fixture()
def setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    state = tmp_path / "state"
    state.mkdir()
    library.save_source(
        state,
        LibrarySource(
            url="https://mana.example/svc", token="t", label="Mana", copies=tmp_path / "copies"
        ),
    )
    ws = FakeWorkspace(state)
    client = FakeClient(
        {"dots-1": fork("dots-1", "b1")}, {"F~dots-1~b1": zip_of(experiment(), top="dots-1")}
    )
    synced: list[tuple[Path, list[str]]] = []

    def sync(root: Path, extras: list[str], log: Path) -> None:
        (root / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
        (root / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
        synced.append((root, extras))

    lib = Library(ws, client_factory=client, sync=sync)
    return lib, ws, client, synced, tmp_path / "copies"


def wait(lib: Library) -> None:
    lib.close(timeout=10)


def test_without_a_connection_the_page_shows_nothing(tmp_path: Path):
    assert Library(FakeWorkspace(tmp_path)).get() == {"configured": False, "items": []}


def test_a_copy_not_on_disk_is_listed_as_not_downloaded(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    page = lib.refresh()
    (item,) = page["items"]
    assert item["disk"]["state"] == "absent" and item["project"] is None
    assert page["source"]["origin"] == "https://mana.example" and "svc" not in str(page["source"])
    assert client.downloads == 0 and ws.added == []


def test_download_writes_builds_and_registers(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    lib.refresh()
    lib.download("dots-1")
    wait(lib)
    (item,) = lib.get()["items"]
    assert item["job"]["status"] == "done", item["job"]
    assert item["disk"]["state"] == "current" and item["project"]
    assert ws.added == [str((copies / "dots-1").resolve())]
    assert synced == [(copies / "dots-1", [])]  # the fixture experiment declares no psychopy extra


def test_a_second_download_of_a_current_copy_fetches_nothing(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    lib.refresh()
    lib.download("dots-1")
    wait(lib)
    lib.download("dots-1")
    wait(lib)
    assert client.downloads == 1 and len(synced) == 1
    assert "Already on this machine" in lib.get()["items"][0]["job"]["message"]


def test_a_newer_revision_beside_data_waits_for_an_answer(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    lib.refresh()
    lib.download("dots-1")
    wait(lib)
    run = copies / "dots-1" / "data" / "v1" / "sub-01" / "ses-01"
    run.mkdir(parents=True)
    (run / "session.json").write_text("{}", encoding="utf-8")
    client._forks = {"dots-1": fork("dots-1", "b2")}
    client._archives["F~dots-1~b2"] = zip_of(
        experiment(**{"configs/task.yaml": b"n_trials: 3\n"}), top="dots-1"
    )
    lib.refresh()
    assert lib.get()["items"][0]["disk"]["state"] == "outdated"
    lib.download("dots-1")
    wait(lib)
    job = lib.get()["items"][0]["job"]
    assert job["status"] == "conflict" and "1 saved session" in job["message"]
    lib.download("dots-1", replace=True)
    wait(lib)
    item = lib.get()["items"][0]
    assert item["job"]["status"] == "done" and item["disk"]["state"] == "current"
    assert item["disk"]["data"]["sessions"] == 1


def test_a_copy_on_disk_with_data_is_registered_on_refresh(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    root = copies / "dots-1"
    library.write_copy(
        root,
        client._archives["F~dots-1~b1"],
        copy_id="dots-1",
        bundle_id="b1",
        title="Dots",
        source="x",
    )
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    run = root / "data" / "v1" / "s" / "1"
    run.mkdir(parents=True)
    (run / "session.json").write_text("{}", encoding="utf-8")
    lib.refresh()
    assert ws.added == [str(root.resolve())]
    assert lib.get()["items"][0]["project"]


def test_an_unreachable_platform_keeps_the_last_list_and_says_why(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    lib.refresh()

    def down() -> dict[str, Any]:
        raise LibraryError("Mana cannot be reached: timed out")

    client.forks = down  # type: ignore[method-assign]
    with pytest.raises(LibraryError):
        lib.refresh()
    page = lib.get()
    assert page["error"] == "Mana cannot be reached: timed out" and len(page["items"]) == 1


def test_a_failed_build_is_reported(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup

    def broken(root: Path, extras: list[str], log: Path) -> None:
        raise LibraryError("Building the environment failed: no solution")

    lib._sync = broken
    lib.refresh()
    lib.download("dots-1")
    wait(lib)
    job = lib.get()["items"][0]["job"]
    assert job["status"] == "failed" and "no solution" in job["message"] and ws.added == []


def test_declared_extras_are_only_those_the_experiment_has(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="x"\n[project.optional-dependencies]\npsychopy=["psychopy"]\n',
        encoding="utf-8",
    )
    assert workspace_library.declared_extras(tmp_path, ("psychopy", "nidaq")) == ["psychopy"]
    assert workspace_library.declared_extras(tmp_path / "missing", ("psychopy",)) == []


def test_the_command_line_connects_from_a_local_platform_url(tmp_path: Path, capsys):  # type: ignore[no-untyped-def]
    import argparse

    parser = argparse.ArgumentParser()
    workspace_library.add_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(
        [
            "library",
            "connect",
            "http://127.0.0.1:9/#token=abc",
            "--state-dir",
            str(tmp_path),
            "--copies",
            str(tmp_path / "c"),
        ]
    )
    assert workspace_library.run(args) == 0
    saved = library.load_source(tmp_path)
    assert saved.auth == "alhazen-token" and saved.token == "abc"
    assert "abc" not in capsys.readouterr().out


# ---------------------------------------------------------------- the list appears by itself
def test_a_connection_written_while_the_page_is_open_is_read_in_the_background(tmp_path: Path):
    """Mana's kit writes library.json after the page has loaded: the next poll starts a read,
    says it is reading, and the one after lists the copies (no Refresh needed)."""
    state = tmp_path / "state"
    state.mkdir()
    client = FakeClient({"dots-1": fork("dots-1", "b1")}, {})
    lib = Library(FakeWorkspace(state), client_factory=client, sync=lambda *a: None)
    assert lib.get() == {"configured": False, "items": []}
    library.save_source(
        state, LibrarySource(url="https://mana.example/svc", token="t", copies=tmp_path / "c")
    )
    first = lib.get()
    assert first["configured"] and first["refreshing"] is True and first["items"] == []
    wait(lib)
    page = lib.get()
    assert page["refreshing"] is False and [x["id"] for x in page["items"]] == ["dots-1"]


def test_a_changed_connection_drops_the_old_list_and_reads_again(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    lib.refresh()
    assert len(lib.get()["items"]) == 1
    client._forks = {"other-2": fork("other-2", "b9")}
    library.save_source(
        lib.directory,
        LibrarySource(url="https://other.example/svc", token="t2", copies=copies),
    )
    assert lib.get()["items"] == []  # the old list belongs to the old connection
    wait(lib)
    assert [x["id"] for x in lib.get()["items"]] == ["other-2"]


def test_a_failed_background_read_is_shown_not_swallowed(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup

    def broken() -> dict[str, Any]:
        raise RuntimeError("socket closed")

    client.forks = broken  # type: ignore[method-assign]
    assert lib.get()["refreshing"] is True
    wait(lib)
    page = lib.get()
    assert page["refreshing"] is False and "socket closed" in page["error"]
    assert lib.get()["refreshing"] is False  # not retried on every poll


@pytest.mark.parametrize("wall_jump", [3600, -3600])
@pytest.mark.parametrize("background", [False, True])
def test_failed_read_retries_by_elapsed_time_not_wall_clock(
    setup, monkeypatch, wall_jump, background
):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    wall, elapsed = 10_000.0, 100.0
    monkeypatch.setattr(workspace_library.time, "time", lambda: wall)
    monkeypatch.setattr(workspace_library.time, "monotonic", lambda: elapsed)
    attempts = []

    def broken() -> dict[str, Any]:
        attempts.append(elapsed)
        raise LibraryError("Platform unavailable")

    client.forks = broken  # type: ignore[method-assign]
    if background:
        lib.get()
        wait(lib)
    else:
        assert lib._due(lib.source())
        with pytest.raises(LibraryError, match="Platform unavailable"):
            lib.refresh()
    assert len(attempts) == 1

    wall += wall_jump
    elapsed += workspace_library.RETRY_S / 2
    lib.get()
    wait(lib)
    assert len(attempts) == 1

    elapsed += workspace_library.RETRY_S
    lib.get()
    wait(lib)
    assert len(attempts) == 2


def test_the_page_connects_with_a_token_checked_before_it_is_saved(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    client = FakeClient({"dots-1": fork("dots-1", "b1")}, {})
    lib = Library(FakeWorkspace(state), client_factory=client, sync=lambda *a: None)
    page = lib.connect("https://lab.example/platform/", "alm_x", "Lab")
    assert page["source"]["label"] == "Lab" and [x["id"] for x in page["items"]] == ["dots-1"]
    saved = library.load_source(state)
    assert saved.url == "https://lab.example/platform" and saved.auth == "bearer"

    def refused() -> dict[str, Any]:
        raise LibraryError("Lab refused this dashboard's token (401)")

    client.forks = refused  # type: ignore[method-assign]
    with pytest.raises(LibraryError):
        lib.connect("https://evil.example", "alm_wrong")
    assert library.load_source(state).url == "https://lab.example/platform"  # kept


def test_closing_reports_the_sessions_and_the_jobs(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    library.save_source(
        state,
        LibrarySource(
            url="https://mana.example/svc",
            token="t",
            copies=tmp_path / "c",
            machine="Booth 2",
            run_jobs=("1792455795541",),
        ),
    )
    sent: list[dict[str, Any]] = []

    class Reporting(FakeClient):
        def report(self, event: dict[str, Any]) -> dict[str, Any]:
            sent.append(event)
            return {"ok": True}

    lib = Library(FakeWorkspace(state), client_factory=Reporting({}, {}), sync=lambda *a: None)
    sessions = [{"experiment": "Dots", "task": "main", "outcomes": {"CORRECT": 3}}]
    message = lib.report_closed(
        started="2026-10-19T10:00:00+00:00", sessions=sessions, reason="shut down from the page"
    )
    assert "Told Library the dashboard closed (1 session" in message
    (event,) = sent
    assert event["event"] == "dashboard-closed" and event["machine"] == "Booth 2"
    assert event["jobs"] == ["1792455795541"] and event["sessions"] == sessions
    assert (state / "library" / "reports.log").read_text(encoding="utf-8").count("\n") == 1


def test_closing_never_waits_long_for_a_platform_that_hangs(tmp_path: Path):
    import threading
    import time as _time

    state = tmp_path / "state"
    state.mkdir()
    library.save_source(
        state, LibrarySource(url="https://mana.example/svc", token="t", copies=tmp_path / "c")
    )
    release = threading.Event()

    class Hanging(FakeClient):
        def report(self, event: dict[str, Any]) -> dict[str, Any]:
            release.wait(30)
            return {}

    lib = Library(FakeWorkspace(state), client_factory=Hanging({}, {}), sync=lambda *a: None)
    t0 = _time.monotonic()
    message = lib.report_closed(started="x", sessions=[], reason="r", timeout=0.2)
    release.set()
    assert _time.monotonic() - t0 < 3 and "did not answer" in message


def test_closing_without_a_library_says_nothing(tmp_path: Path):
    lib = Library(FakeWorkspace(tmp_path))
    assert lib.report_closed(started="x", sessions=[], reason="r") == ""


def test_session_summaries_read_the_runs_and_their_last_console_line(tmp_path: Path):
    import threading

    class Runs:
        directory = tmp_path
        lock = threading.Lock()
        runs = {
            "r1": {
                "id": "r1",
                "name": "dots",
                "task": "main",
                "mode": "run",
                "started": "2026-10-19T10:05:00+00:00",
                "finished": "2026-10-19T10:20:00+00:00",
                "status": "completed",
                "cwd": str(tmp_path / "copy"),
            },
            "r0": {
                "id": "r0",
                "name": "dots",
                "task": "main",
                "mode": "run",
                "started": "2026-10-18T09:00:00+00:00",
                "finished": None,
                "status": "completed",
                "cwd": str(tmp_path / "copy"),
            },
        }

    (tmp_path / "runs" / "r1").mkdir(parents=True)
    (tmp_path / "runs" / "r1" / "console.log").write_text(
        "INFO running main\nINFO session end: complete — 12 trials served, 10 rows recorded "
        "(CORRECT 7, WRONG 3)\n",
        encoding="utf-8",
    )
    (tmp_path / "copy" / ".alhazen-hub").mkdir(parents=True)
    (tmp_path / "copy" / ".alhazen-hub" / "source.json").write_text(
        json.dumps({"schema": 1, "id": "dots-1", "bundle": "b1"}), encoding="utf-8"
    )
    (only,) = workspace_library.session_summaries(Runs(), "2026-10-19T10:00:00+00:00")
    assert only["copy"] == "dots-1" and only["revision"] == "b1" and only["session"] == "complete"
    assert only["outcomes"] == {"CORRECT": 7, "WRONG": 3} and only["task"] == "main"


def test_the_command_line_takes_a_machine_token_and_a_name(tmp_path: Path):
    import argparse

    parser = argparse.ArgumentParser()
    workspace_library.add_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(
        [
            "library",
            "connect",
            "https://lab.example/platform",
            "--token",
            "alm_abc",
            "--machine",
            "Booth 2",
            "--state-dir",
            str(tmp_path),
        ]
    )
    assert workspace_library.run(args) == 0
    saved = library.load_source(tmp_path)
    assert saved.auth == "bearer" and saved.token == "alm_abc" and saved.machine == "Booth 2"


# ---------------------------------------------------------------- the AI assistant (3.9)
class AIClient(FakeClient):
    """A platform client whose AI answers are scripted; a None status means 404."""

    def __init__(self, status: Any, reply: Any = None):
        super().__init__({}, {})
        self.status, self.reply, self.chats = status, reply, []

    def ai_status(self) -> dict[str, Any]:
        if self.status is None:
            raise library.AIUnsupported("Mana has no AI assistant (it needs alhazen 3.9 or newer)")
        if isinstance(self.status, Exception):
            raise self.status
        return self.status

    def ai_chat(self, messages, context):  # type: ignore[no-untyped-def]
        self.chats.append((messages, context))
        return self.reply


def _connected(tmp_path: Path) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    library.save_source(
        state,
        LibrarySource(
            url="https://lab.example/platform", token="t", label="Lab", copies=tmp_path / "copies"
        ),
    )
    return state


def test_the_assistant_says_why_it_is_unavailable(tmp_path: Path):
    none = Library(FakeWorkspace(tmp_path))
    status = none.ai_status()
    assert status["available"] is False and "Connect your library" in status["reason"]
    state = _connected(tmp_path)
    old = Library(FakeWorkspace(state), client_factory=AIClient(None), sync=lambda *a: None)
    assert "alhazen 3.9" in old.ai_status()["reason"]
    no_key = Library(
        FakeWorkspace(state), client_factory=AIClient({"ready": False}), sync=lambda *a: None
    )
    assert "Account > AI providers" in no_key.ai_status()["reason"]
    down = Library(
        FakeWorkspace(state),
        client_factory=AIClient(LibraryError("Lab cannot be reached")),
        sync=lambda *a: None,
    )
    assert down.ai_status() == {
        "available": False,
        "reason": "Lab cannot be reached",
        "platform": "Lab",
    }
    with pytest.raises(LibraryError, match="No library"):
        none.ai_chat([{"role": "user", "text": "hi"}], {})


def test_the_chat_is_relayed_with_the_page_facts(tmp_path: Path):
    state = _connected(tmp_path)
    client = AIClient(
        {"ready": True, "provider": "openai", "model": "gpt-5"},
        {"text": "Use --rig lab.", "model": "gpt-5"},
    )
    lib = Library(FakeWorkspace(state), client_factory=client, sync=lambda *a: None)
    assert lib.ai_status() == {
        "available": True,
        "reason": "",
        "provider": "openai",
        "model": "gpt-5",
        "platform": "Lab",
    }
    answer = lib.ai_chat(
        [{"role": "user", "text": "Which rig?", "extra": 1}], {"page": "run", "experiment": "Dots"}
    )
    assert answer["text"] == "Use --rig lab."
    assert client.chats == [
        ([{"role": "user", "text": "Which rig?"}], {"page": "run", "experiment": "Dots"})
    ]
    with pytest.raises(ValueError, match="Messages are a list"):
        lib.ai_chat([{"role": "system", "text": "x"}], {})
    with pytest.raises(ValueError):
        lib.ai_chat("hello", {})


# ---------------------------------------------------------------------- places and uploads
class UploadingClient(FakeClient):
    """A platform that takes uploads (its list says so) and keeps what it was sent."""

    def __init__(self, forks: dict[str, Any], caps: dict[str, Any] | None = None):
        super().__init__(forks, {})
        self.caps = (
            {"upload": True, "maxUploadBytes": 1 << 20, "links": True} if caps is None else caps
        )
        self.sent: list[tuple[bytes, dict[str, str]]] = []

    def library(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return self._forks, self.caps

    def upload(self, archive: bytes, fields: dict[str, str]) -> dict[str, Any]:
        self.sent.append((archive, fields))
        self._forks = {
            **self._forks,
            "dots-up": {
                "title": fields["title"],
                "origin": {"scratch": True, "upload": {"key": fields["key"]}},
                "head": {"id": "dots-up-1", "path": "F~dots-up~dots-up-1"},
                "listing": {"key": "ada~dots-up", "visibility": "private", "version": "1.2.0"},
                "updatedAt": 2,
            },
        }
        return {
            "id": "dots-up",
            "status": self.status,
            "version": "1.2.0",
            "withheld": [],
            **self.extra,
        }

    status = "created"
    extra: dict[str, Any] = {}


def local_experiment(ws: FakeWorkspace, root: Path, pid: str = "p-local") -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    for name, data in experiment().items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    project = {"id": pid, "path": str(root.resolve()), "name": root.name, "title": "Dots"}
    ws.projects.append(project)
    return project


@pytest.fixture()
def uploading(tmp_path: Path):  # type: ignore[no-untyped-def]
    state = tmp_path / "state"
    state.mkdir()
    library.save_source(
        state,
        LibrarySource(
            url="https://lab.example/platform",
            token="t",
            label="Lab",
            copies=tmp_path / "copies",
            machine="Booth",
        ),
    )
    ws = FakeWorkspace(state)
    client = UploadingClient({})
    return Library(ws, client_factory=client), ws, client, tmp_path


def test_before_the_library_is_read_no_experiment_is_marked(uploading):  # type: ignore[no-untyped-def]
    lib, ws, client, tmp = uploading
    local_experiment(ws, tmp / "dots")
    lib._due = lambda source: False  # type: ignore[method-assign]  # no background read
    page = lib.get()
    assert page["local"] == {} and page["upload"]["available"] is False


def test_an_experiment_not_in_the_library_is_only_on_this_machine(uploading):  # type: ignore[no-untyped-def]
    lib, ws, client, tmp = uploading
    local_experiment(ws, tmp / "dots")
    page = lib.refresh()
    assert page["local"] == {"p-local": {"state": "local"}}
    assert page["upload"] == {"available": True, "reason": "", "maxBytes": 1 << 20}


def test_uploading_makes_it_in_your_library_with_a_link(uploading):  # type: ignore[no-untyped-def]
    lib, ws, client, tmp = uploading
    local_experiment(ws, tmp / "dots")
    (tmp / "dots" / ".env").write_text("TOKEN=1")
    lib.refresh()
    lib.upload("p-local")
    wait(lib)
    page = lib.get()
    job = page["uploads"]["p-local"]
    assert job["status"] == "done", job
    assert job["message"] == "Uploaded to Lab as v1.2.0. Only you can see it."
    assert job["withheld"] == [{"path": ".env", "reason": "secret"}]
    (archive, fields) = client.sent[0]
    assert fields["kind"] == "folder" and fields["title"] == "Dots"
    # no machine or host name leaves the computer: the platform names it from the token
    assert "machine" not in fields
    assert platform.node() not in json.dumps(fields)
    assert b".env" not in archive
    place = page["local"]["p-local"]
    assert place["state"] == "library" and place["via"] == "upload" and place["copy"] == "dots-up"
    assert place["link"] == "https://lab.example/platform/?ehv=exp&ehid=ada~dots-up"
    # the copy in the library list is this experiment, not something to download
    (item,) = page["items"]
    assert item["uploaded"] is True and item["project"] == "p-local"


def test_a_public_listing_is_published_and_a_downloaded_copy_is_found_by_its_marker(setup):  # type: ignore[no-untyped-def]
    lib, ws, client, synced, copies = setup
    client._forks = {
        "dots-1": {**fork("dots-1", "b1"), "listing": {"key": "u~dots-1", "visibility": "public"}}
    }
    lib.refresh()
    lib.download("dots-1")
    wait(lib)
    page = lib.get()
    (pid,) = [p["id"] for p in ws.projects]
    assert page["local"][pid]["state"] == "published" and page["local"][pid]["via"] == "download"
    # Mana's library offers no links (its address carries a credential) and no uploads
    assert page["local"][pid]["link"] is None
    assert page["upload"]["available"] is False
    assert "Not available with this library" in page["upload"]["reason"]


def test_an_upload_is_done_only_once_its_place_is_read(uploading):  # type: ignore[no-untyped-def]
    """The page asks until the upload is done, then stops: an upload said to be done
    before the library was read again left the experiment "Only on this machine"."""
    lib, ws, client, tmp = uploading
    local_experiment(ws, tmp / "dots")
    lib.refresh()
    seen: list[str] = []
    read = client.library

    def library():  # type: ignore[no-untyped-def]
        if client.sent:
            seen.append(lib.get()["uploads"]["p-local"]["status"])
        return read()

    client.library = library
    lib.upload("p-local")
    wait(lib)
    assert seen == ["running"]
    page = lib.get()
    assert page["uploads"]["p-local"]["status"] == "done"
    assert page["local"]["p-local"]["state"] == "library"


def test_a_library_without_uploads_refuses_one(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    library.save_source(state, LibrarySource(url="https://m.example/x", token="t", copies=tmp_path))
    ws = FakeWorkspace(state)
    local_experiment(ws, tmp_path / "dots")
    lib = Library(ws, client_factory=UploadingClient({}, caps={}))
    lib.refresh()
    with pytest.raises(LibraryError, match="not available"):
        lib.upload("p-local")


def test_too_large_an_upload_is_stopped_before_it_is_sent(uploading):  # type: ignore[no-untyped-def]
    lib, ws, client, tmp = uploading
    client.caps["maxUploadBytes"] = 100
    local_experiment(ws, tmp / "dots")
    lib.refresh()
    assert lib.upload_preview("p-local")["tooLarge"] is True
    lib.upload("p-local")
    wait(lib)
    job = lib.get()["uploads"]["p-local"]
    assert job["status"] == "failed" and "takes at most" in job["message"] and not client.sent


def test_the_preview_says_what_would_be_sent(uploading):  # type: ignore[no-untyped-def]
    lib, ws, client, tmp = uploading
    local_experiment(ws, tmp / "dots")
    lib.refresh()
    answer = lib.upload_preview("p-local")
    assert answer["kind"] == "folder" and answer["files"] == len(experiment())
    assert answer["tooLarge"] is False and answer["maxBytes"] == 1 << 20
    with pytest.raises(ValueError, match="not registered"):
        lib.upload_preview("nope")


def test_an_upload_to_a_shared_listing_says_to_publish(uploading):  # type: ignore[no-untyped-def]
    lib, ws, client, tmp = uploading
    client.status, client.extra = "uploaded", {"listed": "1.1.0"}
    local_experiment(ws, tmp / "dots")
    lib.refresh()
    lib.upload("p-local")
    wait(lib)
    job = lib.get()["uploads"]["p-local"]
    assert job["status"] == "done"
    assert job["message"].startswith("Uploaded v1.2.0; publish to update.")
    assert "keeps showing v1.1.0" in job["message"]
