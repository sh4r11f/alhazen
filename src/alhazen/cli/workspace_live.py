"""Live session and the rail's system facts, for the dashboard
(alhazen.cli.dashboard; the page side is assets/workspace_live.js).

Two reads, both of things that already exist:

* ``system_info`` — what the rail and the Rig check say of this machine: the
  alhazen the dashboard runs, the machine's name (as the Rigs page names it)
  and the free space where the open experiment writes its data.
* ``LiveReports`` — what a running session's own live monitor reports, read
  from that monitor's loopback server (the URL with its token the session
  prints to its console, which the dashboard already relays as
  ``run["monitor"]``) and reduced to what the Live session page draws: the
  trial count, the outcomes, the experiment's own panels (performance,
  reaction time, its grouped means), and the last trial's events with their
  times. The monitor closes with the session, so the last answer is kept
  beside the run (``runs/<id>/live.json``) and served, marked ``stale``, once
  the monitor is gone: the page shows the last run when none is running.

Nothing here is computed from a guess: a value the monitor does not report is
left out (None, or an empty list), and the page leaves its element out too.
"""

from __future__ import annotations

import contextlib
import json
import platform
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from alhazen import __version__

# The monitor URL a session prints (cli/main.py "live monitor: <url>"); the
# same pattern Workspace.detail relays as run["monitor"].
MONITOR_URL = re.compile(r"http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9_-]+")
# How long one read of the monitor may take before the page is answered with
# the last one kept: the page polls every 1.5 s.
MONITOR_TIMEOUT_S = 1.5
# The kept copy beside the run.
KEPT = "live.json"
# How many of the last trial's events the phase strip shows.
PHASE_EVENTS = 8


def system_info(workspace: Any, project_id: str | None) -> dict[str, Any]:
    """GET /api/system: the dashboard's alhazen, this machine's name, host name and the
    free space under the open experiment's folder (None when it cannot be
    read, with the reason)."""
    machine = None
    sync = getattr(workspace, "rig_sync", None)
    try:
        if sync is not None:
            machine = sync.name() or None
        else:
            chosen = workspace.machine.machine_name()
            machine = chosen["value"] if chosen else None
    except (OSError, ValueError, KeyError, TypeError):
        machine = None
    disk = None
    disk_error = None
    if project_id:
        try:
            folder = Path(workspace.project(project_id)["path"])
            usage = shutil.disk_usage(folder)
            disk = {"path": str(folder), "free": usage.free, "total": usage.total}
        except (OSError, ValueError, KeyError) as exc:
            disk_error = str(exc)
    return {
        "alhazen": __version__,
        "machine": machine,
        "hostname": platform.node(),
        "disk": disk,
        "disk_error": disk_error,
    }


def monitor_url(console_tail: str) -> str | None:
    """The live monitor's URL in a session's console, the last one printed."""
    urls = MONITOR_URL.findall(console_tail or "")
    return urls[-1] if urls else None


def read_monitor_state(url: str, timeout: float = MONITOR_TIMEOUT_S) -> dict[str, Any]:
    """The monitor's whole state (its GET /api/state), at once.

    ``revision=-1`` asks for the state as it is, without waiting for the next
    change (the monitor's long poll waits only while its revision is not
    above the one given). Raises OSError (URLError) when the monitor is gone.
    """
    parts = urlsplit(url)
    if parts.hostname != "127.0.0.1" or parts.scheme != "http":
        raise ValueError("The live monitor is read only on this computer's loopback")
    token = parse_qs(parts.query).get("token", [""])[0]
    query = f"token={token}&revision=-1"
    with urllib.request.urlopen(  # noqa: S310 - loopback http only, checked above
        f"http://127.0.0.1:{parts.port}/api/state?{query}", timeout=timeout
    ) as answer:
        return json.loads(answer.read().decode("utf-8"))


def _monitor_get(url: str, channel: str, after: int) -> tuple[Any, dict[str, str]] | None:
    """One of the monitor's numbered channels, without waiting: what came
    after ``after``, or None when nothing did (its 204)."""
    parts = urlsplit(url)
    if parts.hostname != "127.0.0.1" or parts.scheme != "http":
        raise ValueError("The live monitor is read only on this computer's loopback")
    token = parse_qs(parts.query).get("token", [""])[0]
    query = f"token={token}&after={int(after)}&wait_ms=0"
    with urllib.request.urlopen(  # noqa: S310 - loopback http only, checked above
        f"http://127.0.0.1:{parts.port}/api/{channel}?{query}", timeout=MONITOR_TIMEOUT_S
    ) as answer:
        if answer.status == 204:
            return None
        return json.loads(answer.read().decode("utf-8")), dict(answer.headers.items())


def read_monitor_feed(url: str, trial: int = 0, gaze: int = 0, state: int = 0) -> dict[str, Any]:
    """What the Live session page draws between two reports: the running
    trial's picture, its gaze samples and its phase, each only when newer
    than the number the page already holds, and the stream switches.

    The page cannot ask the monitor itself (another origin, and its token is
    not the page's), so the dashboard asks for it. Raises OSError when the
    monitor is gone.
    """
    feed: dict[str, Any] = {"trial": None, "gaze": None, "trial_state": None, "streams": None}
    view = _monitor_get(url, "trial", trial)
    if view is not None:
        payload, headers = view
        seq = next((v for k, v in headers.items() if k.lower() == "x-trial-seq"), None)
        feed["trial"] = {"seq": int(seq) if seq and seq.isdigit() else trial + 1, "view": payload}
    samples = _monitor_get(url, "gaze", gaze)
    if samples is not None:
        feed["gaze"] = samples[0]
    phase = _monitor_get(url, "trial_state", state)
    if phase is not None:
        feed["trial_state"] = phase[0]
    streams = _monitor_get(url, "streams", 0)
    if streams is not None:
        feed["streams"] = streams[0]
    return feed


def _panel(state: dict[str, Any], kind: str) -> dict[str, Any] | None:
    for panel in state.get("panels") or []:
        if isinstance(panel, dict) and panel.get("kind") == kind:
            return panel
    return None


def _outcomes(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The outcomes as the monitor counts them (its Outcomes panel), else
    counted from its trials' ``outcome``; [] when it reports neither."""
    panel = _panel(state, "outcomes")
    data = (panel or {}).get("data") or {}
    if data.get("form") == "bars" and isinstance(data.get("items"), list):
        return [
            {
                "label": str(item.get("label")),
                "name": str(item.get("display_label") or item.get("label")),
                "count": int(item.get("value") or 0),
            }
            for item in data["items"]
            if isinstance(item, dict)
        ]
    counts: dict[str, int] = {}
    for trial in state.get("trials") or []:
        outcome = trial.get("outcome") if isinstance(trial, dict) else None
        if outcome:
            counts[str(outcome)] = counts.get(str(outcome), 0) + 1
    return [
        {"label": k, "name": k.replace("_", " ").capitalize(), "count": v}
        for k, v in counts.items()
    ]


def _success(state: dict[str, Any]) -> dict[str, int] | None:
    """Trials the session counted a success, of those completed; None when its
    trials say nothing of success."""
    trials = [t for t in state.get("trials") or [] if isinstance(t, dict)]
    judged = [t for t in trials if isinstance(t.get("success"), bool)]
    if not judged:
        return None
    return {"success": sum(1 for t in judged if t["success"]), "of": len(judged)}


def _histogram(state: dict[str, Any]) -> dict[str, Any] | None:
    panel = _panel(state, "histogram")
    if panel is None:
        return None
    data = panel.get("data") or {}
    if data.get("form") != "histogram" or data.get("median") is None:
        return None
    return {
        "title": panel.get("title"),
        "median": float(data["median"]),
        "x_label": data.get("x_label"),
        "bins": [
            {"x0": b.get("x0"), "x1": b.get("x1"), "count": b.get("count")}
            for b in data.get("bins") or []
            if isinstance(b, dict)
        ],
    }


def _grouped(state: dict[str, Any]) -> dict[str, Any] | None:
    """The experiment's first grouped-mean panel (its bias by condition, say):
    each group's mean, interval and n, as the monitor computed them."""
    panel = _panel(state, "grouped_mean")
    if panel is None:
        return None
    groups = (panel.get("data") or {}).get("groups")
    if not isinstance(groups, list) or not groups:
        return None
    return {
        "title": panel.get("title"),
        "y_label": panel.get("y_label"),
        "groups": [
            {
                "label": str(g.get("display_label") or g.get("label")),
                "series": str(g.get("display_series") or g.get("series") or ""),
                "mean": g.get("mean"),
                "low": g.get("low"),
                "high": g.get("high"),
                "n": g.get("n"),
            }
            for g in groups
            if isinstance(g, dict)
        ],
    }


def _last_trial(state: dict[str, Any]) -> dict[str, Any] | None:
    """The newest trial's events in order, each with its time from the
    trial's first event (ms), and its outcome once it has one."""
    events = [e for e in state.get("events") or [] if isinstance(e, dict)]
    indices: list[int] = [i for i in (e.get("trial_index") for e in events) if isinstance(i, int)]
    if not indices:
        return None
    index = max(indices)
    mine = [e for e in events if e.get("trial_index") == index and e.get("event")]
    if not mine:
        return None
    start = mine[0].get("t")
    shown = []
    for event in mine[-PHASE_EVENTS:]:
        t = event.get("t")
        ms = (
            round((t - start) * 1000)
            if isinstance(t, (int, float)) and isinstance(start, (int, float))
            else None
        )
        shown.append({"event": str(event["event"]), "ms": ms})
    outcome = None
    for trial in state.get("trials") or []:
        if isinstance(trial, dict) and trial.get("trial_index") == index:
            outcome = trial.get("outcome")
    return {"index": index, "events": shown, "outcome": outcome}


def _completed(state: dict[str, Any]) -> int | None:
    """Trials the session counted as completed. The rest were ended early (a
    fixation break, an abort) and are served again, so its trial count runs
    past the number planned. None when the state does not carry every trial
    or a trial does not say."""
    trials = state.get("trials") or []
    if len(trials) != state.get("n_trials"):
        return None
    if not all(isinstance(t, dict) and isinstance(t.get("completed"), bool) for t in trials):
        return None
    return sum(1 for t in trials if t["completed"])


def summarize(state: dict[str, Any]) -> dict[str, Any]:
    """What the Live session page draws of one monitor state."""
    rewards = _panel(state, "rewards")
    reward_stats = ((rewards or {}).get("data") or {}).get("stats") or []
    controls = state.get("controls") or {}
    frame_drops = state.get("frame_drops")
    return {
        "status": state.get("status"),
        "identity": state.get("identity") or {},
        "trials": state.get("n_trials"),
        "completed": _completed(state),
        "outcomes": _outcomes(state),
        "success": _success(state),
        "frame_drops": frame_drops if type(frame_drops) is int and frame_drops >= 0 else None,
        "rt": _histogram(state),
        "conditions": _grouped(state),
        "last_trial": _last_trial(state),
        "reward": next(
            (
                s.get("value")
                for s in reward_stats
                if isinstance(s, dict) and str(s.get("label", "")).lower() == "total"
            ),
            None,
        ),
        "has_eye_tracker": state.get("has_eye_tracker"),
        # The session's own summary of its devices (devices/device_status.py);
        # None from a session that sends none.
        "devices": state.get("devices") if isinstance(state.get("devices"), list) else None,
        "controls": list(controls.get("available") or []),
        "updated_at": state.get("updated_at"),
    }


class LiveReports:
    """The Live session page's reports, one run at a time (GET
    /api/runs/<id>/live): read from the session's monitor while it is up,
    else the last one kept beside the run."""

    def __init__(self, workspace: Any):
        self.workspace = workspace
        self.lock = threading.Lock()

    def report(self, run_id: str) -> dict[str, Any]:
        detail = self.workspace.detail(run_id)
        kept_path = self.workspace.directory / "runs" / run_id / KEPT
        active = detail.get("status") in ("running", "stopping")
        url = detail.get("monitor") if active else None
        problem = None
        if url:
            try:
                summary = summarize(read_monitor_state(url))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                problem = str(exc)
            else:
                answer = {"available": True, "stale": False, "at": time.time(), **summary}
                # Kept for when the monitor is gone; a folder that cannot take it
                # costs only that.
                with self.lock, contextlib.suppress(OSError):
                    kept_path.write_text(json.dumps(answer), encoding="utf-8")
                return answer
        try:
            kept = json.loads(kept_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kept = None
        if isinstance(kept, dict):
            return {**kept, "available": True, "stale": True, "problem": problem}
        return {"available": False, "stale": False, "problem": problem}

    def feed(self, run_id: str, trial: int = 0, gaze: int = 0, state: int = 0) -> dict[str, Any]:
        """The running trial of one run (GET /api/runs/<id>/monitor): see
        read_monitor_feed. ``available`` is False once the monitor is gone."""
        detail = self.workspace.detail(run_id)
        url = detail.get("monitor") if detail.get("status") in ("running", "stopping") else None
        if not url:
            return {"available": False, "problem": None}
        try:
            return {"available": True, **read_monitor_feed(url, trial, gaze, state)}
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return {"available": False, "problem": str(exc)}
