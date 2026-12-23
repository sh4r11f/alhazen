"""`alhazen machine link` (cli/terminal_link.py) between a fake terminal window (a local
socket speaking the window's app protocol) and a fake dashboard that answers the monitor
routes the way the dashboard and the monitor do, serving the real Live Monitor page."""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import socket
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from alhazen.cli import terminal_link
from alhazen.cli.main import main
from alhazen.cli.monitor_proxy import MonitorProxy
from alhazen.cli.terminal_link import (
    CALLS,
    TOPICS,
    Link,
    OwnedLink,
    find_window,
    link_enabled,
    page_parts,
)

TOKEN = "t" * 32
PAGE_TOKEN = "p" * 24
RUN = "20260101-120000-abcd"
# The fake monitor holds a long poll this long at most, so the tests stay quick.
HOLD_S = 0.15


def _until(test, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not test():
        assert time.monotonic() < deadline, "that did not happen in time"
        time.sleep(0.02)


def _where(thread: threading.Thread | None) -> str:
    """Where a thread that should have ended is: what a failure here needs to say."""
    frame = sys._current_frames().get(thread.ident or 0) if thread is not None else None
    if frame is None:
        return "the thread has ended"
    return "the link's thread is still in:\n" + "".join(traceback.format_stack(frame))


class _Window:
    """A terminal window's side of the app channel: one listening socket, a run file."""

    def __init__(self, run_dir: Path, sid: str = "s_window1") -> None:
        self.sid = sid
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.path = run_dir / f"{sid}.json"
        run_dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"port": self.port, "token": TOKEN, "pid": os.getpid(), "version": "2.5.0"})
        )
        self.conn: socket.socket | None = None
        self.hello: dict | None = None
        self.lines: list[dict] = []
        self.cond = threading.Condition()
        self.calls = 0
        # What it says to a hello: "ready", "error" (it refuses), or None (nothing at all).
        self.answer: str | None = "ready"
        self.hellos = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._read, args=(conn,), daemon=True).start()

    def _read(self, conn: socket.socket) -> None:
        buffer = b""
        first = True
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                buffer += data
                *lines, buffer = buffer.split(b"\n")
                for line in lines:
                    message = json.loads(line)
                    if first:
                        first = False
                        assert message["t"] == "hello" and message["token"] == TOKEN
                        with self.cond:
                            self.hello, self.conn = message, conn
                            self.cond.notify_all()
                        self.hellos += 1
                        if self.answer == "ready":
                            self.say({"t": "ready", "app": message["app"], "sid": self.sid})
                        elif self.answer == "error":
                            self.say({"t": "error", "error": "no app channel here"})
                        continue
                    with self.cond:
                        self.lines.append(message)
                        self.cond.notify_all()
        except OSError:
            pass
        with self.cond:
            if self.conn is conn:
                self.conn = None
            self.cond.notify_all()

    def say(self, message: dict) -> None:
        assert self.conn is not None
        self.conn.sendall(json.dumps(message).encode() + b"\n")

    def wait(self, test, timeout: float = 10.0):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                found = test()
                if found:
                    return found
                left = deadline - time.monotonic()
                assert left > 0, "the link did not do that in time"
                self.cond.wait(left)

    def joined(self) -> dict:
        self.wait(lambda: self.conn is not None and self.hello)
        assert self.hello is not None
        return self.hello

    def call(self, name: str, args: dict | None = None) -> dict:
        self.calls += 1
        key = f"c{self.calls}"
        self.say({"t": "call", "id": key, "name": name, "args": args})
        return self.wait(
            lambda: next(
                (m for m in self.lines if m.get("t") == "reply" and m.get("id") == key), None
            )
        )

    def pubs(self, topic: str) -> list[dict]:
        with self.cond:
            return [m for m in self.lines if m.get("t") == "pub" and m.get("topic") == topic]

    def next_pub(self, topic: str, after: int = 0, test=lambda m: True) -> dict:
        return self.wait(
            lambda: next((m for m in self.pubs_unlocked(topic)[after:] if test(m)), None)
        )

    def pubs_unlocked(self, topic: str) -> list[dict]:
        return [m for m in self.lines if m.get("t") == "pub" and m.get("topic") == topic]

    def drop(self) -> None:
        """The window goes away: its socket and its run file with it."""
        conn = self.conn
        self.server.close()
        if conn is not None:
            # shutdown, not only close: a reader blocked in recv keeps a closed socket open.
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
            conn.close()
        # Windows refuses to remove a file for the moment a link has it open to read it.
        for _ in range(200):
            try:
                self.path.unlink(missing_ok=True)
                return
            except PermissionError:
                time.sleep(0.01)
        self.path.unlink(missing_ok=True)


class _Rig:
    """What a dashboard and one run's monitor hold, and every request they were sent."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.requests: list[tuple[str, str]] = []
        self.active: str | None = RUN
        self.ended = False
        self.starting = False  # the run is going, its monitor is not up yet
        # What the dashboard says of a link of its own; None for one that says nothing.
        self.terminal_link: dict | None = None
        self.revision = 1
        self.streams = {"gaze": True, "camera": False}
        self.samples: list[list[float]] = []
        self.trial: tuple[int, dict] | None = None
        self.trial_state: dict | None = None
        self.acks: tuple[int, list] = (0, [])
        self.runs = [
            {"id": RUN, "name": "Gabor", "task": "detect", "mode": "simulate", "status": "running",
             "started": "2026-01-01T12:00:00", "project": "abc", "seed": 3},
            {"id": "20251231-090000-ffff", "name": "Gabor", "task": "detect", "mode": "test",
             "status": "completed", "started": "2025-12-31T09:00:00",
             "finished": "2025-12-31T09:10:00", "project": "abc"},
        ]  # fmt: skip

    # What the workspace is to the real MonitorProxy, which writes the page.
    def detail(self, run_id: str) -> dict:
        if run_id not in {r["id"] for r in self.runs}:
            raise ValueError("Unknown run")
        return {"status": "running", "monitor": "http://127.0.0.1:1/?token=secret-monitor-token"}

    def change(self, **values) -> None:
        with self.cond:
            for name, value in values.items():
                setattr(self, name, value)
            self.cond.notify_all()

    def add_gaze(self, *samples: list[float]) -> None:
        with self.cond:
            self.samples.extend(samples)
            self.cond.notify_all()

    def state_body(self) -> dict:
        return {"revision": self.revision, "status": "running", "panels": []}

    def channel(self, name: str, query: dict[str, str]):
        """(status, body, headers) as the monitor answers, through the dashboard."""
        deadline = time.monotonic() + HOLD_S
        with self.cond:
            if name == "streams":
                return 200, self.streams, {}
            if name == "state":
                asked = int(query.get("revision", "0"))
                while self.revision <= asked and time.monotonic() < deadline and not self.ended:
                    self.cond.wait(0.02)
                return 200, self.state_body(), {}
            after = int(query["after"])
            assert query["wait_ms"] == "2000"  # what the page sends

            def newest():
                if name == "gaze" and len(self.samples) > after:
                    return 200, {"seq": len(self.samples), "missed": 0,
                                 "samples": self.samples[after:]}, {}  # fmt: skip
                if name == "trial" and self.trial and self.trial[0] > after:
                    return 200, self.trial[1], {"X-Trial-Seq": str(self.trial[0])}
                if name == "trial_state" and self.trial_state and self.trial_state["seq"] > after:
                    return 200, self.trial_state, {}
                if name == "commands" and self.acks[0] > after:
                    return 200, {"seq": self.acks[0], "commands": self.acks[1]}, {}
                return None

            while newest() is None and time.monotonic() < deadline and not self.ended:
                self.cond.wait(0.02)
            return newest() or (204, None, {})


def _dashboard(rig: _Rig) -> ThreadingHTTPServer:
    monitors = MonitorProxy(rig)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status: int, data: bytes, kind: str, headers: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if status != 204:
                self.wfile.write(data)

        def _json(self, payload, status: int = 200, headers: dict | None = None):
            self._send(status, json.dumps(payload).encode(), "application/json", headers)

        def do_GET(self):
            rig.requests.append(("GET", self.path))
            if self.headers.get("X-Alhazen-Token") != PAGE_TOKEN:
                return self._json({"error": "Forbidden"}, 403)
            parts = urlsplit(self.path)
            path = parts.path
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            if path == "/api/state":
                state = {"projects": [], "runs": rig.runs, "active": rig.active,
                         "directory": "/somewhere/private"}  # fmt: skip
                if rig.terminal_link is not None:
                    state["terminal_link"] = rig.terminal_link
                return self._json(state)
            if path.endswith("/monitor-page"):
                page = monitors.page(path.split("/")[3])
                return self._send(200, page.encode(), "text/html; charset=utf-8")
            if "/monitor/api/" in path:
                if rig.ended or rig.starting:
                    return self._send(204, b"", "text/plain", {"X-Alhazen-Monitor": "gone"})
                status, body, headers = rig.channel(path.rsplit("/", 1)[1], query)
                if rig.ended:
                    return self._send(204, b"", "text/plain", {"X-Alhazen-Monitor": "gone"})
                if status == 204:
                    return self._send(204, b"", "application/json")
                return self._json(body, 200, headers)
            if path.startswith("/api/runs/"):
                detail = {**rig.runs[0], **rig.detail(path.split("/")[3]), "log": "x"}
                if rig.ended:
                    detail["status"] = "completed"
                return self._json(detail)
            return self._json({"error": "Not found"}, 404)

        def do_POST(self):
            rig.requests.append(("POST", self.path))
            self._json({"error": "this test's dashboard takes no POST"}, 405)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def world(tmp_path):
    """A dashboard holding a state folder, a window with a run file, and a link between."""
    rig = _Rig()
    server = _dashboard(rig)
    state = tmp_path / "state"
    state.mkdir()
    (state / "server.json").write_text(
        json.dumps({"url": f"http://127.0.0.1:{server.server_address[1]}/#token={PAGE_TOKEN}"})
    )
    run_dir = tmp_path / "run"
    window = _Window(run_dir)
    logged: list[str] = []
    link = Link(state, run_dir=run_dir, log=logged.append, retry_s=0.05)
    thread = threading.Thread(target=link.run_forever, daemon=True)
    thread.start()
    world = argparse.Namespace(rig=rig, server=server, state=state, run_dir=run_dir,
                               window=window, link=link, logged=logged, thread=thread)  # fmt: skip
    yield world
    link.stop()
    thread.join(5)
    world.window.drop()
    server.shutdown()
    server.server_close()
    assert not thread.is_alive(), _where(thread)
    # Whatever a test did, the link only ever read: nothing here asked it for a change.
    assert {method for method, _ in rig.requests} <= {"GET"}


def test_hello_names_the_app_its_calls_and_topics(world):
    hello = world.window.joined()
    assert hello["app"] == "alhazen"
    assert hello["calls"] == list(CALLS)
    assert set(CALLS) == {"runs", "snapshot", "assets", "asset", "dashboard", "dashboard_assets",
                          "dashboard_asset"}  # fmt: skip
    assert hello["topics"] == list(TOPICS)
    assert set(TOPICS) == {"gaze", "trial", "trial_state", "state", "streams", "commands",
                           "camera"}  # fmt: skip
    _until(lambda: any("joined terminal window s_window1" in line for line in world.logged))


def test_clock_answers_with_this_computers_monotonic_time(world):
    window = world.window
    window.joined()
    before = time.monotonic()
    window.say({"t": "clock", "id": "k1"})
    answer = window.wait(lambda: next((m for m in window.lines if m.get("t") == "clock"), None))
    assert answer["id"] == "k1" and before <= answer["ts"] <= time.monotonic()


def test_runs_lists_what_the_dashboard_knows_and_no_more(world):
    world.window.joined()
    reply = world.window.call("runs")
    assert reply["ok"] is True
    runs = reply["result"]["runs"]
    assert runs[0] == {
        "run_id": RUN, "experiment": "Gabor", "task": "detect", "mode": "simulate",
        "started": "2026-01-01T12:00:00", "finished": None, "state": "running",
        "active": True, "monitor": True, "watch_only": None,
    }  # fmt: skip
    assert runs[1]["state"] == "completed" and runs[1]["monitor"] is False
    assert reply["result"]["active"] == RUN
    # No folder of this computer and no monitor address or token leaves it.
    text = json.dumps(reply)
    assert "private" not in text and "secret-monitor-token" not in text and "127.0.0.1" not in text


def test_snapshot_is_the_monitors_state_and_streams(world):
    world.window.joined()
    reply = world.window.call("snapshot", {"run_id": RUN})
    assert reply["ok"] is True
    assert reply["result"] == {
        "run_id": RUN,
        "state": {"revision": 1, "status": "running", "panels": []},
        "streams": {"gaze": True, "camera": False},
    }
    assert world.window.call("snapshot", {})["error"] == "Say which run (run_id)"
    assert world.window.call("snapshot", {"run_id": "../x"})["ok"] is False


def test_each_asset_comes_with_its_sha256_and_together_they_are_the_page(world):
    window = world.window
    window.joined()
    page = MonitorProxy(world.rig).page(RUN)
    listed = window.call("assets", {"run_id": RUN})["result"]["assets"]
    assert [a["name"] for a in listed] == ["index.html", "live_monitor.css", "live_monitor.js",
                                           "fonts.css"]  # fmt: skip
    got = {}
    for entry in listed:
        reply = window.call("asset", {"run_id": RUN, "name": entry["name"]})
        assert reply["ok"] is True, reply
        asset = reply["result"]
        text = asset["text"]
        assert asset["sha256"] == entry["sha256"] == hashlib.sha256(text.encode()).hexdigest()
        assert asset["size"] == entry["size"] == len(text.encode()) > 0
        assert asset["content_type"] == entry["content_type"]
        assert asset["encoding"] == "text" and asset["run_id"] == RUN
        got[entry["name"]] = text
    encoded = window.call("asset", {"run_id": RUN, "name": "live_monitor.css",
                                    "encoding": "base64"})["result"]  # fmt: skip
    assert base64.b64decode(encoded["data"]).decode() == got["live_monitor.css"]
    assert encoded["encoding"] == "base64" and "text" not in encoded
    # The parts are the page the dashboard frames, less the line naming this dashboard.
    index = got["index.html"]
    assert "API_BASE" not in index and "const STATIC_STATE = null;" in index
    whole = index.replace("__STYLE__", got["fonts.css"] + got["live_monitor.css"]).replace(
        "__SCRIPT__", got["live_monitor.js"]
    )
    base = f'<script>const API_BASE = "/api/runs/{RUN}/monitor";</script>\n'
    assert whole.replace("<script>const STATIC_STATE", base + "<script>const STATIC_STATE") == page
    assert "@font-face" not in got["live_monitor.css"] and "@font-face" in got["fonts.css"]
    assert not any(entry["too_large"] for entry in listed)
    assert "async function api(path, options)" in got["live_monitor.js"]
    refused = window.call("asset", {"run_id": RUN, "name": "../secret"})
    assert refused["ok"] is False and "No asset of that name" in refused["error"]
    assert window.call("nothing")["ok"] is False


def test_an_asset_over_the_bound_is_listed_as_too_large_and_refused(world, monkeypatch):
    window = world.window
    window.joined()
    monkeypatch.setattr(terminal_link, "ASSET_MAX", 50_000)
    listed = window.call("assets", {"run_id": RUN})["result"]["assets"]
    large = [entry["name"] for entry in listed if entry["too_large"]]
    assert "live_monitor.js" in large and "index.html" not in large
    reply = window.call("asset", {"run_id": RUN, "name": "live_monitor.js"})
    assert reply["ok"] is False and "larger than 50000 bytes" in reply["error"]
    assert window.call("asset", {"run_id": RUN, "name": "index.html"})["ok"] is True


def test_a_reply_too_long_for_one_line_is_refused_not_dropped(world, monkeypatch):
    world.window.joined()
    monkeypatch.setattr(terminal_link, "LINE_MAX", 20_000)
    reply = world.window.call("asset", {"run_id": RUN, "name": "live_monitor.js"})
    assert reply == {"t": "reply", "id": "c1", "ok": False,
                     "error": "The answer is too large to send"}  # fmt: skip


def _feed(rig: _Rig, topic: str, step: int) -> dict:
    """Give the monitor something new on one channel; the body its endpoint then answers."""
    if topic == "gaze":
        rig.add_gaze([1, 0.1 * step, 10.0 * step, -5.0])
        return {"seq": len(rig.samples), "missed": 0, "samples": [rig.samples[-1]]}
    if topic == "trial":
        rig.change(trial=(step, {"trial_index": step, "shapes": []}))
        return rig.trial[1]
    if topic == "trial_state":
        rig.change(trial_state={"seq": step, "trial_index": 1, "phase": "stimulus"})
        return rig.trial_state
    if topic == "commands":
        rig.change(acks=(step, [{"id": "a", "status": "applied"}]))
        return {"seq": step, "commands": rig.acks[1]}
    if topic == "state":
        rig.change(revision=step + 1)
        return rig.state_body()
    rig.change(streams={"gaze": step % 2 == 0, "camera": False})
    return rig.streams


def _is(topic: str, body: dict):
    """Whether a publication carries that answer (a gaze answer holds every sample the
    link had not seen yet, so only its end is compared)."""

    def test(pub: dict) -> bool:
        got = pub["data"].get("body")
        if topic == "gaze" and got:
            return got["seq"] == body["seq"] and got["samples"][-1] == body["samples"][-1]
        return got == body

    return test


# The camera has its own tests (test_link_dashboard.py): its body is not the channel's JSON.
@pytest.mark.parametrize("topic", [t for t in TOPICS if t != "camera"])
def test_a_topic_flows_only_while_subscribed(world, topic, monkeypatch):
    monkeypatch.setattr(terminal_link, "STREAMS_EVERY_S", 0.05)
    window, rig = world.window, world.rig
    window.joined()
    channel = "/monitor/api/" + topic
    asked = lambda: sum(1 for _, path in rig.requests if channel in path.split("?")[0] + "?")  # noqa: E731
    _feed(rig, topic, 1)
    time.sleep(0.3)
    assert asked() == 0 and window.pubs(topic) == []  # nobody listens: the monitor is not asked

    window.say({"t": "sub", "topic": topic})
    before = time.monotonic()
    body = _feed(rig, topic, 2)
    pub = window.next_pub(topic, test=_is(topic, body))
    assert pub["data"]["run_id"] == RUN
    assert before <= pub["ts"] <= time.monotonic()
    expected = {"gaze": 2, "trial": 2, "trial_state": 2, "commands": 2, "state": 3}
    if topic in expected:
        assert pub["data"]["seq"] == expected[topic]  # what the page would send back
    numbers = [m["seq"] for m in window.pubs(topic)]
    assert numbers == list(range(1, len(numbers) + 1))
    body = _feed(rig, topic, 3)
    again = window.next_pub(topic, test=_is(topic, body))
    assert again["data"]["seq"] > pub["data"]["seq"]

    window.say({"t": "unsub", "topic": topic})
    time.sleep(0.5)  # a request already held ends; no new one starts
    quiet, count = asked(), len(window.pubs(topic))
    _feed(rig, topic, 4)
    time.sleep(0.4)
    assert asked() == quiet and len(window.pubs(topic)) == count
    others = [m for m in window.lines if m.get("t") == "pub" and m["topic"] != topic]
    assert others == []


def test_it_joins_the_window_again_after_the_window_restarts(world):
    first = world.window
    first.joined()
    first.say({"t": "sub", "topic": "gaze"})
    world.rig.add_gaze([1, 0.1, 1.0, 1.0])
    first.next_pub("gaze")
    first.drop()
    _until(lambda: any("waiting for one" in line for line in world.logged))
    asked = len(world.rig.requests)
    time.sleep(0.4)
    # With no window there is nobody to publish to: the feeds stopped with the connection.
    assert [r for r in world.rig.requests[asked:] if "/monitor/api/" in r[1]] == []

    second = _Window(world.run_dir, "s_window2")
    world.window = second
    assert second.joined()["app"] == "alhazen"
    assert second.call("runs")["ok"] is True
    time.sleep(0.3)
    assert second.pubs("gaze") == []  # a new window subscribes for itself
    second.say({"t": "sub", "topic": "gaze"})
    assert second.next_pub("gaze")["data"]["body"]["samples"] == [[1, 0.1, 1.0, 1.0]]


def test_a_newer_link_in_the_same_window_ends_this_one(world):
    world.window.joined()
    world.window.say({"t": "bye", "reason": "replaced"})
    world.thread.join(5)
    assert not world.thread.is_alive()
    assert "another alhazen link joined this terminal window; this one stops" in world.logged


def test_the_run_ending_mid_stream_is_said_once_and_the_next_run_flows(world):
    window, rig = world.window, world.rig
    window.joined()
    for topic in ("gaze", "state"):
        window.say({"t": "sub", "topic": topic})
    rig.add_gaze([1, 0.1, 1.0, 1.0])
    window.next_pub("gaze")
    rig.change(ended=True)
    for topic in ("gaze", "state"):
        ended = window.next_pub(topic, test=lambda m: m["data"].get("ended"))
        assert ended["data"] == {"run_id": RUN, "ended": True}
    time.sleep(0.4)
    assert len([m for m in window.pubs("gaze") if m["data"].get("ended")]) == 1
    asked = len(rig.requests)
    time.sleep(0.3)
    # An ended run's monitor is not asked again; only the dashboard is asked for a new run.
    assert [r for r in rig.requests[asked:] if "/monitor/api/" in r[1]] == []
    reply = window.call("snapshot", {"run_id": RUN})
    assert reply["ok"] is False and reply["error"] == "The run has ended"

    new = "20260102-080000-beef"
    rig.runs.insert(0, {**rig.runs[0], "id": new})
    rig.change(ended=False, samples=[[1, 0.2, 7.0, 7.0]], active=new)
    pub = window.next_pub("gaze", test=lambda m: m["data"]["run_id"] == new)
    assert pub["data"]["seq"] == 1 and pub["data"]["body"]["samples"] == [[1, 0.2, 7.0, 7.0]]


def test_a_run_whose_monitor_is_not_up_yet_is_waited_for_not_called_ended(world):
    window, rig = world.window, world.rig
    rig.change(starting=True)
    window.joined()
    window.say({"t": "sub", "topic": "gaze"})
    time.sleep(0.5)
    assert window.pubs("gaze") == []
    rig.change(starting=False, samples=[[1, 0.1, 2.0, 2.0]])
    assert window.next_pub("gaze")["data"]["body"]["samples"] == [[1, 0.1, 2.0, 2.0]]


def test_a_run_that_finished_between_two_asks_is_still_said_to_have_ended(world):
    window, rig = world.window, world.rig
    window.joined()
    window.say({"t": "sub", "topic": "gaze"})
    rig.add_gaze([1, 0.1, 1.0, 1.0])
    window.next_pub("gaze")
    rig.change(active=None)  # the dashboard has no run any more; the monitor never said gone
    ended = window.next_pub("gaze", test=lambda m: m["data"].get("ended"))
    assert ended["data"] == {"run_id": RUN, "ended": True}
    time.sleep(0.4)
    assert len([m for m in window.pubs("gaze") if m["data"].get("ended")]) == 1


def test_with_no_run_nothing_is_asked_of_a_monitor(world):
    world.rig.change(active=None)
    world.window.joined()
    world.window.say({"t": "sub", "topic": "gaze"})
    time.sleep(0.4)
    assert [r for r in world.rig.requests if "/monitor/api/" in r[1]] == []
    assert world.window.pubs("gaze") == []


def test_the_dashboard_going_away_is_an_answer_and_it_is_found_again(world):
    window = world.window
    window.joined()
    record = world.state / "server.json"
    kept = record.read_text()
    record.unlink()
    reply = window.call("runs")
    assert reply["ok"] is False and reply["error"] == "The dashboard is not running"
    window.say({"t": "sub", "topic": "gaze"})
    time.sleep(0.3)
    assert window.pubs("gaze") == []
    record.write_text(kept)  # the dashboard is back (a restart writes its record anew)
    world.rig.add_gaze([1, 0.1, 1.0, 1.0])
    assert window.next_pub("gaze")["data"]["run_id"] == RUN
    assert window.call("runs")["ok"] is True


def test_the_command_says_plainly_when_the_dashboard_is_not_running(world, capsys, tmp_path):
    empty = tmp_path / "no-dashboard"
    empty.mkdir()
    code = main(["machine", "link", "--state-dir", str(empty), "--run-dir", str(world.run_dir)])
    assert code == 2
    err = capsys.readouterr().err
    assert "LINK: The dashboard is not running for" in err and "alhazen dashboard" in err
    assert "Traceback" not in err


def test_the_command_says_plainly_when_no_terminal_window_is_running(capsys, tmp_path):
    code = main(["machine", "link", "--state-dir", str(tmp_path), "--run-dir", str(tmp_path / "r")])
    assert code == 2
    assert "LINK: No terminal window is running on this computer." in capsys.readouterr().err
    code = main(["machine", "link", "--run-dir", str(tmp_path / "r"), "--sid", "s_12ab"])
    assert code == 2
    assert "LINK: No terminal window s_12ab is running" in capsys.readouterr().err


def test_find_window_takes_the_newest_live_window_or_the_one_named(tmp_path):
    def write(sid: str, pid: int, age: float, **more) -> None:
        path = tmp_path / f"{sid}.json"
        path.write_text(json.dumps({"port": 5000, "token": "x", "pid": pid, **more}))
        at = time.time() - age
        os.utime(path, (at, at))

    write("s_old", 1, 300)
    write("s_new", 2, 10)
    write("s_dead", 3, 1)
    (tmp_path / "s_torn.json").write_text("{")
    (tmp_path / "notes.txt").write_text("x")
    alive = lambda pid: pid in (1, 2)  # noqa: E731
    assert find_window(tmp_path, alive=alive)[0] == "s_new"
    assert find_window(tmp_path, "s_old", alive)[0] == "s_old"
    assert find_window(tmp_path, "old", alive)[0] == "s_old"
    assert find_window(tmp_path, "s_dead", alive) is None
    assert find_window(tmp_path / "absent", alive=alive) is None
    assert terminal_link.pid_alive(os.getpid()) and not terminal_link.pid_alive("x")


def test_the_page_in_a_form_it_cannot_read_is_said():
    with pytest.raises(terminal_link.LinkError):
        page_parts("<html>nothing here</html>")


def test_the_link_uses_only_the_standard_library_and_alhazen():
    import ast

    tree = ast.parse(Path(terminal_link.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            roots.add((node.module or "").split(".")[0])
    import sys

    assert roots - {"alhazen", "__future__"} <= set(sys.stdlib_module_names)
    # Outside the `dashboard` call (link_forward.py) it reads and sends no POST.
    asked = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "Request"
    ]
    assert asked
    for call in asked:
        given = {word.arg: word.value for word in call.keywords}
        assert "data" not in given and len(call.args) == 1
        assert isinstance(given["method"], ast.Constant) and given["method"].value == "GET"


# ---------------------------------------------------------------- the dashboard's own link
@pytest.fixture
def owned(tmp_path):
    """A dashboard's state folder, an empty run folder, and the dashboard's own link."""
    rig = _Rig()
    server = _dashboard(rig)
    state = tmp_path / "state"
    state.mkdir()
    (state / "server.json").write_text(
        json.dumps({"url": f"http://127.0.0.1:{server.server_address[1]}/#token={PAGE_TOKEN}"})
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    logged: list[str] = []
    link = OwnedLink(state, run_dir=run_dir, log=logged.append, retry_s=0.05)
    windows: list[_Window] = []

    def window(sid: str, **more) -> _Window:
        made = _Window(run_dir, sid)
        if more:
            record = {**json.loads(made.path.read_text()), **more}
            made.path.write_text(json.dumps({k: v for k, v in record.items() if v is not None}))
        windows.append(made)
        return made

    yield argparse.Namespace(rig=rig, state=state, run_dir=run_dir, logged=logged, link=link,
                             window=window, server=server)  # fmt: skip
    link.close(5)
    for made in windows:
        made.drop()
    server.shutdown()
    server.server_close()
    assert not link.alive(), _where(link._thread)
    assert {method for method, _ in rig.requests} <= {"GET"}


def _waits(owned) -> int:
    return sum("waiting for one" in line for line in owned.logged)


def test_with_no_window_it_waits_saying_so_once_and_joins_one_when_it_comes(owned):
    owned.link.start()
    _until(lambda: _waits(owned) == 1)
    time.sleep(0.5)  # ten looks or so
    assert owned.logged == ["no terminal window to join; waiting for one"]
    assert owned.link.status() == {"enabled": True, "attached": False, "window": None}

    window = owned.window("s_first")
    assert window.joined()["app"] == "alhazen"
    _until(lambda: owned.link.status()["attached"])
    assert owned.link.status() == {"enabled": True, "attached": True, "window": "s_first"}
    assert window.call("runs")["ok"] is True


def test_it_joins_the_newest_live_window(owned):
    old = owned.window("s_old")
    at = time.time() - 600
    os.utime(old.path, (at, at))
    new = owned.window("s_new")
    owned.link.start()
    new.joined()
    time.sleep(0.2)
    assert old.hello is None
    assert owned.link.status()["window"] == "s_new"


def test_when_its_window_closes_it_joins_another_or_waits_for_a_new_one(owned):
    other = owned.window("s_other")
    at = time.time() - 600
    os.utime(other.path, (at, at))
    newest = owned.window("s_newest")
    owned.link.start()
    newest.joined()
    newest.drop()
    assert other.joined()["app"] == "alhazen"
    _until(lambda: owned.link.status()["window"] == "s_other")
    other.drop()
    _until(lambda: _waits(owned) == 1)
    assert owned.link.status() == {"enabled": True, "attached": False, "window": None}
    third = owned.window("s_third")
    third.joined()
    _until(lambda: owned.link.status()["window"] == "s_third")
    assert owned.link.alive()


def test_a_run_file_left_by_a_window_that_is_gone_does_not_hide_a_live_one(owned):
    live = owned.window("s_live")
    at = time.time() - 600
    os.utime(live.path, (at, at))
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]
    (owned.run_dir / "s_stale.json").write_text(
        json.dumps({"port": port, "token": TOKEN, "pid": os.getpid()})
    )
    owned.link.start()
    assert live.joined()["app"] == "alhazen"
    assert not any("stale" in line for line in owned.logged)


@pytest.mark.parametrize("version", ["2.4.9", "1.9", "v2.4.0-beta"])
def test_a_window_of_an_older_terminal_is_not_asked_and_it_waits_quietly(owned, version):
    old = owned.window("s_old", version=version)
    owned.link.start()
    _until(lambda: _waits(owned) == 1)
    time.sleep(0.4)
    assert old.hello is None
    assert owned.logged == ["no terminal window to join; waiting for one"]
    # The terminal is updated: the same window id, a new run file.
    old.path.write_text(json.dumps({**json.loads(old.path.read_text()), "version": "2.5.0"}))
    assert old.joined()["app"] == "alhazen"


def test_offers_channel_reads_the_run_file():
    offers = terminal_link.offers_channel
    assert offers({"port": 1, "token": "t"})  # 2.5.0 writes no version
    assert offers({"port": 1, "token": "t", "version": "2.5.0"})
    assert offers({"port": 1, "token": "t", "version": "3.0"})
    assert offers({"port": 1, "token": "t", "version": "nightly"})
    assert not offers({"port": 1, "token": "t", "version": "2.4.12"})
    assert not offers({"port": 1})  # an older terminal: no app channel, no token
    assert not offers({"token": "t"})
    assert not offers({"port": "x", "token": "t"})


def test_a_window_that_refuses_is_said_once_and_left_alone(owned):
    refusing = owned.window("s_refuses")
    refusing.answer = "error"
    owned.link.start()
    _until(lambda: _waits(owned) == 1)
    time.sleep(0.4)
    assert refusing.hellos == 1
    assert owned.logged == [
        "terminal window s_refuses refused: no app channel here",
        "no terminal window to join; waiting for one",
    ]
    assert owned.link.status()["attached"] is False
    # The same id with a new port and token is a new window.
    refusing.drop()
    again = owned.window("s_refuses")
    assert again.joined()["app"] == "alhazen"


def test_a_window_that_never_answers_the_hello_is_waited_on_quietly(owned):
    assert owned.link.link is not None
    owned.link.link.join_s = 0.1
    silent = owned.window("s_silent")
    silent.answer = None
    owned.link.start()
    _until(lambda: silent.hellos >= 3)
    assert owned.logged == ["no terminal window to join; waiting for one"]
    assert owned.link.status() == {"enabled": True, "attached": False, "window": None}


class _Stale:
    """The link's socket, which from ``armed`` on has nothing to read whatever ``select``
    said: a read that waits never returns, one that does not wait says so."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.armed = False
        self.reading = threading.Event()
        self.release = threading.Event()
        self.closed_by: list[str] = []
        self.shut_by: list[str] = []

    def __getattr__(self, name: str):
        return getattr(self.sock, name)

    def fileno(self) -> int:
        return self.sock.fileno()

    def recv(self, size: int) -> bytes:
        if not self.armed:
            return self.sock.recv(size)
        self.reading.set()
        if self.sock.gettimeout() == 0:
            raise BlockingIOError
        self.release.wait()
        raise OSError("closed under a waiting read")

    def shutdown(self, how: int) -> None:
        self.shut_by.append(threading.current_thread().name)
        self.sock.shutdown(how)

    def close(self) -> None:
        self.closed_by.append(threading.current_thread().name)
        self.sock.close()


def test_close_ends_a_thread_whose_socket_was_readable_and_then_had_nothing(owned, monkeypatch):
    """What left the thread in ``sock.recv`` after ``close``: ``select`` says there is
    something to read, there is not by the time it is read, and then the link is stopped."""
    made: list[_Stale] = []
    connect, wait = socket.create_connection, terminal_link.select.select

    def connected(*args, **kwargs):
        made.append(_Stale(connect(*args, **kwargs)))
        return made[-1]

    def readable(reads, writes, others, timeout=None):
        stale = [each for each in reads if isinstance(each, _Stale) and each.armed]
        if not stale:
            return wait(reads, writes, others, timeout)
        time.sleep(0.001)
        found = wait(reads, writes, others, 0)
        return [*stale, *(each for each in found[0] if each not in stale)], found[1], found[2]

    monkeypatch.setattr(terminal_link.socket, "create_connection", connected)
    monkeypatch.setattr(terminal_link.select, "select", readable)
    window = owned.window("s_stale")
    owned.link.start()
    window.joined()
    _until(lambda: owned.link.status()["attached"])
    held = made[-1]
    try:
        held.armed = True
        assert held.reading.wait(5), "the link never read its socket"
        started = time.monotonic()
        owned.link.close(2)
        assert not owned.link.alive(), _where(owned.link._thread)
        assert time.monotonic() - started < 1.0
    finally:
        held.release.set()
    # Its socket is closed by the thread that reads it, and by no other.
    assert held.closed_by == ["terminal-link"] and held.shut_by == []


def _pair(link: Link):
    """A connection as ``_serve`` holds one, without a window: the link's end, the other
    end, and what puts it away."""
    ours, theirs = socket.socketpair()
    ended, end = socket.socketpair()
    for each in (ours, ended, end):
        each.setblocking(False)
    link._conn = (ours, ended, end)

    def away() -> None:
        link._conn = None
        for each in (ours, theirs, ended, end):
            each.close()

    return ours, theirs, away


# More than any system's socket buffers hold between them, so a send has to wait.
LONG = [{"t": "reply", "id": number, "data": "x" * 900_000} for number in range(40)]


def _send_long(link: Link, sock: socket.socket, sent: list[bool]) -> threading.Thread:
    def send() -> None:
        for message in LONG:
            sent.append(link._send(sock, dict(message)))
            if not sent[-1]:
                return

    sender = threading.Thread(target=send, daemon=True)
    sender.start()
    return sender


def test_long_lines_go_out_whole_to_a_window_that_reads_late(tmp_path):
    link = Link(tmp_path, run_dir=tmp_path)
    ours, theirs, away = _pair(link)
    sent: list[bool] = []
    try:
        sender = _send_long(link, ours, sent)
        time.sleep(0.5)  # nothing is read yet
        assert sender.is_alive() and len(sent) < len(LONG)
        theirs.settimeout(10)
        got = b""
        while got.count(b"\n") < len(LONG):
            got += theirs.recv(1 << 20)
        sender.join(5)
        assert sent == [True] * len(LONG)
        assert [json.loads(line) for line in got.splitlines()] == LONG
    finally:
        away()


def test_stop_ends_a_send_the_window_is_not_reading(tmp_path):
    link = Link(tmp_path, run_dir=tmp_path)
    ours, _, away = _pair(link)
    sent: list[bool] = []
    try:
        sender = _send_long(link, ours, sent)
        time.sleep(0.5)
        assert sender.is_alive()
        link.stop()
        sender.join(1)
        assert not sender.is_alive() and sent[-1] is False
        assert ours.fileno() != -1  # ended, and left for the serving thread to close
    finally:
        away()


def test_another_link_taking_its_window_does_not_end_the_dashboards_link(owned):
    taken = owned.window("s_taken")
    owned.link.start()
    taken.joined()
    _until(lambda: owned.link.status()["attached"])
    taken.say({"t": "bye", "reason": "replaced"})
    _until(lambda: _waits(owned) == 1)
    time.sleep(0.3)
    assert taken.hellos == 1  # the two do not take the window from each other in turn
    assert owned.link.alive()
    free = owned.window("s_free")
    assert free.joined()["app"] == "alhazen"


def test_closing_ends_the_thread_and_the_connection_at_once(owned):
    window = owned.window("s_window")
    owned.link.start()
    window.joined()
    window.say({"t": "sub", "topic": "gaze"})
    before = {thread.name for thread in threading.enumerate()}
    assert "terminal-link" in before
    started = time.monotonic()
    owned.link.close(5)
    assert time.monotonic() - started < 2
    assert not owned.link.alive()
    window.wait(lambda: window.conn is None)
    owned.link.close()  # twice is fine


def test_closing_while_it_waits_for_a_window_does_not_wait_out_the_poll(tmp_path):
    link = OwnedLink(tmp_path, run_dir=tmp_path / "run", log=lambda text: None, retry_s=60)
    link.start()
    time.sleep(0.1)
    started = time.monotonic()
    link.close(5)
    assert time.monotonic() - started < 1 and not link.alive()


def test_a_fault_in_the_link_is_one_line_and_the_dashboard_serves_on(owned, monkeypatch):
    faults = []

    def broken(*args, **kwargs):
        faults.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(terminal_link, "find_window", broken)
    owned.link.start()
    _until(lambda: len(faults) >= 3)
    assert owned.logged == ["stopped for a moment (RuntimeError: boom)"]
    assert owned.link.alive()
    monkeypatch.undo()
    assert owned.window("s_after").joined()["app"] == "alhazen"


# ---------------------------------------------------------------- opting out
@pytest.mark.parametrize("value", ["0", "off", "OFF", "no", "false", " False "])
def test_the_environment_switch_turns_the_dashboards_link_off(value):
    assert link_enabled(environ={"ALHAZEN_DASHBOARD_LINK": value}) is False


@pytest.mark.parametrize("value", [None, "1", "", "on"])
def test_the_dashboards_link_is_on_unless_switched_off(value):
    environ = {} if value is None else {"ALHAZEN_DASHBOARD_LINK": value}
    assert link_enabled(environ=environ) is True
    assert link_enabled(no_link=True, environ=environ) is False


def test_a_link_that_is_off_starts_no_thread_and_asks_no_window(owned):
    window = owned.window("s_window")
    off = OwnedLink(owned.state, enabled=False, run_dir=owned.run_dir, log=owned.logged.append)
    off.start()
    time.sleep(0.3)
    assert off.status() == {"enabled": False, "attached": False, "window": None}
    assert not off.alive() and window.hello is None and owned.logged == []
    off.close()


# ---------------------------------------------------------------- one link for a state folder
def test_the_command_does_not_start_when_the_dashboard_runs_the_link(world, capsys):
    world.rig.terminal_link = {"enabled": True, "attached": True, "window": "s_window1"}
    world.link.stop()
    world.thread.join(5)
    world.window.wait(lambda: world.window.conn is None)
    hellos = world.window.hellos
    code = main(["machine", "link", "--state-dir", str(world.state),
                 "--run-dir", str(world.run_dir)])  # fmt: skip
    assert code == 0
    said = capsys.readouterr()
    assert "runs the link itself (joined to terminal window s_window1)" in said.out
    assert said.err == ""
    time.sleep(0.2)
    assert world.window.hellos == hellos  # it never said hello to the window


def test_the_command_runs_beside_a_dashboard_started_with_no_link(world):
    world.rig.terminal_link = {"enabled": False, "attached": False, "window": None}
    assert world.link.rig.owned_link() is None
    assert world.window.joined()["app"] == "alhazen"


def test_the_command_runs_beside_a_dashboard_that_says_nothing_of_a_link(world):
    assert world.link.rig.owned_link() is None  # an older dashboard


def test_the_commands_link_stops_when_a_dashboard_takes_the_link_over(world):
    world.window.joined()
    watcher = threading.Thread(
        target=terminal_link._yield_to_the_dashboard,
        args=(world.link, world.state, world.logged.append, 0.05),
        daemon=True,
    )
    watcher.start()
    time.sleep(0.3)
    assert world.thread.is_alive()
    world.rig.terminal_link = {"enabled": True, "attached": False, "window": None}
    world.thread.join(5)
    watcher.join(5)
    assert not world.thread.is_alive() and not watcher.is_alive()
    assert any("runs the link itself (waiting for a terminal window)" in x for x in world.logged)
    world.window.wait(lambda: world.window.conn is None)


# ---------------------------------------------------------------- Windows
def test_the_link_starts_no_process_so_no_console_window_can_open():
    """Every way to start a process from Python; the link uses none of them, on the
    dashboard's thread or as a command, so there is nothing to flash a console."""
    source = Path(terminal_link.__file__).read_text(encoding="utf-8")
    for name in ("subprocess", "multiprocessing", "os.system", "os.popen", "os.spawn",
                 "os.startfile", "CreateProcess", "ShellExecute"):  # fmt: skip
        assert name not in source, name


def test_the_run_file_is_never_held_open(owned):
    """The window owns its run file: it must be able to replace and delete it while the
    link is joined. On Windows an open handle would refuse both."""
    window = owned.window("s_window")
    owned.link.start()
    window.joined()
    _until(lambda: owned.link.status()["attached"])
    for _ in range(20):  # while the link looks again and again
        fresh = window.path.with_suffix(".tmp")
        fresh.write_text(window.path.read_text())
        os.replace(fresh, window.path)
        time.sleep(0.01)
    renamed = window.path.with_name("moved.json")
    os.rename(window.path, renamed)
    os.rename(renamed, window.path)
    window.path.unlink()
    assert not window.path.exists()
    assert owned.link.status()["attached"] is True  # the connection is what joins them


@pytest.mark.skipif(os.name != "nt", reason="Windows file locking")
def test_a_run_file_its_window_has_locked_is_passed_over_and_read_later(owned):
    import msvcrt

    window = owned.window("s_locked")
    size = window.path.stat().st_size
    with open(window.path, "r+b") as held:
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, size)
        with pytest.raises(OSError):
            window.path.read_bytes()
        assert find_window(owned.run_dir) is None
        owned.link.start()
        _until(lambda: _waits(owned) == 1)
        time.sleep(0.3)
        assert owned.logged == ["no terminal window to join; waiting for one"]
        assert window.hello is None and owned.link.alive()
        held.seek(0)
        msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, size)
    assert window.joined()["app"] == "alhazen"


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_a_run_file_opened_without_sharing_is_passed_over(tmp_path):
    import ctypes
    from ctypes import wintypes

    path = tmp_path / "s_exclusive.json"
    path.write_text(json.dumps({"port": 5000, "token": "x", "pid": os.getpid()}))
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.HANDLE]  # fmt: skip
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0xC0000000, 0, None, 3, 0x80, None)  # share: none
    assert handle not in (None, wintypes.HANDLE(-1).value)
    try:
        assert find_window(tmp_path) is None
    finally:
        kernel.CloseHandle(handle)
    found = find_window(tmp_path)
    assert found is not None and found[0] == "s_exclusive"


# ---------------------------------------------------------------- the real dashboard
def _start_dashboard(tmp_path, *more: str, **environ: str):
    """`alhazen dashboard` as its own process, with a home folder of its own."""
    import subprocess

    home = tmp_path / "home"
    (home / ".mana-terminal" / "run").mkdir(parents=True, exist_ok=True)
    state = tmp_path / "state"
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), **environ}
    if "ALHAZEN_DASHBOARD_LINK" not in environ:
        env.pop("ALHAZEN_DASHBOARD_LINK", None)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "alhazen",
            "dashboard",
            "--no-browser",
            "--port",
            "0",
            "--state-dir",
            str(state),
            *more,
        ],  # fmt: skip
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        cwd=str(tmp_path),
        creationflags=flags,
    )
    return process, state, home / ".mana-terminal" / "run"


def _dashboard_state(state: Path) -> dict:
    import urllib.request

    url = json.loads((state / "server.json").read_text())["url"]
    origin, token = url.split("/#token=")
    request = urllib.request.Request(origin + "/api/state", headers={"X-Alhazen-Token": token})
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - loopback
        return json.loads(response.read())


def _has_url(state: Path) -> bool:
    try:
        return "url" in json.loads((state / "server.json").read_text())
    except (OSError, ValueError):
        return False


def _stop(process) -> str:
    import signal

    if process.poll() is None:
        process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
    try:
        output, _ = process.communicate(timeout=60)
    finally:
        process.kill()
    return output


def test_the_dashboard_runs_the_link_says_so_and_ends_it_when_it_stops(tmp_path):
    process, state, run_dir = _start_dashboard(tmp_path)
    window = _Window(run_dir, "s_real")
    try:
        assert window.joined()["app"] == "alhazen"
        _until(lambda: _dashboard_state(state)["terminal_link"]["attached"], timeout=30)
        assert _dashboard_state(state)["terminal_link"] == {
            "enabled": True, "attached": True, "window": "s_real", "view_only": False}  # fmt: skip
        assert window.call("runs")["ok"] is True
        # The command finds the dashboard's link and starts none of its own.
        assert main(["machine", "link", "--state-dir", str(state), "--run-dir", str(run_dir)]) == 0
        assert window.hellos == 1
        # The window closes: the dashboard serves on and joins the next one.
        window.drop()
        _until(lambda: not _dashboard_state(state)["terminal_link"]["attached"], timeout=30)
        window = _Window(run_dir, "s_next")
        window.joined()
        _until(lambda: _dashboard_state(state)["terminal_link"]["window"] == "s_next", timeout=30)
        output = _stop(process)
    finally:
        process.kill()
        process.wait(30)
    # The link was a thread of the dashboard's process: it ended with it, the window's
    # connection closed, and the state folder is free again.
    assert process.returncode == 0, output
    window.wait(lambda: window.conn is None)
    assert "Terminal link: joined terminal window s_real as app alhazen" in output
    assert "Traceback" not in output
    window.drop()
    lock = state / "server.lock"
    if lock.exists():
        lock.unlink()  # Windows refuses this while any process holds it


def test_the_dashboards_link_dies_with_a_dashboard_that_is_killed(tmp_path):
    process, state, run_dir = _start_dashboard(tmp_path)
    window = _Window(run_dir, "s_real")
    try:
        window.joined()
        process.kill()
        process.wait(30)
        window.wait(lambda: window.conn is None)
        time.sleep(1.0)
        assert window.hellos == 1  # nothing was left behind to join again
    finally:
        process.kill()
        window.drop()


@pytest.mark.parametrize("how", ["flag", "environment"])
def test_a_dashboard_told_not_to_link_asks_no_window(tmp_path, how):
    more = ("--no-link",) if how == "flag" else ()
    environ = {"ALHAZEN_DASHBOARD_LINK": "0"} if how == "environment" else {}
    process, state, run_dir = _start_dashboard(tmp_path, *more, **environ)
    window = _Window(run_dir, "s_real")
    try:
        _until(lambda: _has_url(state), timeout=60)
        assert _dashboard_state(state)["terminal_link"] == {
            "enabled": False, "attached": False, "window": None, "view_only": False}  # fmt: skip
        time.sleep(1.0)
        assert window.hello is None
        output = _stop(process)
    finally:
        process.kill()
        window.drop()
    assert "Terminal link" not in output
