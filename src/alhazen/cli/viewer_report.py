"""What a launch without trials is doing, read from its console.

Demo, Record movies and an experiment's own script run no trials, so the live
monitor has nothing to say about them and the Run page used to wait for a
first trial that never came. What such a launch does say, it says on its
console: the demo prints its key table, the display it is showing each time
that changes, and every screenshot it writes; a movie run prints its clips.
This reads those lines back, so the page can show them where the trial view
would be.
"""

from __future__ import annotations

import re
from typing import Any

# The modes that run trials (and Measure rig, which has its own cards): every
# other launch gets a viewer report.
TRIAL_MODES = frozenset({"run", "test", "simulate", "training", "measure"})

# The line the demo prints when a display comes up (alhazen.modes.demo), and
# the one every mode prints for a file it wrote.
SHOWING = re.compile(r"^showing: (?P<name>.+?)(?: \((?P<index>\d+) of (?P<count>\d+)\))?$")
WRITTEN = re.compile(r"^written: (?P<path>.+)$")
# A row of the demo's key table: a key, three or more spaces, what it does.
KEY_ROW = re.compile(r"^(?P<key>\S(?:.*?\S)?)\s{3,}(?P<does>\S.*)$")
# A clip a movie run lists: two spaces, the file, its length.
CLIP = re.compile(r"^  (?P<path>\S.*?)\s+\((?P<seconds>[\d.]+) s\)$")
# How a launch says it was stopped (alhazen.cli.main.STOPPED_*).
STOPPED = re.compile(r"^Stopped (from the dashboard|from the keyboard)\b")


def _key_table(lines: list[str]) -> list[dict[str, str]]:
    """The block of key rows that holds the quit key: the demo's table."""
    for at, line in enumerate(lines):
        row = KEY_ROW.match(line)
        if row is None or row["does"] != "quit":
            continue
        start = at
        while start > 0 and KEY_ROW.match(lines[start - 1]):
            start -= 1
        return [
            {"key": m["key"], "does": m["does"]}
            for m in (KEY_ROW.match(text) for text in lines[start : at + 1])
            if m is not None
        ]
    return []


def viewer_report(mode: str | None, console: str) -> dict[str, Any] | None:
    """What a launch without trials reports; None for one that runs trials."""
    if mode in TRIAL_MODES:
        return None
    lines = [line.rstrip() for line in console.splitlines()]
    showing = None
    for line in lines:
        hit = SHOWING.match(line)
        if hit is not None:
            showing = {
                "name": hit["name"],
                "index": int(hit["index"]) if hit["index"] else None,
                "count": int(hit["count"]) if hit["count"] else None,
            }
    kind = mode if mode in ("demo", "movie") else "script"
    return {
        "kind": kind,
        # None when the demo's alhazen predates the line: the page then says
        # the display is not reported, rather than showing a stale name.
        "showing": showing if kind == "demo" else None,
        "keys": _key_table(lines) if kind == "demo" else [],
        "written": [m["path"] for m in (WRITTEN.match(line) for line in lines) if m],
        "clips": [
            {"path": m["path"], "seconds": float(m["seconds"])}
            for m in (CLIP.match(line) for line in lines)
            if m
        ]
        if kind == "movie"
        else [],
    }
