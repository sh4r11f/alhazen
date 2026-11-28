"""The dashboard's own copy of the live monitor page, for every run.

A session serves its live monitor (alhazen.live_monitor) with the alhazen its
project is pinned to, so a project on an older release shows that release's
page. The data behind the page has kept one HTTP interface since 3.9 (the
routes in ``GETS`` and ``POSTS``); only the state document grew. So the
dashboard serves the page of the alhazen *it* runs, in its framed layout, and
passes the page's requests on to the session's monitor server:

    GET  /api/runs/<id>/monitor-page                the page (``page``)
    GET  /api/runs/<id>/monitor/api/<channel>       ``get``
    POST /api/runs/<id>/monitor/api/<name>          ``post``

The page's token is the dashboard's; the monitor's own token never leaves this
process. What an older release's state lacks is filled in by ``adapt_state``.

Once the run has ended or its monitor no longer answers, every request is
answered 204 with ``X-Alhazen-Monitor: gone``: the page stops asking and says
so, with nothing for a browser to log as a failed request.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from contextlib import suppress
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from alhazen.live_monitor.runtime import page_html

# The monitor's interface, the same from 3.9.9 to this release.
GETS = frozenset({"state", "streams", "camera", "commands", "trial", "gaze", "trial_state"})
POSTS = frozenset({"command", "tracker", "stream"})
# The oldest release whose monitor has this interface. An older (or unreadable)
# one is framed as its own page instead.
ADAPTED_SINCE = (3, 9)
GONE = "X-Alhazen-Monitor"
# The monitor holds a state request up to 15 s while nothing changes (a session
# waiting at its instructions), and the other long polls up to 5 s; a timeout
# shorter than that would read a quiet session as one that has ended.
UPSTREAM_TIMEOUT_S = 30.0
# Response headers the page reads beside a body (a camera frame's size and
# time, a trial picture's number).
_PASSED = re.compile(r"^x-(frame|trial|gaze|state|camera)-", re.IGNORECASE)
# Section names an older release spells differently (live_monitor/spec.py).
_SECTIONS = {"Behaviour": "Behavior"}


def release(version: str | None) -> tuple[int, int] | None:
    match = re.match(r"(\d+)\.(\d+)", version or "")
    return (int(match[1]), int(match[2])) if match else None


def can_adapt(version: str | None) -> bool:
    found = release(version)
    return found is not None and found >= ADAPTED_SINCE


def _before_3_16(state: dict[str, Any]) -> None:
    """3.9 to 3.15: no ``calibration_routine`` (the page then offers no choice
    of routine, which that session could not act on), and "Behaviour"."""
    state.setdefault("calibration_routine", None)
    for panel in state.get("panels") or []:
        if isinstance(panel, dict) and panel.get("section") in _SECTIONS:
            panel["section"] = _SECTIONS[panel["section"]]


# One adapter per span of releases, newest first: each brings the state
# document of a release before its bound up to what this release's page reads.
# 3.16 and later need none. The requests the page sends are understood as
# they are by every release since ``ADAPTED_SINCE``.
ADAPTERS: tuple[tuple[tuple[int, int], Any], ...] = (((3, 16), _before_3_16),)


def adapt_state(state: dict[str, Any], version: str | None) -> dict[str, Any]:
    """A session's state document, as this release's page reads it."""
    found = release(version)
    if found is None:
        return state
    for before, adapter in ADAPTERS:
        if found < before:
            adapter(state)
    return state


_SAVED_STATE = re.compile(r"<script>const STATIC_STATE = (.*?);</script>", re.S)


def saved_state(html: str) -> dict[str, Any] | None:
    """The snapshot a saved monitor page carries: the session's last state, in
    this release's shape. None when it cannot be read.

    The file does not say which alhazen wrote it, so every adapter is applied:
    each only fills in or renames what an older state lacks.
    """
    found = _SAVED_STATE.search(html)
    if found is None:
        return None
    try:
        state = json.loads(found[1])
    except ValueError:
        return None
    if not isinstance(state, dict) or not isinstance(state.get("panels"), list):
        return None
    for _, adapter in ADAPTERS:
        adapter(state)
    return state


def saved_page(html: str) -> str | None:
    """This release's monitor page showing the snapshot a saved monitor page
    (``figures/live_monitor.html``) carries, so Live session can frame a
    finished run in the layout it frames a running one in, whatever alhazen
    wrote the file. None when the file's snapshot cannot be read; it is then
    framed as it is.
    """
    state = saved_state(html)
    return None if state is None else page_html(json.dumps(state))


class Gone(Exception):
    """The run has ended, or its monitor no longer answers."""


class MonitorProxy:
    def __init__(self, workspace: Any):
        self.workspace = workspace
        self.lock = threading.Lock()
        self.known: dict[str, tuple[float, str | None, str | None]] = {}

    def _target(self, run_id: str) -> tuple[str, str | None]:
        """The run's monitor URL and its project's alhazen, looked up at most
        once a second (the page asks many times a second)."""
        now = time.monotonic()
        with self.lock:
            kept = self.known.get(run_id)
        if kept is None or now - kept[0] > 1.0:
            detail = self.workspace.detail(run_id)
            active = detail.get("status") in ("running", "stopping")
            url = detail.get("monitor") if active else None
            version = None
            with suppress(ValueError, KeyError):
                version = self.workspace.project(detail.get("project")).get("alhazen_version")
            kept = (now, url, version)
            with self.lock:
                self.known[run_id] = kept
        if not kept[1]:
            raise Gone
        return kept[1], kept[2]

    def version(self, run_id: str) -> str | None:
        try:
            return self._target(run_id)[1]
        except Gone:
            return None

    def page(self, run_id: str) -> str:
        """This release's live monitor page, asking through this dashboard."""
        self.workspace.detail(run_id)  # an unknown run is refused
        base = json.dumps(f"/api/runs/{run_id}/monitor").replace("<", "\\u003c")
        ours = f"<script>const API_BASE = {base};</script>\n<script>const STATIC_STATE"
        return page_html("null").replace("<script>const STATIC_STATE", ours, 1)

    def _open(self, run_id: str, name: str, query: dict[str, str], body: bytes | None):
        url, version = self._target(run_id)
        parts = urlsplit(url)
        if parts.hostname != "127.0.0.1" or parts.scheme != "http":
            raise ValueError("The live monitor is read only on this computer's loopback")
        token = parse_qs(parts.query).get("token", [""])[0]
        target = f"http://127.0.0.1:{parts.port}/api/{name}"
        headers = {"X-Alhazen-Token": token}
        if body is None:
            target += "?" + urlencode({**query, "token": token})
        else:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(target, data=body, headers=headers)  # noqa: S310 - loopback http only
        try:
            return urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT_S), version  # noqa: S310
        except urllib.error.HTTPError as answer:
            return answer, version
        except OSError as gone:
            with self.lock:
                self.known.pop(run_id, None)
            raise Gone from gone

    def _answer(self, run_id: str, name: str, query: dict[str, str], body: bytes | None):
        answer, version = self._open(run_id, name, query, body)
        try:
            with answer:
                data = answer.read()
                status = answer.status
                kind = answer.headers.get("Content-Type") or "application/octet-stream"
                passed = {k: v for k, v in answer.headers.items() if _PASSED.match(k)}
        except OSError as gone:
            raise Gone from gone
        if name == "state" and status == 200:
            with suppress(ValueError, AttributeError):
                data = json.dumps(adapt_state(json.loads(data), version)).encode()
        return status, data, kind, passed

    def get(self, run_id: str, name: str, query: dict[str, str]):
        """(status, body, content type, headers) of one of the monitor's GETs."""
        if name not in GETS:
            raise FileNotFoundError("Not a live monitor channel")
        return self._answer(run_id, name, {k: v for k, v in query.items() if k != "token"}, None)

    def post(self, run_id: str, name: str, body: bytes):
        if name not in POSTS:
            raise FileNotFoundError("Not a live monitor request")
        return self._answer(run_id, name, {}, body)
