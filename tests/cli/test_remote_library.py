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
from test_link_dashboard import MONITOR_TOKEN, _Monitor
from test_terminal_link import _Window

from alhazen.cli import remote_access, workspace_library
from alhazen.cli.dashboard import DashboardServer
from alhazen.cli.remote_access import (
    ADD_FROM_LIBRARY,
    LIBRARY_AT_MACHINE,
    NO_LIBRARY,
    NOT_IN_LIBRARY,
    VIEW_ONLY_REASON,
    WATCH_ONLY,
)
from alhazen.cli.terminal_link import Link, Rig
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


@pytest.fixture
def running(rig):
    """run(id): a session under way, its live monitor a fake one."""
    monitor = _Monitor()
    url = f"http://127.0.0.1:{monitor.server.server_address[1]}/?token={MONITOR_TOKEN}"

    def run(run_id: str) -> _Monitor:
        folder = rig.state / "runs" / run_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "console.log").write_text(
            f"Live monitor: {url}\nonly-at-the-rig\n", encoding="utf-8"
        )
        rig.workspace.runs[run_id].update(
            status="running", subject="only-at-the-rig", task="detect"
        )
        rig.workspace.active = run_id
        return monitor

    yield run
    rig.workspace.active = None
    monitor.release.set()
    monitor.server.shutdown()
    monitor.server.server_close()


OTHER = "3" * 32
WATCHED = {
    "id": OTHER, "name": "x", "task": "detect", "mode": "simulate", "status": "running",
    "started": "2026-01-01T00:00:00+00:00", "finished": None, "watch_only": WATCH_ONLY,
}  # fmt: skip


def test_a_running_session_of_another_experiment_is_shown_and_its_experiment_is_not(rig, running):
    running(OTHER)
    status, state = rig.ask("/api/state")
    assert status == 200 and state["active"] == OTHER
    assert [p["id"] for p in state["projects"]] == [OURS, SENT]
    runs = {r["id"]: r for r in state["runs"]}
    assert set(runs) == {"1" * 32, OTHER}
    assert runs[OTHER] == WATCHED and "watch_only" not in runs["1" * 32]
    assert LOCAL not in json.dumps(state) and "only-at-the-rig" not in json.dumps(state)
    at_the_machine = rig.ask("/api/state", remote=False)[1]
    assert LOCAL in [r["project"] for r in at_the_machine["runs"]]
    assert "watch_only" not in json.dumps(at_the_machine)
    # Once it has ended it is one more run that is not in the library.
    rig.workspace.active = None
    state = rig.ask("/api/state")[1]
    assert state["active"] is None and [r["id"] for r in state["runs"]] == ["1" * 32]


def test_the_monitor_of_another_experiments_session_is_read_and_its_record_is_not(rig, running):
    running(OTHER)
    assert rig.ask(f"/api/runs/{OTHER}") == (200, {**WATCHED, "monitor": True})
    for part in ("live", "monitor", "monitor/api/state?revision=-1"):
        assert rig.ask(f"/api/runs/{OTHER}/{part}")[0] == 200, part
    for path in (
        f"/media/{OTHER}/a.png",
        f"/api/runs/{OTHER}/else",
        f"/api/schema?project={LOCAL}",
    ):
        assert rig.ask(path)[0] == 403, path
    assert "only-at-the-rig" in rig.ask(f"/api/runs/{OTHER}", remote=False)[1]["log"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/stop", {"id": OTHER}),
        ("/api/measure/answer", {"run": OTHER, "prompt": 1, "cancel": True}),
        *[
            (f"/api/runs/{OTHER}/monitor/api/command", {"name": name, "request_id": "r"})
            for name in ("pause", "resume", "quit", "reward")
        ],
        (f"/api/runs/{OTHER}/monitor/api/tracker", {"setting": "led_intensity", "value": 3}),
        (f"/api/runs/{OTHER}/monitor/api/stream", {"stream": "camera", "on": False}),
        (f"/api/runs/{OTHER}", {}),
        (f"/api/runs/{OTHER}/anything", {}),
    ],
)
def test_a_session_of_another_experiment_is_not_controlled(rig, running, monkeypatch, path, body):
    monitor = running(OTHER)
    done = []
    monkeypatch.setattr(rig.workspace, "stop", lambda key: done.append(key))
    monkeypatch.setattr(rig.workspace, "answer_measurement", lambda sent: done.append(sent))
    assert rig.ask(path, body) == (403, {"error": WATCH_ONLY})
    assert monitor.commands == [] and done == []
    record = (rig.state / remote_access.RECORD_FILE).read_text(encoding="utf-8")
    last = json.loads(record.splitlines()[-1])
    assert (last["path"], last["status"], last["from"]) == (path, 403, "Mana")
    if path == "/api/stop":
        assert rig.ask(path, body, remote=False)[0] == 200 and done == [OTHER]


def test_a_session_of_the_library_keeps_its_controls_unless_the_machine_is_view_only(
    rig, running, monkeypatch
):
    ours = "1" * 32
    monitor = running(ours)
    stopped = []
    monkeypatch.setattr(rig.workspace, "stop", stopped.append)
    command = (f"/api/runs/{ours}/monitor/api/command", {"name": "pause", "request_id": "r"})
    assert "watch_only" not in rig.ask(f"/api/runs/{ours}")[1]
    assert rig.ask(*command)[0] == 202 and rig.ask("/api/stop", {"id": ours})[0] == 200
    assert [c["body"]["name"] for c in monitor.commands] == ["pause"] and stopped == [ours]
    (rig.state / remote_access.SETTINGS_FILE).write_text('{"view_only": true}', encoding="utf-8")
    assert rig.ask(*command) == (403, {"error": VIEW_ONLY_REASON})
    assert rig.ask("/api/stop", {"id": ours}) == (403, {"error": VIEW_ONLY_REASON})
    assert len(monitor.commands) == 1 and stopped == [ours]


@pytest.mark.parametrize("connected", [True, False])
def test_watch_live_shows_a_session_of_another_experiment_and_says_it_only_watches(
    rig, running, tmp_path, connected
):
    running(OTHER)
    if not connected:
        library.forget_source(rig.state)
    (rig.state / "server.json").write_text(json.dumps({"url": rig.server.url}), encoding="utf-8")
    run_dir = tmp_path / "windows"
    window = _Window(run_dir)
    link = Link(rig.state, run_dir=run_dir, retry_s=0.05, rig=Rig(rig.state))
    thread = threading.Thread(target=link.run_forever, daemon=True)
    thread.start()
    try:
        window.joined()
        listed = window.call("runs")["result"]
        shown = {r["run_id"]: r for r in listed["runs"]}
        assert listed["active"] == OTHER and shown[OTHER]["experiment"] == "x"
        assert shown[OTHER]["monitor"] is True and shown[OTHER]["watch_only"] == WATCH_ONLY
        # A machine with no library lists no other run; one with it, the library's.
        assert set(shown) == ({OTHER, "1" * 32} if connected else {OTHER})
        assert not connected or shown["1" * 32]["watch_only"] is None
        assert window.call("snapshot", {"run_id": OTHER})["result"]["state"]["revision"] == 5
        assert window.call("assets", {"run_id": OTHER})["result"]["assets"]
        for topic in ("streams", "gaze", "trial", "camera"):
            window.say({"t": "sub", "topic": topic})
            pub = window.next_pub(topic)
            assert pub["data"]["run_id"] == OTHER and pub["data"]["body"], topic
        if connected:
            rig.workspace.active = "1" * 32
            assert not any(r["watch_only"] for r in window.call("runs")["result"]["runs"])
        # Ended, it is a run of an experiment the paired page is not told of.
        rig.workspace.runs[OTHER].update(status="completed", task="only-at-the-rig")
        rig.workspace.active = None
        listed = window.call("runs")["result"]
        assert listed["active"] is None
        assert [r["run_id"] for r in listed["runs"]] == (["1" * 32] if connected else [])
        assert OTHER not in json.dumps(listed) and "only-at-the-rig" not in json.dumps(listed)
    finally:
        link.stop()
        thread.join(5)
        window.drop()


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/library/disconnect", {}),
        ("/api/library/connect", {"url": "https://elsewhere.example", "token": "t"}),
        ("/api/library/connect", {"url": "https://mana.example/svc", "token": "other-account"}),
    ],
)
def test_the_library_connection_is_changed_only_at_the_machine(rig, path, body):
    before = library.load_source(rig.state)
    assert before is not None
    assert rig.ask(path, body) == (403, {"error": LIBRARY_AT_MACHINE})
    assert library.load_source(rig.state) == before and rig.listed() == [OURS, SENT]
    assert rig.ask("/api/state")[1]["remote"]["library_change"] == LIBRARY_AT_MACHINE
    assert rig.ask("/api/library/disconnect", {}, remote=False)[0] == 200
    assert library.load_source(rig.state) is None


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
