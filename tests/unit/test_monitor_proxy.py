"""The dashboard's own live monitor page, asking a session's monitor through
the dashboard (cli/monitor_proxy.py)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from alhazen.cli.monitor_proxy import (
    GETS,
    POSTS,
    Gone,
    MonitorProxy,
    adapt_state,
    can_adapt,
    release,
)

TOKEN = "monitor-secret"


class _Monitor(BaseHTTPRequestHandler):
    seen: list[tuple[str, str, str | None, bytes]] = []

    def log_message(self, *args):
        pass

    def _reply(self, body: bytes = b""):
        if self.path.startswith("/api/state"):
            data = json.dumps({"status": "running", "panels": [{"section": "Behaviour"}]}).encode()
            kind = "application/json"
        elif self.path.startswith("/api/camera"):
            data, kind = b"\x01\x02", "application/octet-stream"
        elif self.path.startswith("/api/command") and body == b'{"name": "quit"}':
            self.send_response(409)
            data, kind = b'{"error": "not now"}', "application/json"
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        else:
            data, kind = b"{}", "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Frame-Seq", "7")
        self.send_header("Server-Secret", "no")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.seen.append(("GET", self.path, self.headers.get("X-Alhazen-Token"), b""))
        self._reply()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.seen.append(("POST", self.path, self.headers.get("X-Alhazen-Token"), body))
        self._reply(body)


class _Workspace:
    def __init__(self, url, version="3.9.9", status="running"):
        self.url, self.version, self.status = url, version, status

    def detail(self, run_id):
        if run_id != "r1":
            raise ValueError("Unknown run")
        return {"status": self.status, "monitor": self.url, "project": "p"}

    def project(self, project_id):
        return {"alhazen_version": self.version}


@pytest.fixture
def monitor():
    _Monitor.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Monitor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/?token={TOKEN}"
    server.shutdown()
    server.server_close()


def test_release_and_what_can_be_adapted():
    assert release("3.9.9") == (3, 9)
    assert release("3.16.0.dev1+g1") == (3, 16)
    assert release(None) is None and release("unknown") is None
    assert can_adapt("3.9.9") and can_adapt("3.14.0") and can_adapt("3.16.0") and can_adapt("4.0")
    assert not can_adapt("3.8.2") and not can_adapt(None) and not can_adapt("")


def test_state_of_an_older_release_reads_as_this_one():
    old = {"panels": [{"section": "Behaviour"}, {"section": "Gaze"}, "x"]}
    assert adapt_state(old, "3.9.9") == {
        "panels": [{"section": "Behavior"}, {"section": "Gaze"}, "x"],
        "calibration_routine": None,
    }
    assert (
        adapt_state({"panels": [{"section": "Behaviour"}]}, "3.14.0")["calibration_routine"] is None
    )
    kept = {"panels": [{"section": "Behaviour"}], "calibration_routine": {"routine": 1}}
    assert adapt_state(json.loads(json.dumps(kept)), "3.16.0") == kept
    assert adapt_state(json.loads(json.dumps(kept)), None) == kept


def test_get_carries_the_monitors_token_and_never_the_dashboards(monitor):
    proxy = MonitorProxy(_Workspace(monitor))
    status, data, kind, passed = proxy.get("r1", "state", {"after": "3", "token": "dashboard"})
    assert status == 200 and kind == "application/json"
    assert json.loads(data)["panels"] == [{"section": "Behavior"}]
    assert json.loads(data)["calibration_routine"] is None
    method, path, header, _ = _Monitor.seen[-1]
    assert method == "GET" and header == TOKEN
    assert "after=3" in path and f"token={TOKEN}" in path and "dashboard" not in path
    assert TOKEN.encode() not in data


def test_frame_headers_pass_and_others_do_not(monitor):
    status, data, kind, passed = MonitorProxy(_Workspace(monitor)).get("r1", "camera", {})
    assert (status, data, kind) == (200, b"\x01\x02", "application/octet-stream")
    assert {k.lower(): v for k, v in passed.items()} == {"x-frame-seq": "7"}


def test_post_passes_the_body_and_a_refusal_as_they_are(monitor):
    proxy = MonitorProxy(_Workspace(monitor))
    status, _, _, _ = proxy.post("r1", "command", b'{"name": "pause"}')
    assert status == 200
    assert _Monitor.seen[-1][0::3] == ("POST", b'{"name": "pause"}')
    assert _Monitor.seen[-1][2] == TOKEN
    status, data, _, _ = proxy.post("r1", "command", b'{"name": "quit"}')
    assert status == 409 and json.loads(data) == {"error": "not now"}


def test_only_the_monitors_own_channels(monitor):
    proxy = MonitorProxy(_Workspace(monitor))
    for name in ("", "state/../x", "page", "stop", "command"):
        with pytest.raises(FileNotFoundError):
            proxy.get("r1", name, {})
    for name in ("state", "quit", "x"):
        with pytest.raises(FileNotFoundError):
            proxy.post("r1", name, b"{}")
    assert GETS.isdisjoint(POSTS)
    assert _Monitor.seen == []


def test_a_finished_run_or_a_closed_monitor_is_gone(monitor):
    with pytest.raises(Gone):
        MonitorProxy(_Workspace(monitor, status="completed")).get("r1", "state", {})
    with pytest.raises(Gone):
        MonitorProxy(_Workspace(None)).get("r1", "state", {})
    with pytest.raises(Gone):
        MonitorProxy(_Workspace(f"http://127.0.0.1:1/?token={TOKEN}")).get("r1", "state", {})
    assert _Monitor.seen == []


def test_only_loopback_is_asked():
    with pytest.raises(ValueError):
        MonitorProxy(_Workspace("http://example.com:80/?token=t")).get("r1", "state", {})


def test_the_page_asks_through_the_dashboard(monitor):
    proxy = MonitorProxy(_Workspace(monitor))
    page = proxy.page("r1")
    assert 'const API_BASE = "/api/runs/r1/monitor";' in page
    assert page.index("API_BASE") < page.index("const STATIC_STATE")
    assert TOKEN not in page
    with pytest.raises(ValueError):
        proxy.page("nope")


class TestThroughTheDashboard:
    """The routes the dashboard gives the page (cli/dashboard.py)."""

    @pytest.fixture
    def server(self, tmp_path, monitor):
        from alhazen.cli.dashboard import DashboardServer
        from alhazen.cli.workspace import Workspace

        workspace = Workspace(tmp_path / "state")
        server = DashboardServer(workspace, 0)
        self.fake = _Workspace(monitor)
        server.monitors = MonitorProxy(self.fake)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        yield server
        server.shutdown()
        thread.join(10)
        server.server_close()
        server.uploads.close()
        server.library.close()
        workspace.close()

    def _ask(self, server, method, path, body=None, token=True):
        from http.client import HTTPConnection

        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        headers = {"X-Alhazen-Token": server.token} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        answer = (response.status, dict(response.getheaders()), response.read())
        connection.close()
        return answer

    def test_the_page_and_its_requests(self, server):
        status, headers, data = self._ask(server, "GET", "/api/runs/r1/monitor-page")
        assert status == 200 and headers["Content-Type"].startswith("text/html")
        assert b'const API_BASE = "/api/runs/r1/monitor";' in data
        assert "frame-ancestors 'self'" in headers["Content-Security-Policy"]
        status, headers, data = self._ask(server, "GET", "/api/runs/r1/monitor/api/state?after=2")
        assert status == 200 and json.loads(data)["calibration_routine"] is None
        status, headers, data = self._ask(server, "GET", "/api/runs/r1/monitor/api/camera")
        assert data == b"\x01\x02" and headers["X-Frame-Seq"] == "7"
        status, _, _ = self._ask(
            server, "POST", "/api/runs/r1/monitor/api/command", '{"name": "pause"}'
        )
        assert status == 200
        assert json.loads(_Monitor.seen[-1][3]) == {"name": "pause"}

    def test_nothing_without_the_dashboards_token(self, server):
        for method, path, body in (
            ("GET", "/api/runs/r1/monitor-page", None),
            ("GET", "/api/runs/r1/monitor/api/state", None),
            ("POST", "/api/runs/r1/monitor/api/command", '{"name": "quit"}'),
        ):
            status, _, data = self._ask(server, method, path, body, token=False)
            assert status in (401, 403), (path, status)
            assert TOKEN.encode() not in data
        assert _Monitor.seen == []

    def test_an_ended_run_answers_gone_with_no_error_status(self, server):
        self.fake.status = "completed"
        for method, path, body in (
            ("GET", "/api/runs/r1/monitor/api/state", None),
            ("POST", "/api/runs/r1/monitor/api/command", '{"name": "quit"}'),
        ):
            status, headers, data = self._ask(server, method, path, body)
            assert (status, data) == (204, b"")
            assert headers["X-Alhazen-Monitor"] == "gone"


def test_a_quiet_session_is_not_taken_for_one_that_ended() -> None:
    """The monitor holds a state request while nothing changes; the dashboard
    waits longer than that before it calls the monitor gone."""
    import inspect

    from alhazen.cli import monitor_proxy
    from alhazen.live_monitor import runtime

    held = inspect.signature(runtime._State.wait_after).parameters["timeout"].default
    assert held * 1.5 < monitor_proxy.UPSTREAM_TIMEOUT_S
    assert runtime._CAMERA_WAIT_MAX_MS / 1000 * 1.5 < monitor_proxy.UPSTREAM_TIMEOUT_S
