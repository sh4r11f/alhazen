"""The terminal link's ``dashboard`` call: one request of a paired page, passed on to this
computer's dashboard and its answer handed back in lines the terminal window takes.

    dashboard(method, path, query, headers, json | body)

``method`` is GET or POST, ``path`` a path on the dashboard (its pages, its API and the
monitors it passes on), ``query`` text or an object, and of ``headers`` only ``Accept``,
``Content-Type`` and ``Range`` are passed on. The answer is ``{"status", "headers", "size",
"encoding", "body"}``: ``body`` is text, or base64 with ``encoding: "base64"``. Two other
answers are followed up with the same call:

- one too long for a line has ``chunks: {"id", "count", "sha256"}`` instead of a body:
  ``dashboard(id, chunk)`` gives each piece (0 to count - 1) in base64;
- one still at work after ``HOLD_S`` is ``{"pending": id}``: ``dashboard(id)`` waits again.

Every request is marked ``X-Alhazen-Remote: mana`` (remote_access.py says what the dashboard
does about it). The dashboard's page token is added here and taken out of every answer, so it
never leaves this computer. Standard library only.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from alhazen.cli.remote_access import REMOTE_HEADER, VIEW_ONLY_REASON, RemoteAccess, is_write

REQUEST_HEADERS = {"accept": "Accept", "content-type": "Content-Type", "range": "Range"}
# The dashboard's own limit on a request body.
BODY_MAX = 1024 * 1024
# The longest answer passed on; more of a longer file can be asked for with Range.
ANSWER_MAX = 64 * 1024 * 1024
# The most text sent as such, counted as JSON writes it (the window's limit is 1 MiB a line).
TEXT_MAX = 900_000
# One piece of an answer in chunks, before base64.
CHUNK = 600_000
# Answers whose chunks are still to be fetched: how long they are kept, and how much of them.
KEPT_S = 120.0
KEPT_MAX = 2 * ANSWER_MAX
# How long one call waits before it says ``pending`` (the page's own call ends at 35 s), and
# how long the dashboard may take in all.
HOLD_S = 20.0
WORK_TIMEOUT_S = 900.0
# What a paired page is shown in place of the dashboard's token.
TOKEN_SHOWN = b"remote"
# A session's own live monitor, in what the dashboard says of a run: its address opens nothing
# elsewhere, and its token stays here.
_MONITOR_TOKEN = re.compile(rb"(http://127\.0\.0\.1:\d+/\?token=)[A-Za-z0-9_\-]+")
_OWN_HEADERS = {"connection", "content-length", "date", "server", "set-cookie", "transfer-encoding"}
_TEXT_TYPES = {"application/json", "application/javascript", "image/svg+xml"}


class LinkError(Exception):
    """A call that cannot be answered; its text is the caller's error."""


def is_text(kind: str) -> bool:
    kind = kind.split(";")[0].strip().lower()
    return kind.startswith("text/") or kind in _TEXT_TYPES


def request_target(path: Any, query: Any) -> str:
    """The path and query of a request to the dashboard. The page's ``token`` parameter is
    left out: the real one goes as a header."""
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise LinkError("path is a path on the dashboard, starting with /")
    if "#" in path or any(ord(character) <= 32 or ord(character) == 127 for character in path):
        raise LinkError("path has a character a request cannot carry")
    path, _, inline = path.partition("?")
    pairs = urllib.parse.parse_qsl(inline, keep_blank_values=True)
    if isinstance(query, str):
        pairs += urllib.parse.parse_qsl(query.removeprefix("?"), keep_blank_values=True)
    elif isinstance(query, dict):
        pairs += [(str(name), str(value)) for name, value in query.items()]
    elif query is not None:
        raise LinkError("query is text or an object of names and values")
    pairs = [(name, value) for name, value in pairs if name != "token"]
    # What is already percent-encoded stays as it is.
    path = urllib.parse.quote(path, safe="/%:@!$&'()*+,;=~-._")
    return path + ("?" + urllib.parse.urlencode(pairs) if pairs else "")


class _Work:
    """One request to the dashboard on a thread of its own, so a later call can come back
    for its answer."""

    def __init__(self, ask: Callable[[], dict[str, Any]]) -> None:
        self.at = time.monotonic()
        self.finished = threading.Event()
        self._ask = ask
        self._answer: dict[str, Any] = {}
        self._error: Exception | None = None
        threading.Thread(target=self._run, name="link-request", daemon=True).start()

    def _run(self) -> None:
        try:
            self._answer = self._ask()
        except Exception as error:  # noqa: BLE001 - raised again where it is waited for
            self._error = error
        finally:
            self.finished.set()

    def result(self) -> dict[str, Any]:
        if self._error is not None:
            raise self._error
        return self._answer


class Forwarder:
    """Passes a paired page's requests on to the dashboard ``address`` finds (its origin and
    page token, or None while none runs)."""

    def __init__(
        self,
        address: Callable[[], tuple[str, str] | None],
        opener: Callable[..., Any],
        access: RemoteAccess,
        *,
        view_only: bool = False,
    ) -> None:
        self._address = address
        self._open = opener
        self._access = access
        # `alhazen machine link --link-view-only`: this link's own rule, on top of the
        # dashboard's.
        self.view_only = view_only
        self.hold_s = HOLD_S
        self._lock = threading.Lock()
        self._kept: dict[str, tuple[float, bytes, set[int]]] = {}
        self._working: dict[str, _Work] = {}

    def answer(self, args: Any) -> dict[str, Any]:
        if not isinstance(args, dict):
            raise LinkError("Say which request (method and path)")
        given = args.get("id")
        if given is None:
            request, token = self._request(args)
            return self._wait(
                secrets.token_urlsafe(12), _Work(lambda: self._passed_on(request, token))
            )
        if "chunk" in args:
            return self._chunk(str(given), args["chunk"])
        with self._lock:
            work = self._working.get(str(given))
        if work is None:
            raise LinkError("That request is no longer known")
        return self._wait(str(given), work)

    def _request(self, args: dict[str, Any]) -> tuple[urllib.request.Request, str]:
        method = str(args.get("method") or "GET").upper()
        if method not in ("GET", "POST"):
            raise LinkError("The dashboard answers GET and POST")
        target = request_target(args.get("path"), args.get("query"))
        headers = {}
        given = args.get("headers")
        for name, value in (given if isinstance(given, dict) else {}).items():
            allowed = REQUEST_HEADERS.get(str(name).lower())
            if allowed and isinstance(value, str) and value.isprintable() and value.isascii():
                headers[allowed] = value
        data = None
        if method == "POST":
            if "json" in args:
                data = json.dumps(args["json"]).encode()
                headers["Content-Type"] = "application/json"
            else:
                body = args.get("body")
                if body is not None and not isinstance(body, str):
                    raise LinkError("body is text; use json for a value")
                data = (body or "").encode()
            if len(data) > BODY_MAX:
                raise LinkError(f"The request is larger than {BODY_MAX} bytes, the most it can be")
            if self.view_only:
                self._refuse_change(target, data)
        found = self._address()
        if found is None:
            raise LinkError("The dashboard is not running")
        origin, token = found
        headers["X-Alhazen-Token"] = token
        headers[REMOTE_HEADER] = "mana"
        # A dashboard from before that header opens no chooser for a forwarded request.
        headers["Forwarded"] = "for=mana"
        request = urllib.request.Request(  # noqa: S310 - loopback http only (Dashboard.address)
            origin + target, data=data, headers=headers, method=method
        )
        return request, token

    def _refuse_change(self, target: str, data: bytes) -> None:
        body: Any = None
        with contextlib.suppress(ValueError):
            body = json.loads(data)
        body = body if isinstance(body, dict) else {}
        path = urllib.parse.unquote(target.partition("?")[0])
        if is_write(path, body):
            self._access.record("mana", path, body, 403)
            raise LinkError(VIEW_ONLY_REASON)

    def _passed_on(self, request: urllib.request.Request, token: str) -> dict[str, Any]:
        try:
            try:
                response = self._open(request, timeout=WORK_TIMEOUT_S)
            except urllib.error.HTTPError as refused:
                response = refused
            with response:
                status, headers = int(response.status), response.headers
                body = response.read(ANSWER_MAX + 1)
        except OSError as error:  # URLError and a timeout are OSErrors
            why = getattr(error, "reason", None) or error
            raise LinkError(f"The dashboard cannot be reached: {why}") from None
        if len(body) > ANSWER_MAX:
            raise LinkError(
                f"The answer is larger than {ANSWER_MAX // (1024 * 1024)} MiB, the most the link "
                "sends. Open it at the machine."
            )
        body = body.replace(token.encode(), TOKEN_SHOWN)
        if is_text(headers.get("Content-Type") or ""):
            body = _MONITOR_TOKEN.sub(lambda found: found[1] + TOKEN_SHOWN, body)
        answer: dict[str, Any] = {
            "status": status,
            "headers": {
                name.lower(): value
                for name, value in headers.items()
                if name.lower() not in _OWN_HEADERS
            },
            "size": len(body),
        }
        if len(body) <= TEXT_MAX and is_text(headers.get("Content-Type") or ""):
            with contextlib.suppress(UnicodeDecodeError):
                text = body.decode("utf-8")
                # Quotes and characters outside ASCII take more room in the line.
                if len(json.dumps(text)) <= TEXT_MAX:
                    return {**answer, "encoding": "text", "body": text}
        answer["encoding"] = "base64"
        if len(body) <= CHUNK:
            return {**answer, "body": base64.b64encode(body).decode("ascii")}
        return {**answer, "chunks": self._keep(body)}

    def _keep(self, body: bytes) -> dict[str, Any]:
        name, now = secrets.token_urlsafe(12), time.monotonic()
        with self._lock:
            for old in [key for key, kept in self._kept.items() if now - kept[0] > KEPT_S]:
                del self._kept[old]
            while self._kept and len(body) + sum(len(k[1]) for k in self._kept.values()) > KEPT_MAX:
                del self._kept[next(iter(self._kept))]
            self._kept[name] = (now, body, set())
        count = -(-len(body) // CHUNK)
        return {"id": name, "count": count, "sha256": hashlib.sha256(body).hexdigest()}

    def _chunk(self, name: str, number: Any) -> dict[str, Any]:
        with self._lock:
            kept = self._kept.get(name)
            if kept is None:
                raise LinkError("That answer is no longer kept; ask for it again")
            _at, body, sent = kept
            count = -(-len(body) // CHUNK)
            if not isinstance(number, int) or not 0 <= number < count:
                raise LinkError(f"chunk is a number from 0 to {count - 1}")
            sent.add(number)
            if len(sent) == count:
                del self._kept[name]
        piece = body[number * CHUNK : (number + 1) * CHUNK]
        return {
            "id": name,
            "chunk": number,
            "encoding": "base64",
            "body": base64.b64encode(piece).decode("ascii"),
        }

    def _wait(self, name: str, work: _Work) -> dict[str, Any]:
        if work.finished.wait(self.hold_s):
            with self._lock:
                self._working.pop(name, None)
            return work.result()
        now = time.monotonic()
        with self._lock:
            # Work whose page never came back for it is forgotten once it is done.
            for old, other in list(self._working.items()):
                if other.finished.is_set() and now - other.at > WORK_TIMEOUT_S:
                    del self._working[old]
            self._working[name] = work
        return {"pending": name}
