"""A page from Mana sees and acts on the experiments in the connected library, and adds none.

The same requests made at the machine itself are answered as they always were."""

from __future__ import annotations

import http.client
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from alhazen.cli import remote_access, workspace_library
from alhazen.cli.dashboard import DashboardServer
from alhazen.cli.remote_access import ADD_FROM_LIBRARY, NO_LIBRARY, NOT_IN_LIBRARY
from alhazen.cli.workspace import Workspace
from alhazen.platform_client import library, outgoing
from alhazen.platform_client.library import LibraryError, LibrarySource

OURS, SENT, LOCAL = "a" * 16, "b" * 16, "c" * 16


class _Client:
    """The platform's answer: the copies in the library, or why it cannot be read."""

    def __init__(self) -> None:
        self.copies: dict[str, Any] = {}
        self.problem = ""
        self.reads = 0
        self.held = threading.Event()
        self.held.set()

    def __call__(self, source: LibrarySource) -> _Client:
        return self

    def forks(self) -> dict[str, Any]:
        self.held.wait(10)
        self.reads += 1
        if self.problem:
            raise LibraryError(self.problem)
        return dict(self.copies)


def _marker(root: Path, copy_id: str) -> None:
    path = root / library.MARKER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "id": copy_id, "bundle": "r1"}), encoding="utf-8")


class _Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.state = tmp_path / "state"
        self.copies = tmp_path / "copies"
        self.workspace = Workspace(self.state)
        self.server = DashboardServer(self.workspace)
        self.client = _Client()
        self.server.library._client_factory = self.client
        for project_id, folder in ((OURS, "copies/dots"), (SENT, "sent"), (LOCAL, "local")):
            self.add(project_id, tmp_path / folder)
        _marker(tmp_path / "copies/dots", "dots")
        key = outgoing.experiment_key(tmp_path / "sent", None, "Rig")
        self.client.copies = {
            "dots": {"title": "Dots", "head": {"id": "r1", "path": "F~dots~r1"}},
            "new": {"title": "New", "head": {"id": "r1", "path": "F~new~r1"}},
            "sent": {"title": "Sent", "origin": {"scratch": True, "upload": {"key": key}}},
        }
        for project_id, run in ((OURS, "1" * 32), (LOCAL, "3" * 32)):
            self.workspace.runs[run] = {
                "id": run, "project": project_id, "name": "x", "status": "completed",
                "started": "2026-01-01T00:00:00+00:00", "finished": None, "mode": "simulate",
            }  # fmt: skip
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, project_id: str, root: Path) -> None:
        (root / "configs" / "rig").mkdir(parents=True, exist_ok=True)
        (root / "run.py").write_text("", encoding="utf-8")
        self.workspace.projects.append(
            {"id": project_id, "name": root.name, "path": str(root), "python": "python"}
        )

    def connect(self) -> None:
        library.save_source(
            self.state,
            LibrarySource(
                url="https://mana.example/svc", token="t", copies=self.copies, machine="Rig"
            ),
        )

    def ask(self, path: str, body: Any = None, remote: bool = True) -> tuple[int, Any]:
        headers = {"X-Alhazen-Token": self.server.token, "Content-Type": "application/json"}
        if remote:
            headers[remote_access.REMOTE_HEADER] = "mana"
        link = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        try:
            text = None if body is None else json.dumps(body)
            link.request("GET" if body is None else "POST", path, text, headers)
            answer = link.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            link.close()

    def listed(self, remote: bool = True) -> list[str]:
        status, state = self.ask("/api/state", remote=remote)
        assert status == 200, state
        return [p["id"] for p in state["projects"]]


@pytest.fixture
def rig(tmp_path):
    made = _Rig(tmp_path)
    made.connect()
    yield made
    made.client.held.set()
    made.server.shutdown()
    made.server.server_close()
    made.server.library.close()
    made.workspace.close()


def test_a_remote_page_is_shown_the_librarys_experiments_only(rig):
    assert rig.listed() == [OURS, SENT]
    assert rig.listed(remote=False) == [OURS, SENT, LOCAL]
    state = rig.ask("/api/state")[1]
    assert [r["project"] for r in state["runs"]] == [OURS]
    assert state["remote"]["add"] == ADD_FROM_LIBRARY and state["remote"]["library"] is None
    assert "remote" not in rig.ask("/api/state", remote=False)[1]


def test_a_session_of_another_experiment_is_not_shown_as_running(rig):
    rig.workspace.active = "3" * 32
    try:
        assert rig.ask("/api/state")[1]["active"] is None
        assert rig.ask("/api/state", remote=False)[1]["active"] == "3" * 32
        rig.workspace.active = "1" * 32
        assert rig.ask("/api/state")[1]["active"] == "1" * 32
    finally:
        rig.workspace.active = None


def test_no_other_answer_names_an_experiment_that_is_not_in_the_library(rig):
    rig.ask("/api/state")
    for path in ("/api/manage/overview", "/api/machine-rigs/templates", "/api/library"):
        assert LOCAL not in json.dumps(rig.ask(path)[1]), path
    assert LOCAL in json.dumps(rig.ask("/api/manage/overview", remote=False)[1])
    assert LOCAL in json.dumps(rig.ask("/api/library", remote=False)[1])
    assert LOCAL not in json.dumps(rig.ask("/api/library/refresh", {})[1])
    rig.server.uploads._job = {"id": "j", "project": LOCAL, "phase": "sending"}
    assert rig.ask("/api/upload/job")[1] == {"job": None}
    assert rig.ask("/api/upload/job", remote=False)[1]["job"]["project"] == LOCAL
    status, answer = rig.ask("/api/upload/cancel", {})
    assert (status, answer["error"]) == (403, NOT_IN_LIBRARY)


@pytest.mark.parametrize(
    "path",
    [
        "/api/schema?project={p}", "/api/training?project={p}", "/api/config?project={p}&path=x",
        "/api/session-rig?project={p}", "/api/manage/history?project={p}",
        "/api/manage/people?project={p}", "/api/data/roots?project={p}",
        "/api/library/upload?project={p}", "/data/file?project={p}&root=data&run=r&name=n",
        "/calibration-picture?project={p}&name=x", "/api/runs/{r}", "/api/runs/{r}/monitor",
        "/api/runs/{r}/monitor-page", "/api/runs/{r}/monitor/api/state", "/media/{r}/a.png",
    ],
)  # fmt: skip
def test_reading_another_experiment_by_its_id_is_refused(rig, path):
    status, answer = rig.ask(path.format(p=LOCAL, r="3" * 32))
    assert (status, answer["error"]) == (403, NOT_IN_LIBRARY)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/runs", {"project": LOCAL, "mode": "simulate"}),
        ("/api/estimate", {"project": LOCAL, "mode": "simulate"}),
        ("/api/stop", {"id": "3" * 32}),
        ("/api/runs/" + "3" * 32 + "/monitor/api/command", {"name": "pause"}),
        ("/api/measure/answer", {"run": "3" * 32, "prompt": 1, "cancel": True}),
        ("/api/projects/remove", {"id": LOCAL}),
        ("/api/projects", {"project": LOCAL, "path": "x"}),
        ("/api/manage/register", {"project": LOCAL}),
        ("/api/manage/archive", {"project": LOCAL, "archived": True}),
        ("/api/manage/meta", {"project": LOCAL, "fields": {}}),
        ("/api/manage/people/subject-add", {"project": LOCAL, "fields": {}}),
        ("/api/task-settings", {"project": LOCAL, "action": "defaults"}),
        ("/api/data/notes", {"project": LOCAL, "root": "data", "run": "r", "text": "x"}),
        ("/api/upload/start", {"project": LOCAL}),
        ("/api/library/upload", {"project": LOCAL}),
        ("/api/machine-rigs/create", {"name": "n", "template": LOCAL + ":configs/rig/a.yaml"}),
    ],
)
def test_acting_on_another_experiment_by_its_id_is_refused_and_recorded(rig, path, body):
    status, answer = rig.ask(path, body)
    assert (status, answer["error"]) == (403, NOT_IN_LIBRARY)
    assert rig.listed(remote=False) == [OURS, SENT, LOCAL]
    if remote_access.is_write(path, body):
        record = (rig.state / remote_access.RECORD_FILE).read_text(encoding="utf-8")
        last = json.loads(record.splitlines()[-1])
        assert (last["path"], last["status"], last["from"]) == (path, 403, "Mana")


def test_an_experiment_of_the_library_is_still_acted_on(rig):
    answer = rig.ask("/api/manage/archive", {"project": OURS, "archived": True})
    assert answer[0] == 200, answer
    assert rig.ask("/api/projects/remove", {"id": SENT})[0] == 200
    assert sorted(rig.listed(remote=False)) == [OURS, LOCAL]


@pytest.mark.parametrize("path", ["/api/projects", "/api/manage/register"])
def test_every_way_to_add_an_experiment_is_refused(rig, tmp_path, path):
    folder = tmp_path / "another"
    folder.mkdir()
    (folder / "run.py").write_text("", encoding="utf-8")
    status, answer = rig.ask(path, {"path": str(folder)})
    assert (status, answer["error"]) == (403, ADD_FROM_LIBRARY)
    status, answer = rig.ask("/api/manage/folder?path=" + str(folder).replace("\\", "/"))
    assert (status, answer["error"]) == (403, ADD_FROM_LIBRARY)
    assert rig.listed(remote=False) == [OURS, SENT, LOCAL]


def test_a_copy_not_here_is_not_downloaded_and_one_here_can_be_updated(rig, monkeypatch):
    started = []

    def download(copy_id: str, replace: bool = False) -> dict[str, Any]:
        started.append(copy_id)
        return {"status": "running"}

    rig.ask("/api/state")
    monkeypatch.setattr(rig.server.library, "download", download)
    for copy_id in ("new", "../local", ""):
        status, answer = rig.ask("/api/library/download", {"id": copy_id})
        assert (status, answer["error"]) == (403, ADD_FROM_LIBRARY)
    assert rig.ask("/api/library/download", {"id": "dots"})[0] == 202
    assert rig.ask("/api/library/download", {"id": "new"}, remote=False)[0] == 202
    assert started == ["dots", "new"]


def test_without_a_library_nothing_is_shown_and_the_page_is_told(rig):
    library.forget_source(rig.state)
    state = rig.ask("/api/state")[1]
    assert (state["projects"], state["runs"], state["active"]) == ([], [], None)
    assert state["remote"]["library"] == NO_LIBRARY and state["remote"]["add"] == ADD_FROM_LIBRARY
    assert rig.ask("/api/manage/history?project=" + OURS)[0] == 403
    assert rig.listed(remote=False) == [OURS, SENT, LOCAL]


def test_a_library_that_cannot_be_read_shows_nothing_and_says_why(rig):
    rig.client.problem = "The token has expired"
    state = rig.ask("/api/state")[1]
    assert state["projects"] == [] and state["remote"]["library"] == "The token has expired"


def test_the_first_read_is_waited_for(rig):
    rig.client.held.clear()
    threading.Timer(0.3, rig.client.held.set).start()
    assert rig.listed() == [OURS, SENT]


def test_a_failed_read_later_keeps_what_was_shown(rig):
    assert rig.listed() == [OURS, SENT]
    rig.client.problem = "Offline"
    assert rig.ask("/api/library/refresh", {})[0] == 502
    assert rig.listed() == [OURS, SENT]


def test_an_experiment_installed_meanwhile_is_shown_without_asking(rig, tmp_path):
    assert rig.listed() == [OURS, SENT]
    rig.client.copies["later"] = {"title": "Later", "head": {"id": "r1", "path": "F~later~r1"}}
    rig.add("d" * 16, tmp_path / "later")
    _marker(tmp_path / "later", "later")
    until = time.monotonic() + 10
    while "d" * 16 not in rig.listed():
        assert time.monotonic() < until
        time.sleep(0.02)


def test_the_library_answer_says_when_it_is_being_read_for_a_new_copy(rig, tmp_path):
    rig.listed()
    rig.client.copies["later"] = {"title": "Later", "head": {"id": "r1", "path": "F~later~r1"}}
    rig.add("d" * 16, tmp_path / "later")
    _marker(tmp_path / "later", "later")
    rig.client.held.clear()
    answer = rig.ask("/api/library")[1]
    assert "later" not in [x["id"] for x in answer["items"]] and answer["refreshing"]
    rig.client.held.set()
    until = time.monotonic() + 10
    while answer["refreshing"]:
        assert time.monotonic() < until
        time.sleep(0.02)
        answer = rig.ask("/api/library")[1]
    assert "later" in [x["id"] for x in answer["items"]]


def test_a_copy_that_left_the_library_is_not_shown_and_not_asked_for_again(rig):
    rig.listed()
    del rig.client.copies["dots"]
    assert rig.ask("/api/library/refresh", {})[0] == 200
    until = time.monotonic() + 10
    while rig.client.reads < 3:
        assert rig.listed() == [SENT]
        assert time.monotonic() < until
        time.sleep(0.02)
    for _ in range(5):
        assert rig.listed() == [SENT]
    rig.server.library.close()
    assert rig.client.reads == 3


def test_a_copy_taken_out_of_the_library_stops_being_shown(rig, monkeypatch):
    assert rig.listed() == [OURS, SENT]
    del rig.client.copies["dots"]
    assert rig.listed() == [OURS, SENT] and rig.client.reads == 1
    monkeypatch.setattr(workspace_library, "REMOTE_READ_S", 0)
    until = time.monotonic() + 10
    while rig.listed() != [SENT]:
        assert time.monotonic() < until
        time.sleep(0.02)
    assert rig.ask("/api/runs", {"project": OURS})[0] == 403


def test_an_old_list_is_not_asked_for_again_right_after_a_failed_read(rig, monkeypatch):
    assert rig.listed() == [OURS, SENT]
    monkeypatch.setattr(workspace_library, "REMOTE_READ_S", 0)
    rig.client.problem = "Offline"
    for _ in range(5):
        assert rig.listed() == [OURS, SENT]
    rig.server.library.close()
    reads = rig.client.reads
    for _ in range(5):
        assert rig.listed() == [OURS, SENT]
    assert rig.client.reads == reads
