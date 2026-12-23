"""Live session's reports and the rail's facts (alhazen.cli.workspace_live).

The monitor a session runs is stood in for by a small loopback server that
answers GET /api/state the way the real one does (live_monitor.runtime); the
dashboard reads it, reduces it to what the Live session page draws, keeps the
last answer beside the run and serves that once the monitor is gone.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import alhazen
from alhazen.cli import workspace_live as live

STATE = {
    "revision": 7,
    "status": "running",
    "identity": {"subject": "S01", "session": 3, "run": 1, "task_name": "demo"},
    "n_trials": 3,
    "n_events": 7,
    "trials": [
        {"trial_index": 1, "outcome": "CORRECT", "success": True, "completed": True},
        {"trial_index": 2, "outcome": "FIX_BREAK", "completed": False},
        {"trial_index": 3, "outcome": "CORRECT", "success": True, "completed": True},
    ],
    "events": [
        {"trial_index": 2, "event": "TRIAL_START", "t": 1.0},
        {"trial_index": 3, "event": "TRIAL_START", "t": 2.0},
        {"trial_index": 3, "event": "FIX_ON", "t": 2.0004},
        {"trial_index": 3, "event": "STIM_ON", "t": 2.5},
        {"trial_index": 3, "event": "SACCADE_ONSET", "t": 2.8125},
    ],
    "panels": [
        {
            "kind": "outcomes",
            "data": {
                "form": "bars",
                "items": [
                    {"label": "CORRECT", "value": 2, "display_label": "Correct"},
                    {"label": "FIX_BREAK", "value": 1, "display_label": "Fix break"},
                ],
            },
        },
        {
            "kind": "histogram",
            "title": "Reaction time",
            "data": {
                "form": "histogram",
                "median": 268.5,
                "x_label": "RT (ms)",
                "bins": [{"x0": 250.0, "x1": 275.0, "count": 2}],
            },
        },
        {
            "kind": "grouped_mean",
            "title": "Bias by coherence",
            "y_label": "Bias (°)",
            "data": {
                "form": "dots",
                "groups": [
                    {
                        "label": "0.1",
                        "display_label": "0.1",
                        "series": "1",
                        "display_series": "Up",
                        "mean": 0.2,
                        "low": -0.1,
                        "high": 0.5,
                        "n": 2,
                    },
                ],
            },
        },
        {"kind": "rewards", "data": {"stats": [{"label": "total", "value": "0.60 s"}]}},
    ],
    "controls": {"available": ["skip_trial", "quit"]},
    "has_eye_tracker": True,
    "updated_at": 123.0,
}


class TestSummarize:
    def test_what_the_live_page_draws_of_a_monitor_state(self):
        summary = live.summarize(STATE)
        assert summary["trials"] == 3
        assert summary["outcomes"] == [
            {"label": "CORRECT", "name": "Correct", "count": 2},
            {"label": "FIX_BREAK", "name": "Fix break", "count": 1},
        ]
        assert summary["success"] == {"success": 2, "of": 2}
        assert summary["rt"]["median"] == 268.5 and summary["rt"]["x_label"] == "RT (ms)"
        group = summary["conditions"]["groups"][0]
        assert (group["label"], group["series"], group["n"]) == ("0.1", "Up", 2)
        # The newest trial's events, timed from its first, in ms.
        assert summary["last_trial"] == {
            "index": 3,
            "outcome": "CORRECT",
            "events": [
                {"event": "TRIAL_START", "ms": 0},
                {"event": "FIX_ON", "ms": 0},
                {"event": "STIM_ON", "ms": 500},
                {"event": "SACCADE_ONSET", "ms": 812},
            ],
        }
        assert summary["reward"] == "0.60 s"
        assert summary["controls"] == ["skip_trial", "quit"]

    def test_trials_ended_early_are_not_counted_as_done(self):
        """A fixation break is served again: three trials run, two done."""
        summary = live.summarize(STATE)
        assert (summary["trials"], summary["completed"]) == (3, 2)

    def test_done_is_not_guessed_from_a_part_of_the_trials(self):
        """The state carries only its latest trials once a session is long
        (live_monitor.max_rows), and an older trial may not say."""
        capped = {**STATE, "n_trials": 1200}
        assert live.summarize(capped)["completed"] is None
        unsaid = {**STATE, "trials": [{"trial_index": i, "outcome": "X"} for i in (1, 2, 3)]}
        assert live.summarize(unsaid)["completed"] is None

    def test_what_a_state_does_not_report_is_left_out(self):
        """No panels: the outcomes are counted from the trials; nothing else
        is made up."""
        bare = {
            "status": "running",
            "n_trials": 1,
            "trials": [{"trial_index": 1, "outcome": "NO_SACCADE"}],
            "events": [],
        }
        summary = live.summarize(bare)
        assert summary["outcomes"] == [{"label": "NO_SACCADE", "name": "No saccade", "count": 1}]
        assert summary["success"] is None
        assert summary["rt"] is None and summary["conditions"] is None
        assert summary["last_trial"] is None and summary["reward"] is None


def test_the_monitor_url_is_the_last_one_printed():
    tail = (
        "live monitor: http://127.0.0.1:1/?token=old\n"
        "live monitor: http://127.0.0.1:45678/?token=abc_DEF-1\n"
    )
    assert live.monitor_url(tail) == "http://127.0.0.1:45678/?token=abc_DEF-1"
    assert live.monitor_url("") is None


def test_only_this_computers_loopback_is_read():
    with pytest.raises(ValueError, match="loopback"):
        live.read_monitor_state("http://example.com:80/?token=x")


@pytest.fixture
def monitor():
    """A stand-in live monitor: GET /api/state with the right token and
    revision=-1 answers STATE; anything else is refused."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.path)
            if self.path != "/api/state?token=secret&revision=-1":
                self.send_response(403)
                self.end_headers()
                return
            body = json.dumps(STATE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/?token=secret", seen
    server.shutdown()
    server.server_close()


class FakeWorkspace:
    """What LiveReports reads of the workspace: a run's detail and its folder."""

    def __init__(self, directory: Path, detail: dict):
        self.directory = directory
        self._detail = detail
        (directory / "runs" / detail["id"]).mkdir(parents=True)

    def detail(self, key):
        if key != self._detail["id"]:
            raise ValueError("Unknown run")
        return self._detail


class TestLiveReports:
    def test_a_running_session_is_read_from_its_monitor_and_kept(self, tmp_path, monitor):
        url, seen = monitor
        workspace = FakeWorkspace(tmp_path, {"id": "r1", "status": "running", "monitor": url})
        answer = live.LiveReports(workspace).report("r1")
        assert answer["available"] and not answer["stale"] and answer["trials"] == 3
        assert seen == ["/api/state?token=secret&revision=-1"]
        kept = json.loads((tmp_path / "runs" / "r1" / live.KEPT).read_text(encoding="utf-8"))
        assert kept["outcomes"] == answer["outcomes"]

    def test_once_the_session_ended_the_kept_report_is_served_marked_stale(self, tmp_path, monitor):
        url, seen = monitor
        workspace = FakeWorkspace(tmp_path, {"id": "r1", "status": "running", "monitor": url})
        reports = live.LiveReports(workspace)
        reports.report("r1")
        workspace._detail = {"id": "r1", "status": "completed", "monitor": url}
        answer = reports.report("r1")
        assert answer["available"] and answer["stale"] and answer["trials"] == 3
        assert len(seen) == 1  # the ended session's monitor is not asked again

    def test_a_monitor_that_does_not_answer_falls_back_to_nothing_made_up(self, tmp_path):
        workspace = FakeWorkspace(
            tmp_path, {"id": "r1", "status": "running", "monitor": "http://127.0.0.1:9/?token=x"}
        )
        answer = live.LiveReports(workspace).report("r1")
        assert answer["available"] is False and answer["problem"]

    def test_a_run_without_a_monitor_has_nothing_to_report(self, tmp_path):
        workspace = FakeWorkspace(tmp_path, {"id": "r1", "status": "completed", "monitor": None})
        assert live.LiveReports(workspace).report("r1") == {
            "available": False,
            "stale": False,
            "problem": None,
        }


class TestSystemInfo:
    def test_the_dashboards_alhazen_the_machines_name_and_the_disk(self, tmp_path):
        workspace = SimpleNamespace(
            rig_sync=SimpleNamespace(name=lambda: "bench"),
            project=lambda key: {"path": str(tmp_path)},
        )
        answer = live.system_info(workspace, "p")
        assert answer["alhazen"] == alhazen.__version__ and answer["machine"] == "bench"
        assert answer["disk"]["path"] == str(tmp_path) and answer["disk"]["free"] > 0
        assert answer["disk"]["total"] >= answer["disk"]["free"]

    def test_an_unknown_experiment_says_why_its_disk_is_not_known(self, monkeypatch):
        def unknown(key):
            raise ValueError("Unknown experiment")

        workspace = SimpleNamespace(
            rig_sync=None, project=unknown, machine=SimpleNamespace(machine_name=lambda: None)
        )
        monkeypatch.setattr(live.platform, "node", lambda: "rig-host")
        answer = live.system_info(workspace, "gone")
        assert answer["disk"] is None and "Unknown experiment" in answer["disk_error"]
        assert answer["machine"] is None
        assert answer["hostname"] == "rig-host"
