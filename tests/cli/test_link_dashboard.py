"""The terminal link's `dashboard` calls (cli/link_forward.py) and `camera` topic
(cli/link_camera.py), between a fake terminal window and the real dashboard server, whose
run's monitor is a fake one."""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
import struct
import sys
import threading
import time
import webbrowser
import zlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from test_terminal_link import _until, _where, _Window

from alhazen import __version__
from alhazen.cli import link_camera, link_forward, remote_access, terminal_link
from alhazen.cli.dashboard import PAGE_ASSETS, DashboardServer
from alhazen.cli.link_camera import camera_picture
from alhazen.cli.link_forward import CHUNK, LinkError, request_target
from alhazen.cli.monitor_proxy import MonitorProxy
from alhazen.cli.native_chooser import NativeChooser
from alhazen.cli.terminal_link import LINE_MAX, Link, Rig
from alhazen.cli.workspace import Workspace

RUN = "20260101-120000-abcd"
MONITOR_TOKEN = "monitor-secret-token"
# The state of a dashboard with nothing in it, for the tests that add to it.
EMPTY = {"projects": [], "runs": [], "active": None}


class _Monitor:
    """A run's live monitor: a camera with a one-frame slot, and a state that is held."""

    def __init__(self) -> None:
        self.width, self.height, self.channels = 8, 4, 1
        self.interval = 1 / 60
        self.started = time.monotonic()
        self.camera_asked: list[tuple[float, dict]] = []
        self.commands: list[dict] = []
        self.holding = threading.Event()
        self.release = threading.Event()
        self.state = {"revision": 5, "status": "running", "panels": []}
        monitor = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body, kind="application/json", headers=None):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                assert (self.headers["X-Alhazen-Token"] or query.get("token")) == MONITOR_TOKEN
                if parts.path == "/api/camera":
                    monitor.camera_asked.append((time.monotonic(), query))
                    seq = monitor.newest()
                    if seq <= int(query["after"]):
                        return self._send(204, b"", "application/octet-stream")
                    return self._send(
                        200, monitor.frame(seq), "application/octet-stream",
                        {"X-Frame-Format": "rgb8" if monitor.channels == 3 else "gray8",
                         "X-Frame-Seq": str(seq), "X-Frame-Width": str(monitor.width),
                         "X-Frame-Height": str(monitor.height), "X-Frame-Time": "1.500",
                         "X-Frame-Eyes": '[{"x": 3}]'})  # fmt: skip
                if parts.path == "/api/state" and query.get("revision") == "5":
                    monitor.holding.set()
                    monitor.release.wait(20)
                return self._send(200, json.dumps(monitor.state).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                monitor.commands.append({"path": self.path, "body": body})
                if body.get("name") == "refused":
                    return self._send(409, b'{"error": "not now"}')
                return self._send(202, b'{"id": "c1"}')

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def newest(self) -> int:
        return 1 + int((time.monotonic() - self.started) / self.interval)

    def frame(self, seq: int) -> bytes:
        size = self.width * self.height * self.channels
        return bytes((seq + at) % 256 for at in range(size))

    def detail(self, run_id: str) -> dict:
        if run_id != RUN:
            raise ValueError("Unknown run")
        port = self.server.server_address[1]
        return {"status": "running", "monitor": f"http://127.0.0.1:{port}/?token={MONITOR_TOKEN}"}

    def project(self, _project) -> dict:
        return {"alhazen_version": __version__}


@pytest.fixture
def world(tmp_path, monkeypatch):
    def screen(*args, **kwargs):
        raise AssertionError("something was opened on the rig's screen")

    monkeypatch.setattr(webbrowser, "open", screen)
    state = tmp_path / "state"
    workspace = Workspace(state)
    server = DashboardServer(workspace)
    monkeypatch.setattr(server.chooser, "_run", screen)
    monitor = _Monitor()
    server.monitors = MonitorProxy(monitor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (state / "server.json").write_text(json.dumps({"url": server.url}))
    run_dir = tmp_path / "run"
    window = _Window(run_dir)
    rig = Rig(state)
    monkeypatch.setattr(rig, "active", lambda: RUN)
    link = Link(state, run_dir=run_dir, retry_s=0.05, rig=rig)
    thread = threading.Thread(target=link.run_forever, daemon=True)
    thread.start()
    window.joined()
    yield argparse.Namespace(state=state, workspace=workspace, server=server, monitor=monitor,
                             window=window, link=link, rig=rig)  # fmt: skip
    monitor.release.set()
    link.stop()
    thread.join(5)
    window.drop()
    server.shutdown()
    server.server_close()
    monitor.server.shutdown()
    monitor.server.server_close()
    workspace.close()
    assert not thread.is_alive(), _where(thread)


def _ask(world, path: str, method: str = "GET", **more) -> dict:
    reply = world.window.call("dashboard", {"method": method, "path": path, **more})
    assert reply["ok"], reply
    return reply["result"]


def _json(answer: dict):
    assert answer["encoding"] == "text"
    return json.loads(answer["body"])


def _records(world) -> list[dict]:
    file = world.state / remote_access.RECORD_FILE
    if not file.exists():
        return []
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]


# ------------------------------------------------------------------ forwarding
def test_a_get_is_answered_as_the_dashboard_answers_its_own_page(world):
    answer = _ask(world, "/api/state")
    assert answer["status"] == 200
    assert answer["headers"]["content-type"].startswith("application/json")
    state = _json(answer)
    assert state["runs"] == [] and state["remote"]["from"] == "mana"
    assert state["remote"]["view_only"] is False
    # The dashboard's own page is told nothing of the kind.
    assert "remote" not in world.rig.json("/api/state")


def test_the_page_itself_comes_through_and_a_font_is_base64(world):
    page = _ask(world, "/")
    assert page["encoding"] == "text" and "<!doctype html>" in page["body"]
    font = _ask(world, "/fonts/AlbertSans-latin.woff2")
    assert font["encoding"] == "base64" and font["headers"]["content-type"] == "font/woff2"
    raw = base64.b64decode(font["body"])
    assert raw[:4] == b"wOF2" and len(raw) == font["size"]


def test_a_query_is_passed_as_text_or_as_names_and_values(world):
    for query in ({"project": "no such", "path": "a b&c"}, "project=no%20such&path=a%20b%26c"):
        answer = _ask(world, "/api/config", query=query)
        assert answer["status"] >= 400 and "error" in _json(answer)
    assert request_target("/a", {"q": "a b&c", "token": "x"}) == "/a?q=a+b%26c"
    assert request_target("/a?x=1&token=t", "?y=%C3%A9") == "/a?x=1&y=%C3%A9"
    assert request_target("/data/b%2Fc/é.png", None) == "/data/b%2Fc/%C3%A9.png"


@pytest.mark.parametrize(
    "path", ["", "api/state", "//elsewhere/x", "http://elsewhere/", "/a b", "/a\r\nX: y", "/a#b", 3]
)
def test_only_a_path_on_the_dashboard_is_asked_for(world, path):
    reply = world.window.call("dashboard", {"path": path})
    assert reply["ok"] is False and "path" in reply["error"]


@pytest.mark.parametrize("method", ["PUT", "DELETE", "CONNECT"])
def test_other_methods_are_refused(world, method):
    reply = world.window.call("dashboard", {"method": method, "path": "/api/state"})
    assert reply["ok"] is False and "GET and POST" in reply["error"]


def test_a_post_carries_json_or_text(world):
    text = json.dumps({"text": "speed: 3"})
    as_text = _ask(world, "/api/parameters", "POST", body=text,
                   headers={"Content-Type": "application/json"})  # fmt: skip
    as_json = _ask(world, "/api/parameters", "POST", json={"text": "speed: 3"})
    assert _json(as_text) == _json(as_json) == {"values": {"speed": 3}}
    plain = _ask(world, "/api/parameters", "POST", body=text, headers={"Content-Type": "text/x"})
    assert plain["status"] == 400 and "application/json" in _json(plain)["error"]


def test_only_the_listed_request_headers_are_passed_on(world):
    refused = {"Host": "elsewhere", "Origin": "http://elsewhere", "X-Alhazen-Token": "wrong",
               "X-Alhazen-Remote": "", "Cookie": "a=b"}  # fmt: skip
    answer = _ask(world, "/api/state", headers=refused)
    assert answer["status"] == 200 and _json(answer)["remote"]["from"] == "mana"


def test_the_dashboards_answer_to_an_error_is_an_answer(world):
    answer = _ask(world, "/api/nothing-here")
    assert answer["status"] == 404 and _json(answer)["error"]


def test_a_dashboard_that_is_not_running_is_an_error_that_says_so(world):
    (world.state / "server.json").unlink()
    reply = world.window.call("dashboard", {"path": "/api/state"})
    assert reply["ok"] is False and reply["error"] == "The dashboard is not running"
    port = world.monitor.server.server_address[1]
    world.monitor.server.shutdown()
    world.monitor.server.server_close()
    url = f"http://127.0.0.1:{port}/#token={'x' * 24}"
    (world.state / "server.json").write_text(json.dumps({"url": url}))
    reply = world.window.call("dashboard", {"path": "/api/state"})
    assert reply["ok"] is False and "cannot be reached" in reply["error"]


def test_the_dashboards_token_never_reaches_the_window(world, monkeypatch):
    token = world.server.token
    monkeypatch.setattr(world.workspace, "state", lambda: {**EMPTY, "said": f"/m?token={token}"})
    answer = _ask(world, "/api/state")
    assert _json(answer)["said"] == "/m?token=remote"
    # The page's stand-in for it is not taken for the token either.
    assert _ask(world, "/api/state", query={"token": "remote"})["status"] == 200
    with world.window.cond:
        assert token not in json.dumps(world.window.lines)


def test_a_monitors_own_token_never_reaches_the_window(world, monkeypatch):
    def detail(run_id: str) -> dict:
        return {**world.monitor.detail(run_id), "project": "p"}

    monkeypatch.setattr(world.workspace, "detail", detail)
    monkeypatch.setattr(world.server.library_only, "allowed", lambda: {"p"})
    said = _json(_ask(world, f"/api/runs/{RUN}"))["monitor"]
    assert said.startswith("http://127.0.0.1:") and said.endswith("/?token=remote")
    with world.window.cond:
        assert MONITOR_TOKEN not in json.dumps(world.window.lines)


def test_live_frame_drops_are_the_same_through_the_link_and_on_the_rig(
    world, tmp_path, monkeypatch
):
    def detail(run_id):
        return {**world.monitor.detail(run_id), "project": "p"}

    monkeypatch.setattr(world.workspace, "detail", detail)
    monkeypatch.setattr(world.server.library_only, "allowed", lambda: {"p"})

    def both(path, expected):
        conn = HTTPConnection(*world.server.server_address)
        try:
            conn.request("GET", path, headers={"X-Alhazen-Token": world.server.token})
            response = conn.getresponse()
            assert response.status == 200
            local = json.loads(response.read())
        finally:
            conn.close()
        remote = _ask(world, path)
        assert remote["status"] == 200
        assert local["frame_drops"] == _json(remote)["frame_drops"] == expected

    for state, expected in [({}, None), ({"frame_drops": 0}, 0), ({"frame_drops": 7}, 7)]:
        world.monitor.state = {"revision": 5, "status": "running", "panels": [], **state}
        both(f"/api/runs/{RUN}/live", expected)

    run = "v1.2.0/sub-01/ses-001/run-01_task-demo"
    figures = tmp_path / run / "figures"
    figures.mkdir(parents=True)
    (figures / "live_monitor.html").write_text(
        '<script>const STATIC_STATE = {"panels": [], "frame_drops": 9};</script>', encoding="utf-8"
    )
    monkeypatch.setattr(world.server.data, "_root", lambda *_: SimpleNamespace(path=tmp_path))
    both("/api/data/final?" + urlencode({"project": "p", "root": "test", "run": run}), 9)


# ------------------------------------------------------------------ size
@pytest.fixture
def lines(world, monkeypatch):
    """The length of every line the link sends."""
    seen: list[int] = []
    real = terminal_link.json.dumps

    def dumps(value, **options):
        text = real(value, **options)
        if isinstance(value, dict) and value.get("t") == "reply":
            seen.append(len(text) + 1)
        return text

    monkeypatch.setattr(terminal_link.json, "dumps", dumps)
    return seen


def _big(world, monkeypatch, text: str) -> None:
    monkeypatch.setattr(world.workspace, "state", lambda: {**EMPTY, "big": text})


@pytest.mark.parametrize("unit", ["x", "é", '"', "\x01"])
def test_an_answer_too_long_for_a_line_comes_in_chunks(world, monkeypatch, lines, unit):
    text = unit * (4_000_000 // len(json.dumps(unit)))
    _big(world, monkeypatch, text)
    answer = _ask(world, "/api/state")
    assert answer["status"] == 200 and "body" not in answer
    chunks = answer["chunks"]
    assert chunks["count"] == -(-answer["size"] // CHUNK) > 1
    pieces = []
    for number in reversed(range(chunks["count"])):  # in any order
        reply = world.window.call("dashboard", {"id": chunks["id"], "chunk": number})
        assert reply["ok"], reply
        pieces.insert(0, base64.b64decode(reply["result"]["body"]))
    body = b"".join(pieces)
    assert len(body) == answer["size"]
    assert hashlib.sha256(body).hexdigest() == chunks["sha256"]
    assert json.loads(body)["big"] == text
    assert max(lines) < LINE_MAX
    # Kept until its last piece is fetched, and no longer.
    gone = world.window.call("dashboard", {"id": chunks["id"], "chunk": 0})
    assert gone["ok"] is False and "ask for it again" in gone["error"]


def test_text_that_escapes_past_the_line_is_sent_as_base64(world, monkeypatch, lines):
    monkeypatch.setattr(link_forward, "TEXT_MAX", 2000)
    _big(world, monkeypatch, '"' * 900)
    answer = _ask(world, "/api/state")
    assert answer["encoding"] == "base64"
    assert json.loads(base64.b64decode(answer["body"]))["big"] == '"' * 900


def test_a_chunk_that_is_not_there_is_refused(world, monkeypatch):
    _big(world, monkeypatch, "x" * 2_000_000)
    name = _ask(world, "/api/state")["chunks"]["id"]
    for number in (-1, 99, "0", None):
        reply = world.window.call("dashboard", {"id": name, "chunk": number})
        assert reply["ok"] is False and "chunk is a number" in reply["error"]


def test_answers_nobody_fetches_are_let_go(world, monkeypatch):
    monkeypatch.setattr(link_forward, "KEPT_MAX", 5_000_000)
    _big(world, monkeypatch, "x" * 2_000_000)
    names = [_ask(world, "/api/state")["chunks"]["id"] for _ in range(4)]
    assert list(world.rig.forward._kept) == names[-2:]
    # Less than no time: two answers can fall in one tick of the Windows clock.
    monkeypatch.setattr(link_forward, "KEPT_S", -1.0)
    newest = _ask(world, "/api/state")["chunks"]["id"]
    assert list(world.rig.forward._kept) == [newest]


def test_an_answer_or_a_request_past_the_limit_is_refused_and_says_so(world, monkeypatch):
    monkeypatch.setattr(link_forward, "BODY_MAX", 1000)
    asked = {"method": "POST", "path": "/api/parameters", "json": {"text": "x" * 1000}}
    reply = world.window.call("dashboard", asked)
    assert reply["ok"] is False and "larger than 1000 bytes" in reply["error"]
    monkeypatch.setattr(link_forward, "ANSWER_MAX", 1024 * 1024)
    _big(world, monkeypatch, "x" * 2_000_000)
    reply = world.window.call("dashboard", {"path": "/api/state"})
    assert reply["ok"] is False and "larger than 1 MiB" in reply["error"]


def test_a_part_of_a_file_is_answered_with_its_range(world, tmp_path, monkeypatch):
    movie = tmp_path / "movie.mp4"
    movie.write_bytes(bytes(range(256)) * 4)
    monkeypatch.setattr(world.workspace, "media", lambda *a, **k: movie, raising=False)
    monkeypatch.setitem(PAGE_ASSETS, "/movie", (str(movie), "video/mp4"))
    from alhazen.cli import dashboard

    real = dashboard.Handler._file
    monkeypatch.setattr(
        dashboard.Handler, "_file", lambda self, path, kind, *a, **k: real(self, path, kind, True)
    )
    answer = _ask(world, "/movie", headers={"range": "bytes=10-19"})
    assert answer["status"] == 206 and answer["headers"]["content-range"] == "bytes 10-19/1024"
    assert base64.b64decode(answer["body"]) == bytes(range(10, 20))


# ------------------------------------------------------------------ concurrency
def test_a_held_long_poll_does_not_hold_up_other_calls(world):
    window = world.window
    window.say({"t": "call", "id": "held", "name": "dashboard", "args": {
        "path": f"/api/runs/{RUN}/monitor/api/state", "query": {"revision": 5}}})  # fmt: skip
    assert world.monitor.holding.wait(10)
    began = time.monotonic()
    for _ in range(5):
        assert _ask(world, "/api/state")["status"] == 200
    assert _ask(world, f"/api/runs/{RUN}/monitor/api/command", "POST", json={"name": "pause"})
    window.say({"t": "clock", "id": 1})
    window.wait(lambda: any(m.get("t") == "clock" for m in window.lines))
    assert time.monotonic() - began < 8  # the held one waits 20 s
    held = lambda: [m for m in window.lines if m.get("id") == "held"]  # noqa: E731
    assert held() == []
    world.monitor.release.set()
    window.wait(held)
    assert json.loads(held()[0]["result"]["body"])["revision"] == 5


def test_a_request_that_takes_long_is_pending_and_come_back_for(world):
    world.rig.forward.hold_s = 0.1
    path = f"/api/runs/{RUN}/monitor/api/state"
    first = _ask(world, path, query="revision=5")
    assert set(first) == {"pending"}
    again = world.window.call("dashboard", {"id": first["pending"]})["result"]
    assert again == first
    world.monitor.release.set()
    world.rig.forward.hold_s = 10
    done = world.window.call("dashboard", {"id": first["pending"]})["result"]
    assert done["status"] == 200 and _json(done)["revision"] == 5
    gone = world.window.call("dashboard", {"id": first["pending"]})
    assert gone["ok"] is False and "no longer known" in gone["error"]


# ------------------------------------------------------------------ the monitor, controlled
def test_the_monitors_controls_work_and_are_recorded(world, capfd):
    base = f"/api/runs/{RUN}/monitor/api/"
    done = _ask(world, base + "command", "POST", json={"name": "pause", "id": "c1", "note": "x"})
    refused = _ask(world, base + "command", "POST", json={"name": "refused"})
    assert (done["status"], refused["status"]) == (202, 409)
    assert _ask(world, base + "tracker", "POST", json={"name": "ir", "value": 5})["status"] == 202
    sent = [c["body"]["name"] for c in world.monitor.commands]
    assert sent == ["pause", "refused", "ir"]
    records = _records(world)
    assert [(r["from"], r["path"], r["status"], r["done"]) for r in records] == [
        ("Mana", base + "command", 202, True),
        ("Mana", base + "command", 409, False),
        ("Mana", base + "tracker", 202, True),
    ]
    assert records[0]["asked"] == {"name": "pause", "id": "c1"}  # which command, no values
    printed = capfd.readouterr().out
    assert f"From Mana: {base}command name=pause id=c1: done" in printed
    assert "refused (409)" in printed


def test_the_monitor_page_and_an_ended_run_come_through(world):
    page = _ask(world, f"/api/runs/{RUN}/monitor-page", query={"token": "remote", "framed": 1})
    assert page["status"] == 200
    world.server.monitors = MonitorProxy(
        argparse.Namespace(
            detail=lambda _run: {"status": "completed"}, project=world.monitor.project
        )
    )
    gone = _ask(world, f"/api/runs/{RUN}/monitor/api/state")
    assert gone["status"] == 204 and gone["headers"]["x-alhazen-monitor"] == "gone"


# ------------------------------------------------------------------ the rig's screen
@pytest.mark.parametrize("kind", ["folder", "file"])
def test_browse_opens_nothing_on_the_rig_and_says_why(world, kind):
    answer = _json(_ask(world, "/api/manage/choose-path", "POST", json={"kind": kind}))
    assert answer["available"] is False and "Type or paste the path" in answer["reason"]
    assert _json(_ask(world, "/api/state"))["remote"]["no_browse"]
    assert _records(world) == []  # nothing changed, nothing recorded


def test_the_chooser_starts_no_process_for_a_marked_request():
    chooser = NativeChooser(run=lambda *a, **k: pytest.fail("a chooser was started"))
    said = chooser.choose({"kind": "folder"}, client="127.0.0.1",
                          headers={"X-Alhazen-Remote": "mana"})  # fmt: skip
    assert said["available"] is False


def test_nothing_that_answers_a_request_opens_a_browser():
    """The dashboard opens a browser when it is started, in functions of the command only."""
    source = Path(sys.modules[DashboardServer.__module__].__file__).read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if isinstance(node, ast.ClassDef):
            assert "webbrowser" not in ast.dump(node), node.name


# ------------------------------------------------------------------ view only
def _set_file(world):
    (world.state / "link.json").write_text('{"view_only": true}')


def _set_flag(world):
    world.server.remote = remote_access.RemoteAccess(world.state, view_only=True)


def _set_broken(world):
    (world.state / "link.json").write_text('{"view_only": tru')


@pytest.mark.parametrize("how", [_set_file, _set_flag, _set_broken])
def test_a_view_only_machine_is_read_and_refuses_every_change(world, how):
    base = f"/api/runs/{RUN}/monitor/api/"
    how(world)
    assert _json(_ask(world, "/api/state"))["remote"]["view_only"] is True
    assert world.window.call("runs")["result"]["view_only"] is True
    assert world.window.call("dashboard_assets")["result"]["view_only"] is True
    writes = [(base + "command", {"name": "pause"}), ("/api/runs", {}), ("/api/shutdown", {}),
              ("/api/stop", {"id": RUN}), ("/api/manage/register", {}),
              ("/api/task-settings", {"action": "save"})]  # fmt: skip
    for path, body in writes:
        answer = _ask(world, path, "POST", json=body)
        assert answer["status"] == 403 and "view only from Mana" in _json(answer)["error"]
    assert world.monitor.commands == []
    assert [(r["path"], r["done"]) for r in _records(world)] == [(p, False) for p, _ in writes]
    # Reading, and what a page asks to check a form, still work.
    assert _ask(world, "/api/parameters", "POST", json={"text": "a: 1"})["status"] == 200
    assert _ask(world, base + "state")["status"] == 200


def test_a_view_only_machine_is_still_used_at_the_machine(world):
    _set_file(world)
    found = world.rig.dashboard.request("POST", "/api/parameters", {"text": "a: 1"})
    assert found == {"values": {"a": 1}}
    from alhazen.cli.machine_agent import AgentError

    with pytest.raises(AgentError) as refused:
        world.rig.dashboard.request("POST", "/api/stop", {"id": "none"})
    assert "view only" not in str(refused.value)
    assert _records(world) == []


def test_control_can_be_given_back_without_a_restart(world):
    path = f"/api/runs/{RUN}/monitor/api/command"
    _set_file(world)
    assert _ask(world, path, "POST", json={"name": "pause"})["status"] == 403
    (world.state / "link.json").write_text('{"view_only": false}')
    assert _ask(world, path, "POST", json={"name": "pause"})["status"] == 202


def test_the_commands_own_view_only_refuses_before_the_dashboard_is_asked(world, capfd):
    world.rig.forward.view_only = True
    asked = {"method": "POST", "path": "/api/stop", "json": {"id": RUN}}
    reply = world.window.call("dashboard", asked)
    assert reply["ok"] is False and "view only from Mana" in reply["error"]
    assert [r["path"] for r in _records(world)] == ["/api/stop"]
    assert world.window.call("runs")["result"]["view_only"] is True
    assert _ask(world, "/api/parameters", "POST", json={"text": "a: 1"})["status"] == 200


@pytest.mark.parametrize("value", ["view-only", "VIEW-ONLY", " view_only "])
def test_the_environment_makes_a_machine_view_only_and_keeps_the_link(value, tmp_path, monkeypatch):
    monkeypatch.setenv("ALHAZEN_DASHBOARD_LINK", value)
    assert terminal_link.link_enabled() is True
    assert remote_access.RemoteAccess(tmp_path).view_only() is True


# ------------------------------------------------------------------ the page's parts
def test_the_dashboards_page_comes_in_parts_with_their_sha256(world):
    listed = world.window.call("dashboard_assets")["result"]
    assert listed["view_only"] is False
    names = {"index.html" if path == "/" else path[1:] for path in PAGE_ASSETS}
    assert {a["name"] for a in listed["assets"]} == names
    for item in listed["assets"]:
        assert item["too_large"] is False, item
        got = world.window.call("dashboard_asset", {"name": item["name"]})["result"]
        raw = base64.b64decode(got["data"]) if "data" in got else got["text"].encode()
        assert hashlib.sha256(raw).hexdigest() == item["sha256"] == got["sha256"]
        assert len(raw) == item["size"]
        assert ("data" in got) == item["name"].endswith(".woff2")
    reply = world.window.call("dashboard_asset", {"name": "../dashboard.py"})
    assert reply["ok"] is False


def test_a_part_over_the_bound_is_listed_as_too_large_and_refused(world, monkeypatch):
    monkeypatch.setattr(terminal_link, "ASSET_MAX", 5000)
    listed = world.window.call("dashboard_assets")["result"]["assets"]
    assert {a["name"]: a["too_large"] for a in listed}["workspace_boot.js"] is True
    reply = world.window.call("dashboard_asset", {"name": "workspace_boot.js"})
    assert reply["ok"] is False and "larger than" in reply["error"]


# ------------------------------------------------------------------ the camera
def _pixels(data: bytes) -> tuple[int, int, int, bytes]:
    """(width, height, channels, pixels) of a PNG whose rows are not filtered."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    at, found = 8, {}
    while at < len(data):
        (size,) = struct.unpack(">I", data[at : at + 4])
        name, body = data[at + 4 : at + 8], data[at + 8 : at + 8 + size]
        assert struct.unpack(">I", data[at + 8 + size : at + 12 + size]) == (
            zlib.crc32(name + body),
        )
        found[name] = body
        at += 12 + size
    width, height, depth, colour, *_ = struct.unpack(">IIBBBBB", found[b"IHDR"])
    assert depth == 8
    channels = {0: 1, 2: 3}[colour]
    rows = zlib.decompress(found[b"IDAT"])
    row = width * channels + 1
    assert len(rows) == row * height and set(rows[::row]) == {0}
    return (
        width,
        height,
        channels,
        b"".join(rows[a + 1 : a + row] for a in range(0, len(rows), row)),
    )


def test_the_camera_flows_only_while_subscribed_and_at_most_ten_a_second(world):
    window, monitor = world.window, world.monitor
    time.sleep(0.3)
    assert monitor.camera_asked == []
    window.say({"t": "sub", "topic": "camera"})
    first = window.next_pub("camera")
    time.sleep(1.5)
    window.say({"t": "unsub", "topic": "camera"})
    time.sleep(0.4)
    pubs, asked = window.pubs("camera"), len(monitor.camera_asked)
    # The camera gives 60 frames a second here.
    assert 5 <= len(pubs) <= 19
    ts = [p["ts"] for p in pubs]
    assert (len(ts) - 1) / (ts[-1] - ts[0]) <= 10.5
    # The frames in between are dropped, never queued: each one sent was the newest.
    numbers = [p["data"]["seq"] for p in pubs]
    assert numbers == sorted(set(numbers)) and numbers[-1] - numbers[0] > 2 * len(numbers)
    assert monitor.camera_asked[0][1]["format"] == "rgb"
    time.sleep(0.4)
    assert len(monitor.camera_asked) == asked
    body = first["data"]["body"]
    assert first["data"]["run_id"] == RUN
    assert (body["width"], body["height"], body["step"]) == (8, 4, 1)
    assert body["content_type"] == "image/png"
    seq = first["data"]["seq"]
    assert _pixels(base64.b64decode(body["data"])) == (8, 4, 1, monitor.frame(seq))
    headers = {k.lower(): v for k, v in body["headers"].items()}
    assert headers["x-frame-seq"] == str(seq) and headers["x-frame-eyes"] == '[{"x": 3}]'


def test_a_slow_window_gets_newer_frames_not_a_backlog(world, monkeypatch):
    """While one publication is held up in the socket, the frames that come are dropped."""
    window, link = world.window, world.link
    real, sent = link._publish, []

    def slow(sock, topic, number, data):
        sent.append(data["seq"])
        time.sleep(0.5)
        return real(sock, topic, number, data)

    monkeypatch.setattr(link, "_publish", slow)
    window.say({"t": "sub", "topic": "camera"})
    _until(lambda: len(sent) >= 4)
    window.say({"t": "unsub", "topic": "camera"})
    assert all(later - earlier >= 20 for earlier, later in zip(sent, sent[1:], strict=False))
    # Another call is answered meanwhile.
    assert _ask(world, "/api/state")["status"] == 200


@pytest.mark.parametrize("channels", [1, 3])
def test_a_large_frame_is_reduced_to_fit_and_keeps_its_own_size(channels):
    width, height = 1280, 1024
    body = bytes((x * 7 + y * 3 + c) % 256 for y in range(height) for x in range(width)
                 for c in range(channels))  # fmt: skip
    headers = {"X-Frame-Format": "rgb8" if channels == 3 else "gray8", "X-Frame-Seq": "9",
               "X-Frame-Width": str(width), "X-Frame-Height": str(height)}  # fmt: skip
    picture = camera_picture(body, headers)
    assert picture is not None and (picture["width"], picture["height"]) == (width, height)
    step = picture["step"]
    wide, high, got, pixels = _pixels(base64.b64decode(picture["data"]))
    assert step > 1 and got == channels and len(pixels) <= link_camera.CAMERA_MAX
    assert (wide, high) == (-(-width // step), -(-height // step))
    x, y = wide - 1, high - 1
    at = (y * wide + x) * channels
    from_ = (y * step * width + x * step) * channels
    assert pixels[at : at + channels] == body[from_ : from_ + channels]
    assert len(json.dumps(picture)) < LINE_MAX


def test_an_answer_that_is_not_a_whole_frame_is_not_published():
    good = {"X-Frame-Width": "4", "X-Frame-Height": "2"}
    assert camera_picture(bytes(8), good) is not None
    assert camera_picture(bytes(7), good) is None
    assert camera_picture(bytes(8), {}) is None
    assert camera_picture(b"", {"X-Frame-Width": "0", "X-Frame-Height": "0"}) is None


# ------------------------------------------------------------------ what it is made of
def test_the_link_uses_only_the_standard_library_and_alhazen():
    for module in (link_forward, link_camera, remote_access):
        roots = set()
        for node in ast.walk(ast.parse(Path(module.__file__).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                roots.add((node.module or "").split(".")[0])
        assert roots - {"alhazen", "__future__"} <= set(sys.stdlib_module_names), module


def test_a_call_that_makes_no_sense_is_refused(world):
    for args in (None, [], "x"):
        with pytest.raises(LinkError):
            world.rig.forward.answer(args)
    assert world.window.call("dashboard", {"id": "nobody"})["ok"] is False


def test_what_a_view_only_page_may_still_ask_changes_nothing() -> None:
    from alhazen.cli.remote_access import is_write

    assert is_write("/api/library/refresh", {})  # registers copies found on disk
    assert not is_write("/api/estimate", {})


def test_a_record_line_cannot_start_another_or_steer_the_console(tmp_path, capsys) -> None:
    from alhazen.cli.remote_access import RemoteAccess

    RemoteAccess(tmp_path).record(
        "mana", "/api/runs", {"name": "x\nFrom Mana: /api/shutdown: done\x1b[2J"}, 403
    )
    shown = capsys.readouterr().out
    assert shown.count("\n") == 1 and "\x1b" not in shown
    assert "\\nFrom Mana" in shown
