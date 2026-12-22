"""Loopback-only HTTP entry point for the experiment workspace."""

from __future__ import annotations

import argparse
import contextlib
import errno
import hmac
import json
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from pydantic import ValidationError

from alhazen import __version__
from alhazen._atomic import replace_file
from alhazen.cli.console_break import interrupt_on_console_break
from alhazen.cli.machine_rig_sync import RigSync
from alhazen.cli.monitor_proxy import GONE, Gone, MonitorProxy, saved_page
from alhazen.cli.native_chooser import NativeChooser
from alhazen.cli.people import Conflict
from alhazen.cli.remote_access import (
    NO_BROWSE,
    VIEW_ONLY_REASON,
    LibraryOnly,
    RemoteAccess,
    is_write,
    remote_source,
)
from alhazen.cli.terminal_link import OwnedLink, link_enabled, pid_alive
from alhazen.cli.workspace import (
    MEDIA_TYPES,
    Launch,
    Workspace,
    calibration_picture,
    now,
    parse_parameters,
    path_inside,
)
from alhazen.cli.workspace_account import AccountView
from alhazen.cli.workspace_data import DataView
from alhazen.cli.workspace_estimate import DurationEstimator, EstimateRequest
from alhazen.cli.workspace_library import Library, session_summaries
from alhazen.cli.workspace_live import LiveReports, system_info
from alhazen.cli.workspace_manage import Management
from alhazen.cli.workspace_upload import Uploads
from alhazen.errors import AlhazenError
from alhazen.live_monitor import runtime as live_monitor_runtime
from alhazen.platform_client.library import LibraryError

ASSETS = Path(__file__).with_name("assets")
MONITOR_ASSETS = Path(live_monitor_runtime.__file__).with_name("assets")
# The page's own files, by URL: (file under ASSETS, content type). Served to
# anyone who can reach the loopback port, without the token: none of them
# holds anything but the page itself. The fonts are the workspace's own
# (Albert Sans and JetBrains Mono, SIL OFL, assets/fonts/OFL-*.txt), since the
# page may load nothing from outside (the CSP below) and a rig may have no
# internet.
PAGE_ASSETS = {
    "/": ("workspace.html", "text/html; charset=utf-8"),
    # The page: its data layer (boot), then the kit, the live feed, the blocks,
    # the shell, the backend actions and the listbox, menu and dialog system.
    "/workspace_boot.js": ("workspace_boot.js", "text/javascript; charset=utf-8"),
    "/workspace_kit.js": ("workspace_kit.js", "text/javascript; charset=utf-8"),
    "/workspace_feed.js": ("workspace_feed.js", "text/javascript; charset=utf-8"),
    "/workspace_blocks.js": ("workspace_blocks.js", "text/javascript; charset=utf-8"),
    "/workspace_shell.js": ("workspace_shell.js", "text/javascript; charset=utf-8"),
    "/workspace_actions.js": ("workspace_actions.js", "text/javascript; charset=utf-8"),
    "/workspace_ui.js": ("workspace_ui.js", "text/javascript; charset=utf-8"),
    "/workspace_options.js": ("workspace_options.js", "text/javascript; charset=utf-8"),
    "/workspace_dialogs.js": ("workspace_dialogs.js", "text/javascript; charset=utf-8"),
    "/workspace_page.js": ("workspace_page.js", "text/javascript; charset=utf-8"),
    "/workspace_rams.css": ("workspace_rams.css", "text/css; charset=utf-8"),
    "/workspace_shell.css": ("workspace_shell.css", "text/css; charset=utf-8"),
    "/workspace_ui.css": ("workspace_ui.css", "text/css; charset=utf-8"),
    # Parts the page mounts where it leaves a place for them: a rig's
    # measurements (Measure rig), an upload's login, preview and progress, the
    # juice a session delivered and the training ladders' history.
    "/workspace_measure.js": ("workspace_measure.js", "text/javascript; charset=utf-8"),
    "/workspace_forms.js": ("workspace_forms.js", "text/javascript; charset=utf-8"),
    "/workspace_gate.js": ("workspace_gate.js", "text/javascript; charset=utf-8"),
    "/workspace_safe.js": ("workspace_safe.js", "text/javascript; charset=utf-8"),
    "/workspace_problem.js": ("workspace_problem.js", "text/javascript; charset=utf-8"),
    "/workspace_measure.css": ("workspace_measure.css", "text/css; charset=utf-8"),
    "/workspace_rig_measure.js": ("workspace_rig_measure.js", "text/javascript; charset=utf-8"),
    "/workspace_rig_measure.css": ("workspace_rig_measure.css", "text/css; charset=utf-8"),
    "/workspace_upload.js": ("workspace_upload.js", "text/javascript; charset=utf-8"),
    "/workspace_upload.css": ("workspace_upload.css", "text/css; charset=utf-8"),
    "/workspace_juice.js": ("workspace_juice.js", "text/javascript; charset=utf-8"),
    "/workspace_juice.css": ("workspace_juice.css", "text/css; charset=utf-8"),
    "/workspace_compare.js": ("workspace_compare.js", "text/javascript; charset=utf-8"),
    "/workspace_compare.css": ("workspace_compare.css", "text/css; charset=utf-8"),
    "/workspace_training.js": ("workspace_training.js", "text/javascript; charset=utf-8"),
    "/workspace_training.css": ("workspace_training.css", "text/css; charset=utf-8"),
    # The device status view, the live monitor's own (it carries it inline):
    # one drawing of the devices for Session setup, Live session and the monitor.
    "/device_view.js": (
        str(MONITOR_ASSETS / "device_view.js"),
        "text/javascript; charset=utf-8",
    ),
    "/device_view.css": (str(MONITOR_ASSETS / "device_view.css"), "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/fonts/AlbertSans-latin.woff2": ("fonts/AlbertSans-latin.woff2", "font/woff2"),
    "/fonts/JetBrainsMono-latin.woff2": ("fonts/JetBrainsMono-latin.woff2", "font/woff2"),
}
# Written beside the lock by the server that holds it: its process id, when it
# took the workspace and, once bound, the address of its page. The lock alone
# says only that *someone* has the workspace; this says who, so the refusal
# can tell the person which window to go back to or which process to stop.
HOLDER_RECORD = "server.json"
# How long a second `alhazen dashboard` waits for the one holding the
# workspace to give an address that answers, and each ask of that address.
HOLDER_WAIT_S = 30.0
HOLDER_ANSWER_S = 2.0
# Every response's policy: the page and its assets, nothing from elsewhere.
PAGE_CSP = (
    "default-src 'self'; img-src 'self'; "
    "media-src 'self'; style-src 'self'; script-src 'self'; font-src 'self'; "
    # The page embeds the live session monitor, which the run serves
    # on another loopback port; nothing else may be framed.
    "connect-src 'self'; frame-src http://127.0.0.1:*; "
    "frame-ancestors 'none'; base-uri 'none'"
)
# The live monitor page the dashboard serves for a run (cli/monitor_proxy.py):
# one self-contained document, framed only by this dashboard, asking only it.
MONITOR_PAGE_CSP = (
    "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src data:; connect-src 'self'; "
    "frame-ancestors 'self'; base-uri 'none'"
)
# A figure from a data folder (/data/file). Shown in an <img>, where no
# policy matters; opened on its own, an SVG is a document that could carry
# script, and `sandbox` gives it an opaque origin with scripts off, so it can
# never act as the workspace.
DATA_FILE_CSP = "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'"
# A run's saved live monitor page (/data-page/<ticket>, see
# workspace_data.DataView.page_ticket). Its script and style are inline, so
# they are allowed — and nothing else: no requests (connect-src), no frames,
# no forms, no framing of it, images only from itself. The page renders the
# snapshot embedded in it and needs nothing more.
SAVED_PAGE_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
# The same page framed by the workspace's Live session page, for a run that has
# ended (?framed=1): the one difference is that this dashboard may frame it.
SAVED_FRAMED_CSP = SAVED_PAGE_CSP.replace("frame-ancestors 'none'", "frame-ancestors 'self'")


def record_holder(directory: Path, *, url: str | None = None, link: bool | None = None) -> None:
    """Record this process as the workspace's holder, with its page's address
    once the server has bound a port (the lock is taken before that).

    Written first as soon as the lock is held, replacing whatever a holder
    that was killed left behind: from then on the file never names anyone but
    this process."""
    # `alhazen` and `shutdown` let whoever finds this server (a second
    # `alhazen dashboard`, a tool that started it in the background) tell which
    # alhazen it runs and that POST /api/shutdown can stop it.
    record: dict[str, Any] = {
        "pid": os.getpid(),
        "started": now(),
        "alhazen": __version__,
        "shutdown": True,
    }
    if url is not None:
        record["url"] = url
    if link is not None:
        # Whether this dashboard can be reached through the terminal link (it
        # runs its own, terminal_link.OwnedLink): what tells a dashboard Mana
        # can show from one started with --no-link, or by an alhazen from
        # before the link (which writes no `link` at all), without starting it.
        record["link"] = link
    # The record carries the page's URL, token included: owner-only, like the token itself.
    _write_owner_only(directory / HOLDER_RECORD, json.dumps(record, indent=2))


def _write_owner_only(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically, readable by its owner only (mode 0600 from
    creation; on Windows the folder's permissions apply)."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        replace_file(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _read_holder(directory: Path) -> dict[str, Any] | None:
    """The holder's record, or None when there is none that can be read (it is
    replaced whole, so that is a holder that has not written one yet)."""
    try:
        record = json.loads((directory / HOLDER_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _record_url(record: dict[str, Any] | None) -> str | None:
    url = record.get("url") if record else None
    return url if isinstance(url, str) and url.startswith("http://127.0.0.1:") else None


def holder_answers(url: str, directory: Path, timeout: float = HOLDER_ANSWER_S) -> bool:
    """Whether the dashboard of `directory` answers at `url` now.

    Asked with the page token the record carries, of the address it names:
    only the server that wrote that record knows the token, so an answer is
    the holder's. An address nobody listens on, one another program has since
    been given, and a dashboard of some other workspace all fail here."""
    origin, _, token = url.partition("/#token=")
    request = urllib.request.Request(origin + "/api/state", headers={"X-Alhazen-Token": token})
    # No proxy, whatever the environment says: this is the loopback.
    ask = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    try:
        with ask(request, timeout=timeout) as answer:
            state = json.loads(answer.read())
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict):
        return False
    theirs = state.get("directory")
    return theirs is None or Path(str(theirs)) == directory


def wait_for_holder(
    directory: Path,
    deadline: float,
    *,
    poll_s: float = 0.1,
    alive: Callable[[Any], bool] = pid_alive,
    answers: Callable[[str, Path], bool] = holder_answers,
) -> tuple[str, dict[str, Any] | None]:
    """Wait for the dashboard that holds `directory` to give an address that
    answers: ("answers", its record), ("free", None) when the lock was let go
    meanwhile, or ("silent", the last record read) at `deadline`.

    The record found beside a held lock is not yet the holder's word: for a
    moment after the lock is taken it can still be the one a dashboard killed
    weeks ago left there, naming a process id that may since have been given
    to something else and an address nobody listens on. So a record counts
    only once its process exists and its address answers with its token."""
    record = None
    while True:
        record = _read_holder(directory)
        url = _record_url(record)
        if record is not None and url and alive(record.get("pid")) and answers(url, directory):
            return "answers", record
        if not lock_held(directory):
            return "free", None
        if time.monotonic() >= deadline:
            return "silent", record
        time.sleep(poll_s)


class WorkspaceInUse(ValueError):
    """Another server holds the workspace; `url` is its page, when known."""

    def __init__(self, message: str, url: str | None) -> None:
        super().__init__(message)
        self.url = url


def _take_lock(lock: Any) -> None:
    """Take the workspace's lock on the open `server.lock`; OSError when held."""
    if sys.platform == "win32":
        import msvcrt

        # The byte that is locked has to exist; written once, not on every
        # ask (opened for appending, each write would add one).
        if lock.seek(0, os.SEEK_END) == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_lock(lock: Any) -> None:
    if sys.platform == "win32":
        import msvcrt

        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def lock_held(directory: Path) -> bool:
    """Whether some process holds `directory`'s lock now (asked by taking it
    and letting it go at once)."""
    try:
        with (directory / "server.lock").open("a+b") as lock:
            _take_lock(lock)
            _release_lock(lock)
    except OSError:
        return True
    return False


@contextmanager
def workspace_lock(directory: Path) -> Iterator[None]:
    """Hold an OS lock, released even on a crash, before recovering history.

    While held, `server.json` beside it names this process; a second server
    refused the lock reads it to say what to open or stop (`serve`)."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "server.lock").open("a+b") as lock:
        try:
            _take_lock(lock)
        except OSError as exc:
            raise WorkspaceInUse(
                f"A dashboard already has this workspace open: {directory}. Stop that "
                "process, or run with --state-dir to use another workspace.",
                None,
            ) from exc
        # At once, before anything slow: the record a killed dashboard left
        # is gone from here on, so nobody who finds the lock held reads it as
        # this one's.
        record_holder(directory)
        try:
            yield
        finally:
            # The record goes before the lock does: a stale one would name a
            # dead process to the next server, which must simply take over.
            (directory / HOLDER_RECORD).unlink(missing_ok=True)
            _release_lock(lock)


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    # A page opens with some forty requests, each its own connection, and the
    # socketserver default keeps five waiting. Windows refuses the ones over
    # that (other systems make them wait), so a stylesheet, a script or a read
    # of the page was lost at random on every load.
    request_queue_size = 128
    # On Windows SO_REUSEADDR lets a second server bind a port another one is
    # listening on, and the two then share its connections at random: there
    # `--port` of a port in use started a dashboard nobody could reach. Without
    # it Windows refuses the bind, as other systems do with it.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, workspace: Workspace, port: int = 0, *, link_view_only: bool = False):
        self.workspace = workspace
        self.token = secrets.token_urlsafe(32)
        # The Data view's reads of saved sessions (workspace_data.py).
        self.data = DataView(workspace)
        # The management pages' reads and writes (workspace_manage.py).
        self.manage = Management(workspace, self.data)
        # Requests from a remote page, through the terminal link: whether they may change
        # anything here, and the record of what they changed (remote_access.py).
        self.remote = RemoteAccess(workspace.directory, view_only=link_view_only)
        # Browse…: the system's folder and file chooser (native_chooser.py).
        self.chooser = NativeChooser()
        # The Run page's duration estimate (workspace_estimate.py).
        self.estimates = DurationEstimator(workspace)
        # Live session's reports, read from a session's own live monitor
        # (workspace_live.py).
        self.live = LiveReports(workspace)
        self.monitors = MonitorProxy(workspace)
        # Uploads of saved sessions to an upload server (workspace_upload.py), and the
        # servers, synced with the library's account like the rig configs (upload_servers.py).
        self.uploads = Uploads(workspace, self.data, connection=self._rig_connection)
        # The owner's library on a platform (workspace_library.py).
        self.library = Library(workspace)
        # The experiments a remote page sees and acts on: the library's (remote_access.py).
        self.library_only = LibraryOnly(workspace, self.library)
        # The Account page: what the library's account is and holds, read only
        # (workspace_account.py); every change is made on the platform.
        self.account = AccountView(self.library)
        # This machine's rig configs, synced with the same library's platform
        # (machine_rig_sync.py); the timer starts with serving (_serve).
        workspace.rig_sync = self.rig_sync = RigSync(
            workspace.machine,
            self._rig_connection,
            templates=workspace.template_texts,
            schema=workspace.rig_schema,
            version=__version__,
        )
        # Set once the page asked to shut down (request_shutdown); a launch
        # arriving after that is refused rather than started and then stopped.
        self.shutting_down = False
        # The live monitor for a terminal window on this computer (terminal_link.py):
        # off until _serve starts it, so a server built without serving runs none.
        self.terminal_link = OwnedLink(workspace.directory, enabled=False)
        # When this server started, for the report it sends its library on
        # closing (the sessions run since then), and why it closed.
        self.started = now()
        self.close_reason = "stopped"
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self) -> None:
        """Bind without asking a name server who 127.0.0.1 is.

        ``HTTPServer.server_bind`` calls ``socket.getfqdn(host)`` for a
        ``server_name`` this server never reads: a reverse DNS lookup. On macOS
        that lookup is what brings up "Allow Python to find devices on local
        networks?" as the dashboard starts, and the start waits for the answer.
        """
        try:
            socketserver.TCPServer.server_bind(self)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            port = self.server_address[1]
            raise OSError(
                f"Port {port} is in use by another program. Leave --port out for a free one, "
                "or give another."
            ) from exc
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]

    def _rig_connection(self) -> Any:
        """The library's connection and a client for it, or None when none is set up."""
        source = self.library.source()
        if source is None:
            return None
        return source, self.library._client_factory(source)

    def library_changed(self) -> None:
        """A library was connected or disconnected: the rig configs and the upload
        servers sync with it now, so their pages say where they stand with this
        library rather than with the one before, until the next sync is due."""
        self.rig_sync.soon()
        self.uploads.server_sync.soon()

    def request_shutdown(self) -> None:
        """Stop serving shortly, unless a session is running (Conflict)."""
        workspace = self.workspace
        with workspace.lock:
            if workspace.active:
                raise Conflict(
                    "A session is running. Stop it on its Run page first, "
                    "then shut the dashboard down."
                )
            if workspace.rig_measure.active:
                raise Conflict(
                    "A rig is being measured. Stop it on the Rigs page first, "
                    "then shut the dashboard down."
                )
            if self.shutting_down:
                return
            self.shutting_down = True
            self.close_reason = "shut down from the page"
        print("Shut down from the dashboard page.", flush=True)
        # shutdown() waits for serve_forever to return, so it cannot run on
        # this handler's thread; the short delay lets the answer go out.
        threading.Timer(0.2, self.shutdown).start()

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def url(self) -> str:
        return f"{self.origin}/#token={self.token}"


class RequestTooLarge(ValueError):
    """A declared body over the limit: answered 413, and never read."""


class Handler(BaseHTTPRequestHandler):
    server: DashboardServer
    # Socket timeout for one connection. A client that declares a longer
    # Content-Length than it sends would otherwise hold rfile.read — and this
    # handler thread — for as long as it stays connected. Generous for a
    # loopback client; one that stalls this long has gone away.
    timeout = 30
    # The change a remote page asked for, once it is known to be one (_post).
    _remote_write: tuple[str, str, dict[str, Any]] | None = None

    def send_response(self, code: int, message: str | None = None) -> None:
        # Before the answer goes out: whoever reads the record next finds it there.
        self._record_remote(int(code))
        super().send_response(code, message)

    def _record_remote(self, status: int) -> None:
        if self._remote_write is not None:
            source, path, body = self._remote_write
            self._remote_write = None
            self.server.remote.record(source, path, body, status)

    def log_message(self, *args: Any) -> None:
        # Request paths may carry a media token; never put it in console logs.
        pass

    def _headers(self, status: int, kind: str, size: int, csp: str = PAGE_CSP) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp)

    def _monitor(self, ask: Any) -> None:
        """A live monitor's answer, passed on; 204 marked gone once the run
        has ended or its monitor no longer answers (cli/monitor_proxy.py)."""
        try:
            status, data, kind, passed = ask()
        except Gone:
            self._headers(204, "text/plain", 0)
            self.send_header(GONE, "gone")
            self.end_headers()
            return
        self._headers(status, kind, len(data))
        for name, value in passed.items():
            self.send_header(name, value)
        self.end_headers()
        if status != 204:
            self.wfile.write(data)

    def _json(self, payload: Any, status: int = 200) -> None:
        data = json.dumps(payload, allow_nan=False).encode()
        self._headers(status, "application/json; charset=utf-8", len(data))
        self.end_headers()
        self.wfile.write(data)

    def _refuse(self, status: int, reason: object) -> None:
        """Answer a request that failed with its status and reason — unless
        the client has already gone.

        The refusal goes back on the socket the request came in on. A client
        that closed it (a tab closed mid-request; on Windows the connection is
        then aborted, WinError 10053) makes this write raise in its turn, and
        an exception out of an except clause escapes the handler: socketserver
        then prints its traceback into the dashboard's console, which is what
        the owner saw. Nobody is left to read the reason, so there is nothing
        more to do.
        """
        # No one is left to read the reason (see above), so a write that
        # meets the closed socket ends here.
        with contextlib.suppress(ConnectionError):
            self._json({"error": str(reason)}, status)

    def _fault(self, exc: Exception) -> None:
        """Answer a request that met an error nothing above expected.

        Left to escape, it closes the connection with no answer: the page
        can then say only "Failed to fetch", and the reason is a traceback in
        a console nobody at the rig is reading. The traceback is still
        printed there; the page is told what went wrong and stays usable.
        """
        traceback.print_exc()
        self._refuse(500, f"The dashboard met an error it did not expect: {exc!r}")

    def _request(self) -> tuple[str, dict[str, list[str]]]:
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            # Almost always someone who typed localhost:PORT; tell them the
            # URL that works rather than leaving "Invalid host" to decode.
            raise PermissionError(
                f"Invalid host header: open the dashboard at the printed http://{host} URL, "
                "not through another name such as localhost"
            )
        origin = self.headers.get("Origin")
        if origin and origin != self.server.origin:
            raise PermissionError("Cross-origin requests are not allowed")
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        if any(len(v) != 1 for v in query.values()):
            raise ValueError("Query parameters may only appear once")
        # /data/ is the Data view's figures, fetched with the token in the
        # URL like /media/. /data-page/<ticket> is not here on purpose: its
        # ticket is the secret (DataView.page_ticket).
        if path.startswith(("/api/", "/media/", "/data/", "/calibration-picture")):
            token = self.headers.get("X-Alhazen-Token", query.get("token", [""])[0])
            if not hmac.compare_digest(token.encode(), self.server.token.encode()):
                raise PermissionError(
                    "Open the dashboard using the URL printed by alhazen dashboard"
                )
        return path, query

    def do_GET(self) -> None:
        try:
            path, query = self._request()
            workspace = self.server.workspace
            source = remote_source(self.headers)
            only = self.server.library_only
            if source:
                only.check_read(path, query)
            if path == "/api/state":
                # The workspace's state, and whether this dashboard's link has a
                # terminal window: {"enabled", "attached", "window", "view_only"}.
                state = {
                    **workspace.state(),
                    "terminal_link": {
                        **self.server.terminal_link.status(),
                        "view_only": self.server.remote.view_only(),
                    },
                }
                if source:
                    # The page then turns Browse… off with the reason (workspace_ui.js).
                    state["remote"] = {
                        "from": source,
                        "view_only": self.server.remote.view_only(),
                        "no_browse": NO_BROWSE,
                    }
                    state = only.filtered(path, state)
                self._json(state)
            elif path == "/api/schema":
                self._json(
                    workspace.schema(
                        query.get("project", [""])[0], query.get("task", [None])[0] or None
                    )
                )
            elif path == "/api/config":
                self._json(
                    workspace.config(query.get("project", [""])[0], query.get("path", [""])[0])
                )
            elif path == "/api/training":
                # The training ladders' history (Workspace.training): per
                # stage its sessions and success rates, per subject the
                # criterion's recommendation. For the Run and History pages.
                self._json(workspace.training(query.get("project", [""])[0]))
            elif path == "/api/rig":
                # The Rig menu's summary: the rig as it would run, merged when
                # it extends a shared one (Workspace.rig). `rig` is the menu's
                # value — a project-relative path, or alhazen/<name>.
                self._json(workspace.rig(query.get("project", [""])[0], query.get("rig", [""])[0]))
            elif path == "/api/machine-rigs":
                # This machine's rig configs (Workspace.machine_status): each with its
                # file, settings, calibrations and sync state; a due sync starts behind.
                self.server.rig_sync.due()
                self._json(workspace.machine_status())
            elif path == "/api/machine-rigs/templates":
                # The rigs a new config can start from: registered experiments' and
                # alhazen's shared rigs (the only place they are offered).
                templates = workspace.machine_template_list()
                self._json(only.filtered(path, templates) if source else templates)
            elif path == "/api/machine-rigs/history":
                self._json(workspace.machine_history(query.get("id", [""])[0]))
            elif path == "/api/machine-rigs/version":
                self._json(
                    workspace.machine_version(query.get("id", [""])[0], query.get("file", [""])[0])
                )
            elif path == "/api/machine-rigs/measurements":
                # One config's measurements (cli/rig_measurements.py): the latest per
                # measurement, the history, what can be measured and the run in progress.
                self._json(workspace.rig_measurements(query.get("id", [""])[0]))
            elif path == "/api/machine-rigs/measurements/report":
                self._json(
                    workspace.rig_measurement_report(
                        query.get("id", [""])[0], query.get("entry", [""])[0]
                    )
                )
            elif path == "/api/machine-rig/schema":
                # RigConfig's JSON schema, for the rig fields' choices.
                self._json(workspace.rig_schema())
            elif path == "/api/session-rig":
                # What the Run page's Rig section starts from for one task
                # (Workspace.session_rig): the machine's rig, the carried
                # event lines and settings, and the task's events.
                self._json(
                    workspace.session_rig(
                        query.get("project", [""])[0],
                        query.get("task", [None])[0] or None,
                        query.get("mode", [None])[0] or None,
                        query.get("config", [None])[0] or None,
                    )
                )
            elif path == "/api/system":
                # The rail and the Rig check: this dashboard's alhazen, this
                # machine's name and the free space where the experiment writes.
                self._json(system_info(workspace, query.get("project", [""])[0] or None))
            elif path.startswith("/api/runs/") and path.endswith("/monitor-page"):
                # This alhazen's live monitor page for the run, whatever
                # alhazen the run's project is pinned to (cli/monitor_proxy.py).
                run_id = path.removeprefix("/api/runs/")[: -len("/monitor-page")]
                data = self.server.monitors.page(run_id).encode()
                self._headers(200, "text/html; charset=utf-8", len(data), MONITOR_PAGE_CSP)
                self.end_headers()
                self.wfile.write(data)
            elif path.startswith("/api/runs/") and "/monitor/api/" in path:
                run_id, name = path.removeprefix("/api/runs/").split("/monitor/api/", 1)
                asked = {k: v[0] for k, v in query.items()}
                self._monitor(lambda: self.server.monitors.get(run_id, name, asked))
            elif path.startswith("/api/runs/") and path.endswith("/monitor"):
                # Live session's trial view: the running trial's picture, gaze
                # and phase, asked of the run's monitor for the page.
                run_id = path.removeprefix("/api/runs/")[: -len("/monitor")]

                def number(name: str) -> int:
                    text = query.get(name, ["0"])[0]
                    if not text.isdigit():
                        raise ValueError(f"{name} must be a whole number")
                    return int(text)

                self._json(
                    self.server.live.feed(run_id, number("trial"), number("gaze"), number("state"))
                )
            elif path.startswith("/api/runs/") and path.endswith("/live"):
                # Live session: what the run's own live monitor reports
                # (workspace_live.LiveReports), or the last report kept.
                run_id = path.removeprefix("/api/runs/")[: -len("/live")]
                self._json(self.server.live.report(run_id))
            elif path.startswith("/api/runs/"):
                detail = workspace.detail(path.removeprefix("/api/runs/"))
                self._json(only.filtered(path, detail) if source else detail)
            elif path.startswith("/media/"):
                parts = path.split("/", 3)
                if len(parts) != 4 or parts[2] not in workspace.runs:
                    raise FileNotFoundError("Unknown run")
                root = workspace.directory / "runs" / parts[2] / "media"
                target = path_inside(root, parts[3])
                if target.suffix.lower() not in MEDIA_TYPES:
                    raise ValueError("Only images and movies are served as media")
                self._file(target, MEDIA_TYPES[target.suffix.lower()], ranges=True)
            elif path == "/calibration-picture":
                # One of a project's calibration pictures, for the Rig
                # section's target preview: by name, only one its alhazen
                # listed at registration (workspace.calibration_picture).
                project = workspace.project(query.get("project", [""])[0])
                target = calibration_picture(project, query.get("name", [""])[0])
                self._file(target, "image/png")
            elif path.startswith("/api/data/"):
                self._json(self.server.data.get(path.removeprefix("/api/data/"), query))
            elif path == "/data/file":
                target, kind = self.server.data.file(
                    *(query.get(name, [""])[0] for name in ("project", "root", "run", "name"))
                )
                self._file(target, kind, csp=DATA_FILE_CSP)
            elif path.startswith("/api/manage/"):
                managed = self.server.manage.get(path.removeprefix("/api/manage/"), query)
                self._json(only.filtered(path, managed) if source else managed)
            elif path.startswith("/api/upload/"):
                sent = self.server.uploads.get(path.removeprefix("/api/upload/"), query)
                self._json(only.filtered(path, sent) if source else sent)
            elif path == "/api/library":
                if source:
                    # First, so the answer says when this starts a read of the list.
                    self.server.library.remote_view()
                self._library(self.server.library.get(), source)
            elif path == "/api/account":
                self._json(self.server.account.get())
            elif path == "/api/library/upload":
                # What an upload of a registered experiment would send (its last commit,
                # or its files with uncommitted changes), before the person sends it.
                self._json(
                    self.server.library.upload_preview(
                        query.get("project", [""])[0],
                        query.get("uncommitted", ["0"])[0] == "1",
                    )
                )
            elif path == "/api/ai":
                # The AI panel: whether the connected library's platform can answer.
                self._json(self.server.library.ai_status())
            elif path == "/data/download":
                # Any file of a session folder, as a download: never shown
                # in the page's origin (attachment, sandboxing CSP).
                target = self.server.manage.session_file(
                    *(query.get(name, [""])[0] for name in ("project", "root", "run", "name"))
                )
                self._file(
                    target, "application/octet-stream", csp=DATA_FILE_CSP, download=target.name
                )
            elif path.startswith("/data-page/"):
                target = self.server.data.page(path.removeprefix("/data-page/"))
                framed = query.get("framed", [""])[0] == "1"
                ours = saved_page(target.read_text(encoding="utf-8")) if framed else None
                if ours is not None:
                    data = ours.encode()
                    self._headers(200, "text/html; charset=utf-8", len(data), SAVED_FRAMED_CSP)
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self._file(
                        target,
                        "text/html; charset=utf-8",
                        # A file whose snapshot cannot be read is the file's own
                        # script: it is never framed, where it would run inside
                        # this dashboard's page.
                        csp=SAVED_PAGE_CSP,
                    )
            elif path in PAGE_ASSETS:
                name, kind = PAGE_ASSETS[path]
                self._file(ASSETS / name, kind)
            else:
                self._json({"error": "Not found"}, 404)
        except (ConnectionError, TimeoutError):
            # The client went away mid-response — a closed tab, a cancelled
            # fetch, a media stream nobody read for longer than `timeout`.
            # The whole ConnectionError family: BrokenPipeError and
            # ConnectionResetError, and ConnectionAbortedError, which is how
            # Windows reports a client that aborted (WinError 10053). That one
            # used to fall through to the OSError branch below, which wrote a
            # 400 to the dead socket and raised again.
            # There is nobody left to answer, and nothing to record.
            pass
        except PermissionError as exc:
            self._refuse(403, exc)
        except FileNotFoundError as exc:
            self._refuse(404, exc)
        except (ValueError, OSError, AlhazenError, LibraryError) as exc:
            self._refuse(400, exc)
        except Exception as exc:
            self._fault(exc)

    def _library(self, answer: dict[str, Any], source: str) -> None:
        """The library as the page shows it, to a remote page without the experiments
        that are not in it."""
        only = self.server.library_only
        self._json(only.filtered("/api/library", answer) if source else answer)

    def _body(self) -> dict[str, Any]:
        """Read exactly the declared JSON body before dispatching an action."""
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
            raise ValueError("One Content-Length is required")
        length = int(lengths[0])
        if length < 0 or length > 1024 * 1024:
            raise RequestTooLarge("Request must be at most 1 MiB")
        # Read before the Content-Type is judged, for the reason do_POST gives:
        # a refusal with the body unread makes Windows reset the connection.
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("The request body ended early")
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise ValueError("Content-Type must be application/json")
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object")
        return body

    def do_POST(self) -> None:
        try:
            self._post()
        finally:
            self._record_remote(500)

    def _post(self) -> None:
        try:
            # The body is read before the request is judged. Refusing with its
            # bytes still unread in the socket makes Windows reset the
            # connection on close, and the browser then reports "Failed to
            # fetch" in place of the 403 and its reason (the tests saw it as
            # WinError 10053 on the auth refusals).
            body = self._body()
            path, _ = self._request()
            source = remote_source(self.headers)
            if source and is_write(path, body):
                self._remote_write = (source, path, body)
                if self.server.remote.view_only():
                    raise PermissionError(VIEW_ONLY_REASON)
            if source:
                job = self.server.uploads.job()["job"] or {}
                self.server.library_only.check_write(path, body, job.get("project"))
            workspace = self.server.workspace
            if path.startswith("/api/runs/") and "/monitor/api/" in path:
                run_id, name = path.removeprefix("/api/runs/").split("/monitor/api/", 1)
                sent = json.dumps(body).encode()
                self._monitor(lambda: self.server.monitors.post(run_id, name, sent))
            elif path == "/api/projects":
                if not all(
                    isinstance(body.get(name, default), str)
                    for name, default in (("path", None), ("python", ""), ("project", ""))
                ):
                    raise ValueError("Project path and interpreter must be strings")
                self._json(
                    workspace.add(body["path"], body.get("python", ""), body.get("project", "")),
                    201,
                )
            elif path == "/api/projects/remove":
                workspace.remove(body.get("id", ""))
                self._json({"ok": True})
            elif path == "/api/parameters":
                if not isinstance(body.get("text"), str):
                    raise ValueError("Parameter YAML must be text")
                self._json({"values": parse_parameters(body["text"])})
            elif path == "/api/task-settings":
                self._json(workspace.task_settings(body))
            elif path == "/api/calibration-settings":
                self._json(workspace.calibration_settings(body))
            elif path == "/api/rig-settings":
                self._json(workspace.check_session_settings(body))
            elif path == "/api/runs":
                if self.server.shutting_down:
                    raise Conflict("The dashboard is shutting down; start it again to run.")
                self._json(workspace.start(Launch.model_validate(body)), 201)
            elif path == "/api/machine-rigs/create":
                self._json(workspace.setup_machine(body), 201)
            elif path == "/api/machine-rigs/save":
                self._json(workspace.save_machine(body))
            elif path == "/api/machine-rigs/check":
                self._json(workspace.check_machine(body))
            elif path == "/api/machine-rigs/rename":
                self._json(workspace.rename_machine(body))
            elif path == "/api/machine-rigs/machine-name":
                self._json(workspace.name_this_machine(body))
            elif path == "/api/machine-rigs/default":
                self._json(workspace.default_machine(body))
            elif path == "/api/machine-rigs/delete":
                self._json(workspace.delete_machine(body))
            elif path == "/api/machine-rigs/resolve":
                self._json(workspace.resolve_machine(body))
            elif path == "/api/machine-rigs/sync":
                self._json(workspace.sync_machine())
            elif path == "/api/machine-rigs/measure":
                if self.server.shutting_down:
                    raise Conflict("The dashboard is shutting down; start it again to measure.")
                self._json(workspace.measure_rig(body), 201)
            elif path == "/api/machine-rigs/measure/stop":
                self._json(workspace.stop_rig_measure(body))
            elif path == "/api/measure/answer":
                self._json(workspace.answer_measurement(body))
            elif path == "/api/machine-rigs/measurements/apply-gamma":
                self._json(workspace.apply_rig_gamma(body))
            elif path == "/api/estimate":
                self._json(self.server.estimates.estimate(EstimateRequest.model_validate(body)))
            elif path == "/api/stop":
                workspace.stop(body.get("id", ""))
                self._json({"ok": True})
            elif path == "/api/shutdown":
                # The page's Shut down button: the same stop as Ctrl+C, for a
                # server started where nobody has its terminal (in the
                # background, by a tool). Refused while a session runs, so a
                # click can never end one; the answer goes out first, then the
                # serve loop ends and _serve's finally releases everything.
                self.server.request_shutdown()
                self._json({"ok": True})
            elif path == "/api/data/notes":
                # The operator's notes on a saved session (workspace_data.py).
                self._json(self.server.data.save_notes(body))
            elif path == "/api/manage/choose-path":
                # Browse…: the system's own folder or file chooser, opened on this
                # computer for a page that is open on it (native_chooser.py). The
                # request waits while the chooser is open.
                self._json(
                    self.server.chooser.choose(
                        body, client=self.client_address[0], headers=self.headers
                    )
                )
            elif path.startswith("/api/manage/"):
                self._json(self.server.manage.post(path.removeprefix("/api/manage/"), body))
            elif path.startswith("/api/upload/"):
                self._json(self.server.uploads.post(path.removeprefix("/api/upload/"), body))
            elif path == "/api/library/refresh":
                self._library(self.server.library.refresh(), source)
            elif path == "/api/account/refresh":
                self._json(self.server.account.get(refresh=True))
            elif path == "/api/ai/chat":
                # The support chat, relayed to the platform with the library's machine
                # token; the owner's AI key never reaches this machine.
                self._json(self.server.library.ai_chat(body.get("messages"), body.get("context")))
            elif path == "/api/library/connect":
                # The page's connection form: a platform address and a machine
                # token (checked against the platform before it is saved).
                if not isinstance(body.get("url"), str) or not isinstance(
                    body.get("token", ""), str
                ):
                    raise ValueError("A platform address and a token are expected")
                label = body.get("label")
                answer = self.server.library.connect(
                    body["url"],
                    body.get("token", ""),
                    label if isinstance(label, str) else None,
                )
                self.server.library_changed()
                self._library(answer, source)
            elif path == "/api/library/upload":
                # Upload a registered experiment into the connected library: a private
                # listing in the account, a new version of it when uploaded before.
                if not isinstance(body.get("project"), str) or not isinstance(
                    body.get("uncommitted", False), bool
                ):
                    raise ValueError("An experiment and a yes/no uncommitted are expected")
                self._json(
                    self.server.library.upload(body["project"], body.get("uncommitted", False)),
                    202,
                )
            elif path == "/api/library/disconnect":
                answer = self.server.library.disconnect()
                self.server.library_changed()
                self._library(answer, source)
            elif path == "/api/library/download":
                if not isinstance(body.get("id"), str) or not isinstance(
                    body.get("replace", False), bool
                ):
                    raise ValueError("A copy id and a yes/no replace are expected")
                self._json(
                    self.server.library.download(body["id"], body.get("replace", False)), 202
                )
            else:
                self._json({"error": "Not found"}, 404)
        except ConnectionError:
            # The client went away mid-response: a closed tab, a cancelled
            # fetch. The whole family, as in do_GET — Windows's
            # ConnectionAbortedError (WinError 10053) included, which used to
            # reach the OSError branch below and its write to the dead socket.
            # There is nobody left to answer, and nothing to record —
            # whatever the request did (a launch, a stop) is in the workspace
            # state the next poll shows.
            pass
        except RequestTooLarge as exc:
            self._refuse(413, exc)
        except TimeoutError:
            # The declared body never fully arrived (see `timeout`); the
            # connection is still good, so the client is told why.
            self._refuse(408, f"The request body did not arrive within {self.timeout} s")
        except PermissionError as exc:
            self._refuse(403, exc)
        except FileNotFoundError as exc:
            self._refuse(404, exc)
        except Conflict as exc:
            # A write made against a record or file that changed meanwhile:
            # nothing was saved, and the client is told to reload.
            self._refuse(409, exc)
        except LibraryError as exc:
            # The platform behind the library refused or could not be reached.
            self._refuse(502, exc)
        except (ValueError, OSError, AlhazenError, ValidationError) as exc:
            self._refuse(400, exc)
        except Exception as exc:
            self._fault(exc)

    def _file(
        self,
        path: Path,
        kind: str,
        ranges: bool = False,
        csp: str = PAGE_CSP,
        download: str | None = None,
    ) -> None:
        # An open descriptor pins the file whose size and range we send.
        with path.open("rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            start, end, status = 0, size - 1, 200
            header = self.headers.get("Range") if ranges else None
            if header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
                if match and any(match.groups()):
                    left, right = match.groups()
                    start = int(left) if left else max(0, size - int(right))
                    end = min(size - 1, int(right)) if left and right else size - 1
                else:
                    start = size
                if start >= size or end < start:
                    self._headers(416, kind, 0, csp)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                status = 206
            remaining = end - start + 1
            self._headers(status, kind, remaining, csp)
            if download is not None:
                # The name as RFC 6266 spells a UTF-8 one; never the path.
                self.send_header(
                    "Content-Disposition", f"attachment; filename*=UTF-8''{quote(download)}"
                )
            if ranges:
                self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            stream.seek(start)
            while remaining:
                block = stream.read(min(256 * 1024, remaining))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)


def serve(args: argparse.Namespace) -> int:
    directory = Path(args.state_dir) if args.state_dir else Path.home() / ".alhazen" / "dashboard"
    resolved = directory.expanduser().resolve()
    deadline = time.monotonic() + HOLDER_WAIT_S
    while True:
        try:
            with workspace_lock(resolved):
                return _serve(args, directory)
        except WorkspaceInUse:
            # Someone asked for the dashboard and another process has this
            # workspace: show them that one, once it is known to be there.
            found, record = wait_for_holder(resolved, deadline)
        if found == "free" and time.monotonic() < deadline:
            # The holder went away while this waited (it was closing, or
            # failed to start): the workspace is this one's to serve.
            continue
        holder = ""
        if record is not None and pid_alive(record.get("pid")):
            holder = f" — process {record.get('pid')}, started {record.get('started')}"
        if found != "answers":
            raise WorkspaceInUse(
                f"Another alhazen dashboard holds this workspace ({resolved}){holder}, and "
                f"gave no address that answers within {HOLDER_WAIT_S:.0f} s, so nothing was "
                "opened. Stop that process, or run with --state-dir to use another workspace.",
                None,
            )
        url = _record_url(record)
        assert url is not None
        # With --no-browser nothing is opened, here as anywhere else.
        if not args.no_browser:
            opened = with_rig_config(url, getattr(args, "rig_config", None))
            webbrowser.open(opened)
            print(f"Opened the dashboard that is already running: {opened}", flush=True)
        raise WorkspaceInUse(
            f"A dashboard already has this workspace open: {resolved}{holder}, at {url}. "
            "Open that address, stop that process, or run with --state-dir to use "
            "another workspace.",
            url,
        )


def with_rig_config(url: str, rig_config: str | None) -> str:
    """The page's address with ``?rig=<config>``, which the Run page preselects."""
    if not rig_config:
        return url
    head, hash_mark, fragment = url.partition("#")
    joiner = "&" if "?" in head else "?"
    return f"{head}{joiner}rig={quote(rig_config, safe='')}{hash_mark}{fragment}"


def _serve(args: argparse.Namespace, directory: Path) -> int:
    # The server is stopped the way it stops its runs: Ctrl+C, or on Windows a
    # console break — which must become the KeyboardInterrupt handled below,
    # so the active run is stopped and the workspace lock released rather than
    # both being abandoned by a process that simply vanished.
    interrupt_on_console_break()
    workspace = Workspace(directory)
    for path in args.project:
        workspace.add(path)
    # A project registered when its environment had no PsychoPy may have it
    # now (it comes with alhazen from 3.8.15): asked again in the background,
    # so the page's warning follows the environment rather than the day it
    # was registered.
    threading.Thread(
        target=workspace.recheck_psychopy, name="psychopy-recheck", daemon=True
    ).start()
    server = DashboardServer(
        workspace, args.port, link_view_only=bool(getattr(args, "link_view_only", False))
    )
    # Now that the port is known, the holder record can carry the address a
    # second `alhazen dashboard` should open instead of starting its own.
    link = link_enabled(bool(getattr(args, "no_link", False)))
    record_holder(workspace.directory, url=server.url, link=link)
    server.rig_sync.start()
    server.uploads.server_sync.start()
    # After the holder record has the address: the link reads the dashboard through it.
    # A thread of this process, never of a session's.
    server.terminal_link = OwnedLink(workspace.directory, enabled=link)
    server.terminal_link.start()
    if server.remote.view_only():
        print("Terminal link: view only; nothing can be changed here from Mana.", flush=True)
    print(
        f"Alhazen dashboard: {with_rig_config(server.url, getattr(args, 'rig_config', None))}",
        flush=True,
    )
    print(
        f"Workspace: {workspace.directory}\nCtrl+C stops the server and any active run; "
        "Shut down on the page stops it when no session is running.",
        flush=True,
    )
    if not args.no_browser:
        opened = with_rig_config(server.url, getattr(args, "rig_config", None))
        threading.Timer(0.25, webbrowser.open, args=(opened,)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        # Ctrl+C — or the console break armed above — is the documented way
        # to stop the server, not a fault: the finally stops the active run
        # and releases the workspace lock, and a traceback here would read as
        # a crash to the person who just asked it to stop.
        server.close_reason = "interrupted (Ctrl+C)"
    finally:
        server.terminal_link.close()
        server.rig_sync.close()
        server.server_close()
        server.uploads.close()
        workspace.close()
        # After the active run (if any) has stopped, so the report lists how
        # it ended. Bounded and never raising: a platform that cannot be
        # reached costs the shutdown a few seconds at most.
        _report_closed(server)
        server.library.close()
    return 0


def _report_closed(server: DashboardServer) -> None:
    """Tell the connected library that this dashboard closed (workspace_library)."""
    try:
        sessions = session_summaries(server.workspace, server.started)
        message = server.library.report_closed(
            started=server.started, sessions=sessions, reason=server.close_reason
        )
    except Exception as exc:  # noqa: BLE001 - the shutdown goes on whatever happens here
        message = f"The library was not told the dashboard closed: {exc}"
    if message:
        print(message, flush=True)
