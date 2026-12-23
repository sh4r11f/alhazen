"""``alhazen machine link``: this computer's dashboard and a running session's Live Monitor,
offered to a terminal window on this computer.

A terminal program that pairs this computer with a remote page (Mana Terminal 2.5 and
later) lets a local program join its window over the loopback: the window writes a run
file ``~/.mana-terminal/run/<session id>.json`` (``port``, ``token``, ``pid``), and the
program connects to ``127.0.0.1:<port>`` and speaks lines of JSON. This module is that
program for alhazen. It imports nothing of the terminal's: only the wire protocol below
is shared, and only the standard library is used.

    hello  ->  {"t": "hello", "token", "app": "alhazen", "calls": [...], "topics": [...]}
    <- ready, <- call {id, name, args}  -> reply {id, ok, result | error}
    <- clock {id}  -> clock {id, ts}      <- sub / unsub {topic}
    -> pub {topic, seq, ts, data}         <- bye {reason}

Like the machine agent (machine_agent.py) it works only through the dashboard of one state
folder: it finds the dashboard by its holder record and asks its loopback API what the
dashboard's own page asks. The dashboard on this computer starts, pauses and stops the
session; the link only carries requests to it, so no frame ever waits for the network.
Nothing in a session knows this program exists.

It runs in one of two places, never in a session's process. ``alhazen dashboard`` starts
it for its own state folder on a background thread (``OwnedLink``): it joins the newest
window that offers the app channel, waits quietly while there is none, joins another when
its window closes, and says in ``GET /api/state`` (``terminal_link``) whether it is joined
and to which window. ``alhazen machine link`` is the same link as a command of its own,
for a dashboard started with ``--no-link``; it does not start when the dashboard already
runs the link, and stops when a dashboard that does takes the state folder.

Calls:

    runs()                  the active run and the recent runs of the library's experiments:
                            run_id, experiment, task, mode, started, finished, state,
                            active, monitor (available or not), watch_only (why a paired
                            page cannot control it, or None)
    snapshot(run_id)        the monitor's current /api/state and /api/streams
    assets(run_id)          the names, sizes and sha256 of the page's parts
    asset(run_id, name)     one part of the Live Monitor page this dashboard shows for the
                            run, as text (or base64 with ``encoding: "base64"``), with
                            its content type and sha256
    dashboard_assets()      the same list for the dashboard's own page, and ``view_only``:
                            whether this machine refuses changes from a paired page
    dashboard_asset(name)   one of its parts (a font is base64)
    dashboard(...)          one request to the dashboard, and its answer: the only call that
                            can change something (link_forward.py)

Topics, one per feed of the monitor, published only while the window says someone is
subscribed: ``gaze``, ``trial``, ``trial_state``, ``commands``, ``state``, ``streams``,
``camera``.
Each publication's data is ``{"run_id", "seq", "body"}``: ``body`` is the JSON the
endpoint answered and ``seq`` the number the page would send back as ``after`` (for
``state``, as ``revision``). ``{"run_id", "ended": true}`` is published once when the run
ends. ``ts`` is ``time.monotonic()`` when the line is sent. ``camera``'s body is one picture
(link_camera.py), at most ``CAMERA_FPS`` a second: the monitor keeps only the newest frame,
so those that arrive while one is being sent are dropped and the session never waits.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import re
import select
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from alhazen import __version__
from alhazen.cli.link_camera import CAMERA_FPS, camera_picture
from alhazen.cli.link_forward import Forwarder, LinkError, is_text
from alhazen.cli.machine_agent import EXIT_NO_CONNECTION, Dashboard
from alhazen.cli.remote_access import LINK_ENV, REMOTE_HEADER, RemoteAccess, view_only_env

APP = "alhazen"
CALLS = (
    "runs",
    "snapshot",
    "assets",
    "asset",
    "dashboard",
    "dashboard_assets",
    "dashboard_asset",
)
# topic -> (the monitor's channel, the query parameter that carries the last number seen,
# wait_ms as the page asks it; None where the page sends none).
FEEDS: dict[str, tuple[str, str, int | None]] = {
    "gaze": ("gaze", "after", 2000),
    "trial": ("trial", "after", 2000),
    "trial_state": ("trial_state", "after", 2000),
    "commands": ("commands", "after", 2000),
    "state": ("state", "revision", None),
    "streams": ("streams", "", None),
    "camera": ("camera", "after", 2000),
}
TOPICS = tuple(FEEDS)
# The page reads the stream switches after each new state; with no state to follow, the
# link asks this often and publishes a change.
STREAMS_EVERY_S = 1.0
# The window refuses a line longer than 1 MiB; a reply or publication that would not fit
# is not sent (the call is answered with an error instead).
LINE_MAX = 1_000_000
# The most of one page asset `asset` hands over (the terminal's line limit, less room for the
# JSON around it). A larger one is listed with ``too_large`` and refused by name.
ASSET_MAX = 700_000
RUNS_LISTED = 20
# How long the dashboard page's parts are kept between asks (they change with its version).
PAGE_KEPT_S = 60.0
RETRY_S = 1.0
# How often the dashboard's own link looks for a window while it has none.
POLL_S = 3.0
# How long the wait for a window to say something lasts before it looks at ``stopped`` again.
IDLE_S = 1.0
# How long a window has to answer the hello; one that says nothing is an older terminal.
JOIN_S = 10.0
# The first terminal version whose window offers the app channel.
MIN_WINDOW = (2, 5, 0)
# The dashboard's switch (LINK_ENV), beside `alhazen dashboard --no-link`: any of these values turns
# its link off.
_OFF = {"0", "off", "no", "false"}
_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")
# Longer than the monitor holds a quiet state request (15 s) and the proxy's own limit.
GET_TIMEOUT_S = 35.0
GONE = "X-Alhazen-Monitor"
ASSET_TYPES = {
    "index.html": "text/html; charset=utf-8",
    "live_monitor.css": "text/css; charset=utf-8",
    "live_monitor.js": "text/javascript; charset=utf-8",
    "fonts.css": "text/css; charset=utf-8",
}
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_STYLE = re.compile(r"<style>(.*?)</style>", re.DOTALL)
_SCRIPT = re.compile(r"<script>(.*?)</script>", re.DOTALL)
_FONT_FACE = re.compile(r"@font-face\s*\{[^{}]*\}\s*")
_API_BASE = re.compile(r"<script>const API_BASE = [^<]*</script>\n?")

Log = Callable[[str], None]


def default_run_dir() -> Path:
    return Path.home() / ".mana-terminal" / "run"


def pid_alive(pid: Any) -> bool:
    """Whether a process with this id exists (a run file outlives a window that crashed)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return bool(ctypes.get_last_error() == 5)  # access denied: it exists
        try:
            code = wintypes.DWORD()
            still_active = 259
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and (
                code.value == still_active
            )
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def offers_channel(record: dict[str, Any]) -> bool:
    """Whether a window's run file is one of a terminal that offers the app channel: a
    port, a token and, when it states its version, 2.5.0 or newer."""
    try:
        int(record["port"])
    except (KeyError, TypeError, ValueError):
        return False
    if not isinstance(record.get("token"), str):
        return False
    stated = record.get("version")
    if stated is None:
        return True
    numbers = _VERSION.match(str(stated))
    if numbers is None:
        return True
    return tuple(int(part or 0) for part in numbers.groups()) >= MIN_WINDOW


def find_window(
    run_dir: Path,
    sid: str | None = None,
    alive: Callable[[Any], bool] = pid_alive,
    skip: Collection[str] = (),
) -> tuple[str, dict[str, Any]] | None:
    """(session id, run file) of the window to join: the one named by ``sid`` (its id or
    the start of it), else the newest whose process is alive and whose terminal offers the
    app channel, leaving out those in ``skip``. None when there is none.

    A run file is read and closed at once, never held: its window may replace or delete
    it at any time. One that cannot be read now (Windows refuses a file its writer has
    locked; a half-written one is not JSON) is passed over and read again next time."""
    best: tuple[float, str, dict[str, Any]] | None = None
    try:
        names = os.listdir(run_dir)
    except OSError:
        return None
    for name in names:
        if not name.endswith(".json"):
            continue
        key = name[: -len(".json")]
        if key in skip:
            continue
        if sid and not (key.startswith(sid) or key.startswith("s_" + sid)):
            continue
        path = Path(run_dir) / name
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            modified = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or not alive(record.get("pid")):
            continue
        if not offers_channel(record):
            continue
        if best is None or modified > best[0]:
            best = (modified, key, record)
    return (best[1], best[2]) if best else None


def page_parts(page: str) -> dict[str, str]:
    """The dashboard's Live Monitor page for a run, taken apart: the page is one document
    with its stylesheet, fonts and scripts inside it, and one line to the window holds at
    most 1 MiB, so it travels as its parts. ``index.html`` is the document with
    ``__STYLE__`` and ``__SCRIPT__`` where ``live_monitor.css`` (with ``fonts.css`` before
    it) and ``live_monitor.js`` go, and without the line that points the page at this
    dashboard: the viewer points it at its own answers."""
    style = _STYLE.search(page)
    scripts = list(_SCRIPT.finditer(page))
    if style is None or not scripts:
        raise LinkError("The dashboard's live monitor page is not in a form this link reads")
    script = max(scripts, key=lambda found: len(found.group(1)))
    css = style.group(1)
    fonts = "".join(found.group(0) for found in _FONT_FACE.finditer(css))
    document = (
        page[: script.start(1)].replace(css, "__STYLE__", 1) + "__SCRIPT__" + page[script.end(1) :]
    )
    return {
        "index.html": _API_BASE.sub("", document, count=1),
        "live_monitor.css": _FONT_FACE.sub("", css),
        "live_monitor.js": script.group(1),
        "fonts.css": fonts,
    }


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Rig:
    """The dashboard of one state folder, asked the way its own page asks it."""

    def __init__(
        self,
        state_dir: Path,
        opener: Callable[..., Any] | None = None,
        *,
        view_only: bool = False,
    ) -> None:
        self.dashboard = Dashboard(state_dir)
        # The loopback is never reached through a proxy, whatever the environment names.
        self._open = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        self._lock = threading.Lock()
        self._active: tuple[float, str | None] = (0.0, None)
        self._parts: tuple[float, str, dict[str, str]] | None = None
        self._page: tuple[float, dict[str, tuple[str, bytes]]] | None = None
        self.forward = Forwarder(
            self.dashboard.address, self._open, RemoteAccess(state_dir), view_only=view_only
        )

    def running(self) -> bool:
        return self.dashboard.address() is not None

    def get(
        self, path: str, timeout: float = GET_TIMEOUT_S, *, remote: bool = False
    ) -> tuple[int, bytes, Any]:
        """(status, body, headers) of one GET, with ``remote`` as the paired page is answered
        (remote_access.py). LinkError when the dashboard is not there."""
        found = self.dashboard.address()
        if found is None:
            raise LinkError("The dashboard is not running")
        origin, token = found
        request = urllib.request.Request(  # noqa: S310 - loopback http only (Dashboard.address)
            origin + path,
            headers={"X-Alhazen-Token": token, **({REMOTE_HEADER: "mana"} if remote else {})},
            method="GET",
        )
        try:
            with self._open(request, timeout=timeout) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read(64 * 1024), error.headers
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            why = getattr(error, "reason", None) or error
            raise LinkError(f"The dashboard cannot be reached: {why}") from None

    def json(self, path: str, timeout: float = GET_TIMEOUT_S, *, remote: bool = False) -> Any:
        status, body, _headers = self.get(path, timeout, remote=remote)
        if status != 200:
            reason = ""
            with contextlib.suppress(ValueError, AttributeError):
                reason = str(json.loads(body).get("error") or "")
            raise LinkError(reason or f"The dashboard answered {status}")
        try:
            return json.loads(body)
        except ValueError:
            raise LinkError("The dashboard did not answer with JSON") from None

    # ------------------------------------------------------------------ runs
    def active(self) -> str | None:
        """The run in progress, asked at most once a second."""
        now = time.monotonic()
        with self._lock:
            at, run_id = self._active
            if at and now - at < 1.0:
                return run_id
        try:
            state = self.json("/api/state", timeout=10)
            run_id = state.get("active") if isinstance(state, dict) else None
        except LinkError:
            run_id = None
        run_id = run_id if isinstance(run_id, str) and _RUN_ID.match(run_id) else None
        with self._lock:
            self._active = (now, run_id)
        return run_id

    def forget_active(self) -> None:
        with self._lock:
            self._active = (0.0, None)

    def in_progress(self, run_id: str) -> bool:
        """Whether the dashboard still has this run going (its monitor may not be up yet)."""
        try:
            detail = self.json(f"/api/runs/{run_id}", timeout=10)
        except LinkError:
            return False
        return isinstance(detail, dict) and detail.get("status") in ("running", "stopping")

    def answers(self) -> bool:
        try:
            self.json("/api/state", timeout=10)
        except LinkError:
            return False
        return True

    def owned_link(self) -> dict[str, Any] | None:
        """What the dashboard says of the link it runs itself (``terminal_link`` in its
        state), or None when it runs none or does not answer."""
        try:
            state = self.json("/api/state", timeout=10)
        except LinkError:
            return None
        said = state.get("terminal_link") if isinstance(state, dict) else None
        return said if isinstance(said, dict) and said.get("enabled") is True else None

    def runs(self) -> dict[str, Any]:
        """The runs the paired page may know of: the library's, and the active one whatever its
        experiment. The dashboard leaves out the others, and says when a page can only watch."""
        # No short timeout: it waits for the library's first read (Library.remote_view).
        state = self.json("/api/state", remote=True)
        active = state.get("active")
        listed = []
        for run in (state.get("runs") or [])[:RUNS_LISTED]:
            if not isinstance(run, dict) or not isinstance(run.get("id"), str):
                continue
            monitor = False
            if run["id"] == active:
                with contextlib.suppress(LinkError, AttributeError):
                    monitor = bool(self.json("/api/runs/" + run["id"], timeout=10).get("monitor"))
            listed.append(
                {
                    "run_id": run["id"],
                    "experiment": run.get("name"),
                    "task": run.get("task"),
                    "mode": run.get("mode"),
                    "started": run.get("started"),
                    "finished": run.get("finished"),
                    "state": run.get("status"),
                    "active": run["id"] == active,
                    "monitor": monitor,
                    "watch_only": run.get("watch_only"),
                }
            )
        return {
            "runs": listed,
            "active": active,
            "alhazen": __version__,
            "view_only": self._view_only(state),
        }

    def _view_only(self, state: Any) -> bool:
        """Whether changes from a paired page are refused, by this link or its dashboard."""
        said = state.get("terminal_link") if isinstance(state, dict) else None
        return self.forward.view_only or (isinstance(said, dict) and said.get("view_only") is True)

    def snapshot(self, run_id: str) -> dict[str, Any]:
        base = f"/api/runs/{run_id}/monitor/api/"
        answer: dict[str, Any] = {"run_id": run_id}
        for name in ("state", "streams"):
            # revision=-1: the monitor answers at once with the state it has.
            query = "?revision=-1" if name == "state" else ""
            status, body, headers = self.get(base + name + query)
            if headers.get(GONE) == "gone":
                raise LinkError("The run has ended")
            if status != 200:
                raise LinkError(f"The live monitor answered {status}")
            answer[name] = json.loads(body)
        return answer

    def parts(self, run_id: str) -> dict[str, str]:
        now = time.monotonic()
        with self._lock:
            kept = self._parts
        if kept is not None and kept[1] == run_id and now - kept[0] < 5.0:
            return kept[2]
        status, body, _headers = self.get(f"/api/runs/{run_id}/monitor-page")
        if status != 200:
            raise LinkError("The dashboard has no live monitor page for that run")
        parts = page_parts(body.decode("utf-8"))
        with self._lock:
            self._parts = (now, run_id, parts)
        return parts

    def assets(self, run_id: str) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "alhazen": __version__,
            "assets": [
                {
                    "name": name,
                    "content_type": ASSET_TYPES[name],
                    "size": len(text.encode("utf-8")),
                    "sha256": _sha256(text),
                    "too_large": len(text.encode("utf-8")) > ASSET_MAX,
                }
                for name, text in self.parts(run_id).items()
            ],
        }

    def asset(self, run_id: str, name: str, encoding: str = "text") -> dict[str, Any]:
        parts = self.parts(run_id)
        if name not in parts:
            raise LinkError("No asset of that name; there are " + ", ".join(parts))
        text = parts[name]
        if len(text.encode("utf-8")) > ASSET_MAX:
            raise LinkError(f"{name} is larger than {ASSET_MAX} bytes, the most this sends")
        answer: dict[str, Any] = {
            "run_id": run_id,
            "name": name,
            "content_type": ASSET_TYPES[name],
            "size": len(text.encode("utf-8")),
            "sha256": _sha256(text),
            "encoding": "base64" if encoding == "base64" else "text",
        }
        if encoding == "base64":
            answer["data"] = base64.b64encode(text.encode("utf-8")).decode("ascii")
        else:
            answer["text"] = text
        return answer

    # ------------------------------------------------------------------ the dashboard's page
    def page(self) -> dict[str, tuple[str, bytes]]:
        """The dashboard page's parts as the running dashboard serves them, name -> (content
        type, bytes): the document is ``index.html``, the others have the names it asks for
        them by."""
        # Not at the top: the dashboard imports this module.
        from alhazen.cli.dashboard import PAGE_ASSETS

        now = time.monotonic()
        with self._lock:
            kept = self._page
        if kept is not None and now - kept[0] < PAGE_KEPT_S:
            return kept[1]
        parts = {}
        for path, (_file, kind) in PAGE_ASSETS.items():
            status, body, _headers = self.get(path)
            if status == 200:
                parts["index.html" if path == "/" else path.lstrip("/")] = (kind, body)
        if "index.html" not in parts:
            raise LinkError("The dashboard did not serve its page")
        with self._lock:
            self._page = (now, parts)
        return parts

    def dashboard_assets(self) -> dict[str, Any]:
        return {
            "alhazen": __version__,
            "view_only": self._view_only(self.json("/api/state", timeout=10)),
            "assets": [
                {
                    "name": name,
                    "content_type": kind,
                    "size": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "too_large": len(body) > ASSET_MAX,
                }
                for name, (kind, body) in self.page().items()
            ],
        }

    def dashboard_asset(self, name: str, encoding: str = "") -> dict[str, Any]:
        parts = self.page()
        if name not in parts:
            raise LinkError("No dashboard asset of that name")
        kind, body = parts[name]
        if len(body) > ASSET_MAX:
            raise LinkError(f"{name} is larger than {ASSET_MAX} bytes, the most this sends")
        answer: dict[str, Any] = {
            "name": name,
            "content_type": kind,
            "size": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        if encoding == "base64" or not is_text(kind):
            answer.update(encoding="base64", data=base64.b64encode(body).decode("ascii"))
        else:
            answer.update(encoding="text", text=body.decode("utf-8"))
        return answer


def _run_id(args: Any) -> str:
    run_id = args.get("run_id") if isinstance(args, dict) else None
    if not isinstance(run_id, str) or not _RUN_ID.match(run_id):
        raise LinkError("Say which run (run_id)")
    return run_id


class Link:
    """One connection after another to one terminal window, and the feeds it asked for."""

    def __init__(
        self,
        state_dir: Path,
        *,
        run_dir: Path | None = None,
        sid: str | None = None,
        log: Log = lambda text: None,
        rig: Rig | None = None,
        alive: Callable[[Any], bool] = pid_alive,
        retry_s: float = RETRY_S,
        stay: bool = False,
    ) -> None:
        self.rig = rig or Rig(state_dir)
        # The dashboard's own link stays when another alhazen link takes its window: it
        # leaves that window to the other and joins the next one. The command's ends.
        self.stay = stay
        # Windows left alone: taken by another link, or one that refused this one.
        # Each with the port and token it had then: a window started again under the same
        # id is a new one.
        self._away: dict[str, tuple[Any, Any]] = {}
        self._joined: str | None = None
        self._serving: tuple[str, dict[str, Any]] | None = None
        self.join_s = JOIN_S
        self._was_joined = False
        self.run_dir = Path(run_dir) if run_dir else default_run_dir()
        self.sid = sid
        self.log = log
        self.alive = alive
        self.retry_s = retry_s
        self.stopped = threading.Event()
        # The connection being served: its socket, and the pair that ends it. Only the
        # serving thread closes these; every other thread writes to the pair instead.
        self._conn: tuple[socket.socket, socket.socket, socket.socket] | None = None
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._feeds: dict[str, threading.Event] = {}
        self._replaced = False

    # ------------------------------------------------------------------ the socket
    def _send(self, sock: socket.socket, message: dict[str, Any]) -> bool:
        """Send one line. False when it did not go (too long, not JSON, the socket gone)."""
        try:
            with self._send_lock:
                if "ts" in message:
                    # Read as the line goes out, not while it waited its turn.
                    message["ts"] = time.monotonic()
                line = json.dumps(message, separators=(",", ":"), allow_nan=False).encode() + b"\n"
                if len(line) > LINE_MAX:
                    return False
                self._sendall(sock, line)
        except ValueError:  # not JSON, or the serving thread closed the socket meanwhile
            return False
        except OSError:
            self._end(sock)
            return False
        return True

    def _sendall(self, sock: socket.socket, line: bytes) -> None:
        """All of ``line``, however long the window takes to read it. The socket never
        blocks, so each wait is a ``select`` with a limit: an ``OSError`` when the
        connection is over or was told to end before the line was out."""
        left = memoryview(line)
        while left:
            with self._lock:
                conn = self._conn
            if conn is None or conn[0] is not sock:
                raise OSError("the connection is over")
            ended, writable, _ = select.select([conn[1]], [sock], [], IDLE_S)
            if ended:
                raise OSError("the connection was told to end")
            if not writable:
                continue
            try:
                left = left[sock.send(left) :]
            except (BlockingIOError, InterruptedError):
                continue

    def _end(self, sock: socket.socket | None = None) -> None:
        """Tell the serving thread to end its connection (only the one on ``sock``, when
        given) and close the socket itself. Safe from any thread, any number of times."""
        with self._lock:
            conn = self._conn
            if conn is None or (sock is not None and conn[0] is not sock):
                return
            with contextlib.suppress(OSError):  # full: it was told already
                conn[2].send(b"\0")

    def _stop_feeds(self) -> None:
        with self._lock:
            feeds, self._feeds = self._feeds, {}
        for stop in feeds.values():
            stop.set()

    def status(self) -> dict[str, Any]:
        """Whether a window is joined now, and which."""
        sid = self._joined
        return {"attached": sid is not None, "window": sid}

    def stop(self) -> None:
        self.stopped.set()
        self._stop_feeds()
        self._end()

    # ------------------------------------------------------------------ calls
    def _answer(self, name: Any, args: Any) -> Any:
        if name == "runs":
            return self.rig.runs()
        if name == "snapshot":
            return self.rig.snapshot(_run_id(args))
        if name == "assets":
            return self.rig.assets(_run_id(args))
        if name == "asset":
            return self.rig.asset(
                _run_id(args), str(args.get("name") or ""), str(args.get("encoding") or "text")
            )
        if name == "dashboard":
            return self.rig.forward.answer(args)
        if name == "dashboard_assets":
            return self.rig.dashboard_assets()
        if name == "dashboard_asset":
            args = args if isinstance(args, dict) else {}
            return self.rig.dashboard_asset(
                str(args.get("name") or ""), str(args.get("encoding") or "")
            )
        raise LinkError("No call of that name; there are " + ", ".join(CALLS))

    def _call(self, sock: socket.socket, message: dict[str, Any]) -> None:
        reply: dict[str, Any] = {"t": "reply", "id": message.get("id")}
        try:
            reply.update(ok=True, result=self._answer(message.get("name"), message.get("args")))
        except LinkError as error:
            reply.update(ok=False, error=str(error))
        except Exception as error:  # noqa: BLE001 - a call's failure is the caller's answer
            reply.update(ok=False, error=f"{type(error).__name__}: {error}")
        if not self._send(sock, reply) and reply["ok"]:
            self._send(
                sock,
                {
                    "t": "reply",
                    "id": message.get("id"),
                    "ok": False,
                    "error": "The answer is too large to send",
                },
            )

    def _publish(self, sock: socket.socket, topic: str, number: int, data: dict[str, Any]) -> bool:
        return self._send(
            sock, {"t": "pub", "topic": topic, "seq": number, "ts": 0.0, "data": data}
        )

    # ------------------------------------------------------------------ feeds
    def _feed(self, sock: socket.socket, topic: str, stop: threading.Event) -> None:
        """Ask one channel of the active run's monitor as its page does, and publish each
        answer, until the window says nobody listens any more."""
        channel, marker, wait_ms = FEEDS[topic]
        number = 0  # the publication's own count, as the window's protocol wants it
        run_id: str | None = None
        last = 0
        shown: Any = None
        due = 0.0  # when the camera's next frame may be asked for
        while not stop.is_set() and not self.stopped.is_set():
            active = self.rig.active()
            if active != run_id:
                if run_id is not None:
                    # The run finished between two asks: say so, unless it is only the
                    # dashboard that did not answer.
                    if active is None and not self.rig.answers():
                        stop.wait(self.retry_s)
                        continue
                    number += 1
                    self._publish(sock, topic, number, {"run_id": run_id, "ended": True})
                run_id, last, shown = active, 0, None
            if run_id is None:
                stop.wait(self.retry_s)
                continue
            query = ""
            if marker:
                query = f"?{marker}={last}" + (f"&wait_ms={wait_ms}" if wait_ms is not None else "")
            if topic == "camera":
                query += "&format=rgb"  # colour where the tracker has it, as the page asks
                if stop.wait(max(0.0, due - time.monotonic())):
                    return
                due = time.monotonic() + 1.0 / CAMERA_FPS
            try:
                status, body, headers = self.rig.get(
                    f"/api/runs/{run_id}/monitor/api/{channel}{query}"
                )
            except LinkError:
                stop.wait(self.retry_s)
                continue
            if stop.is_set():
                return
            if headers.get(GONE) == "gone":
                if self.rig.in_progress(run_id):
                    # Started, its monitor not up yet: the same answer as a finished run.
                    stop.wait(self.retry_s)
                    continue
                number += 1
                self._publish(sock, topic, number, {"run_id": run_id, "ended": True})
                # The same run is not asked again; another one starts the feed anew.
                ended = run_id
                while not stop.is_set() and not self.stopped.is_set():
                    self.rig.forget_active()
                    if self.rig.active() != ended:
                        break
                    stop.wait(self.retry_s)
                run_id = None
                continue
            answer: Any = None
            if status == 200 and topic == "camera":
                answer = camera_picture(body, headers)
            elif status == 200:
                with contextlib.suppress(ValueError):
                    answer = json.loads(body)
            if answer is None:
                # 204: nothing newer came in time. Anything else: ask again shortly.
                if status != 204:
                    stop.wait(self.retry_s)
                continue
            seq: Any
            if topic == "streams":
                if answer == shown:
                    stop.wait(STREAMS_EVERY_S)
                    continue
                shown, seq = answer, last + 1
            elif topic == "state":
                seq = answer.get("revision") if isinstance(answer, dict) else None
                if not isinstance(seq, int):
                    stop.wait(self.retry_s)
                    continue
                if seq == shown:  # a quiet wait is answered with the state it had
                    continue
                shown = seq
            elif topic in ("trial", "camera"):
                given = headers.get("X-Trial-Seq" if topic == "trial" else "X-Frame-Seq") or ""
                seq = int(given) if given.isdigit() else last + 1
            else:
                seq = answer.get("seq") if isinstance(answer, dict) else None
                if not isinstance(seq, int):
                    seq = last + 1
            last = seq
            number += 1
            sent = self._publish(
                sock, topic, number, {"run_id": run_id, "seq": seq, "body": answer}
            )
            if not sent and sock.fileno() == -1:
                return
            if topic == "streams":
                stop.wait(STREAMS_EVERY_S)

    def _subscribe(self, sock: socket.socket, topic: Any) -> None:
        if topic not in FEEDS:
            return
        with self._lock:
            if topic in self._feeds:
                return
            stop = self._feeds[topic] = threading.Event()
        threading.Thread(
            target=self._feed, args=(sock, topic, stop), name=f"link-{topic}", daemon=True
        ).start()

    def _unsubscribe(self, topic: Any) -> None:
        with self._lock:
            stop = self._feeds.pop(topic, None) if isinstance(topic, str) else None
        if stop is not None:
            stop.set()

    # ------------------------------------------------------------------ one connection
    def _serve(self, sid: str, record: dict[str, Any]) -> None:
        """Join one window and serve it until the connection ends."""
        sock = socket.create_connection(("127.0.0.1", int(record["port"])), timeout=5)
        ended, end = socket.socketpair()
        try:
            # Never blocking, in any thread: a wait on this socket is a ``select`` with a
            # limit, so no read or write can outlast ``stop``.
            sock.setblocking(False)
            ended.setblocking(False)
            end.setblocking(False)
            with self._lock:
                self._conn = (sock, ended, end)
            if self.stopped.is_set():  # stop() ran while this was connecting
                return
            ready_by = time.monotonic() + self.join_s
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            hello = {
                "t": "hello",
                "token": record["token"],
                "app": APP,
                "calls": list(CALLS),
                "topics": list(TOPICS),
            }
            if not self._send(sock, hello):
                return
            buffer = b""
            while not self.stopped.is_set():
                # Never a wait without an end: ``stop`` (or a send that failed in another
                # thread) writes to ``end``, which wakes this at once, and ``IDLE_S`` is
                # the limit if that byte could not be written.
                readable, _, _ = select.select([sock, ended], [], [], min(IDLE_S, self.join_s))
                if ended in readable:
                    return
                if not readable:
                    if self._joined is None and time.monotonic() >= ready_by:
                        return  # it never said ready
                    continue
                try:
                    data = sock.recv(65536)
                except (BlockingIOError, InterruptedError):
                    # Readable a moment ago and not now. Waiting here instead is how this
                    # thread once outlived ``close``.
                    continue
                if not data:
                    return
                buffer += data
                *lines, buffer = buffer.split(b"\n")
                for line in lines:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(message, dict) and not self._take(sock, sid, message):
                        return
        finally:
            self._stop_feeds()
            with self._lock:
                self._conn = None
            self._joined = None
            for each in (sock, ended, end):
                with contextlib.suppress(OSError):
                    each.close()

    def _take(self, sock: socket.socket, sid: str, message: dict[str, Any]) -> bool:
        """One line from the window. False when it ends the connection."""
        kind = message.get("t")
        if kind == "ready":
            self._joined = sid
            self._was_joined = True
            self.log(f"joined terminal window {sid} as app {APP}")
        elif kind == "call":
            threading.Thread(
                target=self._call, args=(sock, message), name="link-call", daemon=True
            ).start()
        elif kind == "clock":
            self._send(sock, {"t": "clock", "id": message.get("id"), "ts": 0.0})
        elif kind == "sub":
            self._subscribe(sock, message.get("topic"))
        elif kind == "unsub":
            self._unsubscribe(message.get("topic"))
        elif kind == "bye":
            self._replaced = message.get("reason") == "replaced"
            return False
        elif kind == "error":
            # Said once: the window is left alone for as long as its run file is there.
            self._leave(sid)
            self.log(f"terminal window {sid} refused: " + str(message.get("error"))[:200])
            return False
        return True

    def _leave(self, sid: str) -> None:
        record = self._serving[1] if self._serving and self._serving[0] == sid else {}
        self._away[sid] = (record.get("port"), record.get("token"))

    def _still_away(self) -> set[str]:
        """The windows still left alone: those whose run file is as it was."""
        for sid, was in list(self._away.items()):
            try:
                text = (Path(self.run_dir) / f"{sid}.json").read_text(encoding="utf-8")
                record = json.loads(text)
                same = isinstance(record, dict) and (record.get("port"), record.get("token")) == was
            except FileNotFoundError:
                same = False
            except (OSError, ValueError):
                same = True  # not readable right now: asked again next time
            if not same:
                del self._away[sid]
        return set(self._away)

    def run_forever(self) -> int:
        """Serve the window, joining it again (or the newest one) whenever it restarts.
        Returns on ``stop``, or (unless ``stay``) when another link took this one's place
        in the window. While there is no window to join it says so once and looks again
        every ``retry_s``."""
        waiting = False
        # Windows that could not be joined on this pass (a run file left by a window that
        # is gone): the next newest is tried before waiting.
        tried: set[str] = set()
        while not self.stopped.is_set():
            away = self._still_away()
            found = find_window(self.run_dir, self.sid, self.alive, skip=away | tried)
            if found is None:
                tried.clear()
                if not waiting:
                    self.log("no terminal window to join; waiting for one")
                    waiting = True
                self.stopped.wait(self.retry_s)
                continue
            self._replaced = self._was_joined = False
            self._serving = found
            with contextlib.suppress(OSError):
                self._serve(*found)
            if self._replaced:
                if not self.stay:
                    self.log("another alhazen link joined this terminal window; this one stops")
                    return 0
                self._leave(found[0])
                self.log(
                    f"another alhazen link joined terminal window {found[0]}; "
                    "it is left to that one"
                )
                continue
            if self.stopped.is_set():
                break
            if not self._was_joined:
                tried.add(found[0])
                continue
            tried.clear()
            waiting = False
            self.log("the connection to the terminal window ended; joining again")
            self.stopped.wait(self.retry_s)
        return 0


def link_enabled(no_link: bool = False, environ: Mapping[str, str] | None = None) -> bool:
    """Whether ``alhazen dashboard`` starts its own link: not with ``--no-link``, and not
    with ``ALHAZEN_DASHBOARD_LINK`` set to 0, off, no or false."""
    if no_link:
        return False
    value = (os.environ if environ is None else environ).get(LINK_ENV, "")
    return value.strip().lower() not in _OFF


class OwnedLink:
    """The link ``alhazen dashboard`` runs for its own state folder, on a daemon thread
    of the dashboard's process: started after the server is bound, stopped when it
    closes. It starts no process, opens no window and asks nobody anything; whatever
    happens to it is one line on the dashboard's console at most, and the dashboard
    serves on regardless."""

    def __init__(
        self,
        state_dir: Path,
        *,
        enabled: bool = True,
        run_dir: Path | None = None,
        log: Log | None = None,
        retry_s: float = POLL_S,
        rig: Rig | None = None,
        alive: Callable[[Any], bool] = pid_alive,
    ) -> None:
        self.enabled = enabled
        self._log = log or (lambda text: print("Terminal link: " + text, flush=True))
        self._retry_s = retry_s
        self._thread: threading.Thread | None = None
        self.link: Link | None = None
        if enabled:
            self.link = Link(
                state_dir,
                run_dir=run_dir,
                log=self._log,
                rig=rig,
                alive=alive,
                retry_s=retry_s,
                stay=True,
            )

    def start(self) -> None:
        if self.link is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="terminal-link", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        link = self.link
        assert link is not None
        failed = False
        while not link.stopped.is_set():
            try:
                link.run_forever()
            except Exception as error:  # noqa: BLE001 - the dashboard serves on without it
                if not failed:
                    self._log(f"stopped for a moment ({type(error).__name__}: {error})")
                    failed = True
                link.stopped.wait(self._retry_s)

    def status(self) -> dict[str, Any]:
        """For the dashboard's state: ``{"enabled", "attached", "window"}``."""
        joined = self.link.status() if self.link is not None else {}
        return {
            "enabled": self.enabled,
            "attached": bool(joined.get("attached")),
            "window": joined.get("window"),
        }

    def close(self, timeout: float = 3.0) -> None:
        """Leave the window and end the thread; returns within ``timeout`` either way."""
        if self.link is not None:
            self.link.stop()
        if self._thread is not None:
            self._thread.join(timeout)

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state-dir", default=None, help="the dashboard's state folder")
    parser.add_argument(
        "--sid", default=None, help="the terminal window to join (default: the newest one)"
    )
    parser.add_argument(
        "--link-view-only",
        action="store_true",
        help="let the paired page watch but change nothing on this machine",
    )
    parser.add_argument("--run-dir", default=None, help=argparse.SUPPRESS)


def run(state: Path, args: argparse.Namespace) -> int:
    def log(text: str) -> None:
        print(time.strftime("%Y-%m-%d %H:%M:%S ") + text, flush=True)

    sid = str(args.sid) if args.sid else None
    if sid and not _SID.match(sid):
        print("LINK: --sid is a terminal window's session id", file=sys.stderr)
        return EXIT_NO_CONNECTION
    run_dir = Path(args.run_dir).expanduser() if args.run_dir else default_run_dir()
    view_only = bool(getattr(args, "link_view_only", False)) or view_only_env()
    rig = Rig(state, view_only=view_only)
    link = Link(state, run_dir=run_dir, sid=sid, log=log, rig=rig)
    owned = link.rig.owned_link()
    if owned is not None:
        # One link for a state folder: the dashboard's.
        print(f"LINK: {_owned_note(state, owned)}", flush=True)
        return 0
    if find_window(run_dir, sid) is None:
        which = f"No terminal window {sid} is" if sid else "No terminal window is"
        print(
            f"LINK: {which} running on this computer. Start `mana` in a terminal, then run "
            "this again.",
            file=sys.stderr,
        )
        return EXIT_NO_CONNECTION
    if not link.rig.running():
        print(
            f"LINK: The dashboard is not running for {state}. Start `alhazen dashboard`, then "
            "run this again.",
            file=sys.stderr,
        )
        return EXIT_NO_CONNECTION
    log(
        f"alhazen {__version__} terminal link; dashboard state {state}. "
        + (
            "View only: the paired page can change nothing here."
            if view_only
            else "The paired page can use this dashboard (--link-view-only only shows it)."
        )
        + " Ctrl+C stops it."
    )
    threading.Thread(
        target=_yield_to_the_dashboard, args=(link, state, log), name="link-owner", daemon=True
    ).start()
    try:
        return link.run_forever()
    except KeyboardInterrupt:
        log("stopped")
        return 0
    finally:
        link.stop()


def _owned_note(state: Path, said: dict[str, Any]) -> str:
    where = "waiting for a terminal window"
    if said.get("attached"):
        where = f"joined to terminal window {said.get('window')}"
    return (
        f"The dashboard for {state} runs the link itself ({where}). Nothing to start; "
        "this command is for a dashboard started with `alhazen dashboard --no-link`."
    )


def _yield_to_the_dashboard(link: Link, state: Path, log: Log, every_s: float = POLL_S) -> None:
    """Stop this command's link when a dashboard that runs its own takes the state folder
    (the dashboard restarted without ``--no-link``): one link for a state folder."""
    while not link.stopped.wait(every_s):
        said = link.rig.owned_link()
        if said is not None:
            log(_owned_note(state, said))
            link.stop()
            return
