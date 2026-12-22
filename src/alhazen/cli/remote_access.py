"""What the dashboard does differently for a request that came through the terminal link.

The link (terminal_link.py) marks every request it passes on with ``X-Alhazen-Remote:
mana``: the person is at a remote page, not at this computer. For such a request the
dashboard

- opens nothing on this computer's screen (native_chooser.py refuses at once);
- refuses every change while this machine is view only from Mana (``RemoteAccess``);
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
