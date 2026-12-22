"""What the dashboard does differently for a request that came through the terminal link.

The link (terminal_link.py) marks every request it passes on with ``X-Alhazen-Remote:
mana``: the person is at a remote page, not at this computer. For such a request the
dashboard

- opens nothing on this computer's screen (native_chooser.py refuses at once);
- refuses every change while this machine is view only from Mana (``RemoteAccess``);
- shows and acts on only the experiments that are in the connected library, and adds
  none (``LibraryOnly``): they are added from the library, on the platform. A session of
  another experiment can be watched while it runs, and not controlled;
- keeps the library connection as it is;
- writes one line for every change asked for, on its console and in
  ``remote_writes.jsonl`` in its state folder, naming where it came from.

A machine is made view only on the machine itself, by any of: ``alhazen dashboard
--link-view-only``, ``ALHAZEN_DASHBOARD_LINK=view-only``, or ``{"view_only": true}`` in
``link.json`` in the dashboard's state folder, which is read again for every request and
holds however the dashboard was started. No request can change any of the three.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

REMOTE_HEADER = "X-Alhazen-Remote"
LINK_ENV = "ALHAZEN_DASHBOARD_LINK"
SETTINGS_FILE = "link.json"
RECORD_FILE = "remote_writes.jsonl"
VIEW_ONLY_REASON = (
    "This machine is view only from Mana. Make this change at the machine, or allow control there."
)
# Why Browse… is off for a remote page: the chooser would open on this computer's screen.
NO_BROWSE = "Browse opens on the rig's own screen, so it is off from Mana. Type or paste the path."
ADD_FROM_LIBRARY = "Add experiments from your library on the platform."
NOT_IN_LIBRARY = (
    "This experiment is not in your library on the platform, so it cannot be used from Mana. "
    "Use it at the machine."
)
WATCH_ONLY = (
    "This experiment is not in your library on the platform, so it can be watched from Mana "
    "but not controlled. Use the machine to control it."
)
LIBRARY_AT_MACHINE = "Change the library connection at the machine."
NO_LIBRARY = (
    "This machine is not connected to your library on the platform, so no experiments are shown."
)
# What a remote page is told of a running session it can only watch: what Watch live shows.
_WATCHED = ("id", "name", "task", "mode", "started", "finished", "status")
_VIEW_ONLY_VALUES = {"view-only", "view_only", "viewonly", "view"}
# POSTs that change nothing: checks, previews and estimates the pages ask for as they draw.
_READING_POSTS = frozenset(
    {
        "/api/parameters",
        "/api/rig-settings",
        "/api/machine-rigs/check",
        "/api/estimate",
        "/api/account/refresh",
        "/api/manage/csv-preview",
        "/api/manage/rig-check",
        # Answered without opening anything for a remote request.
        "/api/manage/choose-path",
    }
)
# The same for the POSTs that read or write by their "action".
_READING_ACTIONS = {
    "/api/task-settings": frozenset({"defaults", "use"}),
    "/api/calibration-settings": frozenset({"use"}),
}
# What of a request's body its record names: which command, run or action; never the values.
_NAMED = ("name", "action", "id", "run", "stream", "on")


class Headers(Protocol):
    def get(self, name: str, /) -> str | None: ...


def remote_source(headers: Headers | None) -> str:
    """Where a request came from: ``"mana"``, or ``""`` for one made on this computer."""
    if headers is None:
        return ""
    said = headers.get(REMOTE_HEADER)
    if said is None:
        return ""
    # Marked at all means remote, whatever the mark says.
    return "mana" if said.strip().lower() in ("", "mana") else "a remote page"


def source_label(source: str) -> str:
    return "Mana" if source == "mana" else source


def is_write(path: str, body: Mapping[str, Any]) -> bool:
    """Whether a POST changes something on this machine."""
    if path in _READING_POSTS:
        return False
    actions = _READING_ACTIONS.get(path)
    return actions is None or body.get("action") not in actions


def view_only_env(environ: Mapping[str, str] | None = None) -> bool:
    value = (os.environ if environ is None else environ).get(LINK_ENV, "")
    return value.strip().lower() in _VIEW_ONLY_VALUES


class RemoteAccess:
    """One dashboard's rule for remote changes, and its record of them."""

    def __init__(self, directory: Path, *, view_only: bool = False) -> None:
        self.directory = Path(directory)
        self.forced = view_only or view_only_env()
        self._lock = threading.Lock()

    def view_only(self) -> bool:
        if self.forced:
            return True
        try:
            text = (self.directory / SETTINGS_FILE).read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return False
        except (OSError, UnicodeDecodeError):
            return True
        # A file somebody wrote to restrict this machine and that cannot be read restricts it.
        try:
            settings = json.loads(text)
        except ValueError:
            return True
        if not isinstance(settings, dict):
            return True
        return settings.get("view_only", False) is not False

    def record(self, source: str, path: str, body: Mapping[str, Any], status: int) -> None:
        """One change asked for from a remote page: on the console, and in the state folder."""
        named = {
            key: value if isinstance(value, bool) else str(value)[:80]
            for key, value in ((key, body.get(key)) for key in _NAMED)
            if isinstance(value, (str, bool, int))
        }
        entry = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "from": source_label(source),
            "path": path[:300],
            "status": status,
            "done": 200 <= status < 300,
            **({"asked": named} if named else {}),
        }
        outcome = "done" if entry["done"] else f"refused ({status})"
        details = "".join(f" {key}={value}" for key, value in named.items())
        # ASCII: a Windows console in a legacy code page cannot print every name. Escaped: what
        # the caller named cannot start a line of its own or steer the console.
        line = f"From {entry['from']}: {entry['path']}{details}: {outcome}"
        with self._lock:
            print(line.encode("unicode_escape").decode("ascii"), flush=True)
            try:
                with (self.directory / RECORD_FILE).open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry) + "\n")
            except OSError as error:
                print(f"The record of remote changes could not be written: {error}", flush=True)


class LibraryOnly:
    """What a remote page gets of this machine's experiments: those in the connected library.

    ``check_read`` and ``check_write`` raise PermissionError, with the reason, for a request
    about any other registered experiment or one of its runs, and for every way to add one;
    ``filtered`` takes the others out of an answer that lists several.

    The session running now is the exception: whatever its experiment, its monitor is read
    (Watch live). When the experiment is not in the library, every write to it is refused
    with ``WATCH_ONLY``, which is also how its entry in the state is marked."""

    def __init__(self, workspace: Any, library: Any) -> None:
        self.workspace = workspace
        self.library = library

    def allowed(self) -> set[str]:
        ids: set[str] = self.library.remote_view()["projects"]
        return ids

    def _project(self, project_id: Any) -> None:
        # An id that names nothing is answered as it always is.
        known = any(p["id"] == project_id for p in list(self.workspace.projects))
        if known and project_id not in self.allowed():
            raise PermissionError(NOT_IN_LIBRARY)

    def _run(self, run_id: Any, *, watching: bool = False) -> None:
        run = self.workspace.runs.get(run_id) if isinstance(run_id, str) else None
        if run is None or run["project"] in self.allowed():
            return
        if run_id != self.workspace.active:
            raise PermissionError(NOT_IN_LIBRARY)
        if not watching:
            raise PermissionError(WATCH_ONLY)

    def _run_in(self, path: str, *, reading: bool = False) -> None:
        for prefix in ("/api/runs/", "/media/"):
            if path.startswith(prefix):
                run_id, _, part = path.removeprefix(prefix).partition("/")
                watching = prefix == "/api/runs/" and (
                    part in ("", "live", "monitor", "monitor-page")
                    or part.startswith("monitor/api/")
                )
                self._run(run_id, watching=reading and watching)

    @staticmethod
    def _watched(run: Mapping[str, Any]) -> dict[str, Any]:
        return {**{name: run.get(name) for name in _WATCHED}, "watch_only": WATCH_ONLY}

    def check_read(self, path: str, query: Mapping[str, list[str]]) -> None:
        if path == "/api/manage/folder":
            raise PermissionError(ADD_FROM_LIBRARY)
        self._project(query.get("project", [""])[0])
        self._run_in(path, reading=True)

    def check_write(self, path: str, body: Mapping[str, Any], uploading: Any = None) -> None:
        """``uploading``: the experiment whose sessions are being uploaded now, if any."""
        if path in ("/api/projects", "/api/manage/register") and not body.get("project"):
            raise PermissionError(ADD_FROM_LIBRARY)
        if path == "/api/library/download" and not self.library.registered(body.get("id")):
            raise PermissionError(ADD_FROM_LIBRARY)
        if path in ("/api/library/connect", "/api/library/disconnect"):
            raise PermissionError(LIBRARY_AT_MACHINE)
        self._project(body.get("project"))
        self._run_in(path)
        if path == "/api/projects/remove":
            self._project(body.get("id"))
        elif path == "/api/stop":
            self._run(body.get("id"))
        elif path == "/api/measure/answer":
            self._run(body.get("run"))
        elif path == "/api/machine-rigs/create":
            self._project(str(body.get("template") or "").partition(":")[0])
        elif path == "/api/upload/cancel":
            self._project(uploading)

    def filtered(self, path: str, answer: dict[str, Any]) -> dict[str, Any]:
        """The answer to a GET of ``path``, without the experiments not in the library."""
        if path == "/api/state":
            view = self.library.remote_view()
            ids = view["projects"]
            active = answer["active"]
            runs = [
                r if r["project"] in ids else self._watched(r)
                for r in answer["runs"]
                if r["project"] in ids or r["id"] == active
            ]
            return {
                **answer,
                "projects": [p for p in answer["projects"] if p["id"] in ids],
                "runs": runs,
                "remote": {
                    **answer["remote"],
                    "add": ADD_FROM_LIBRARY,
                    "library_change": LIBRARY_AT_MACHINE,
                    "library": NO_LIBRARY if not view["connected"] else view["problem"],
                },
            }
        if path.startswith("/api/runs/"):
            if answer.get("project") in self.allowed():
                return answer
            return {**self._watched(answer), "monitor": bool(answer.get("monitor"))}
        if path == "/api/manage/overview":
            ids = self.allowed()
            return {**answer, "projects": [p for p in answer["projects"] if p["id"] in ids]}
        if path == "/api/machine-rigs/templates":
            ids = self.allowed()
            kept = [t for t in answer["templates"] if t.get("project") in (None, *ids)]
            suggested = answer["suggested"]
            return {
                **answer,
                "templates": kept,
                "suggested": suggested if any(t["id"] == suggested for t in kept) else None,
            }
        if path == "/api/library":
            ids = self.allowed()
            parts = {name: answer[name] for name in ("local", "uploads") if name in answer}
            return {
                **answer,
                **{name: {k: v for k, v in x.items() if k in ids} for name, x in parts.items()},
            }
        if path == "/api/upload/job":
            job = answer["job"]
            return answer if job is None or job["project"] in self.allowed() else {"job": None}
        return answer
