"""What a launch without trials reports, and how a stopped launch ends."""

from __future__ import annotations

import argparse
import importlib

import pytest

from alhazen.cli.viewer_report import viewer_report

# The module, not the `main` function the package re-exports under its name.
cli = importlib.import_module("alhazen.cli.main")

DEMO = """monitor 'rig-mac' is not registered with psychopy
1                coh-0.35-up
2                coh-0.35-down
RIGHT or SPACE   next display
LEFT             previous display
S                save a screenshot
ESC or Q         quit
showing: coh-0.35-up (1 of 2)
0.6452 \tWARNING \tMonitor specification not found. Creating a temporary one...
written: /state/runs/abc/media/coh-0.35-up-01.png
showing: coh-0.35-down (2 of 2)
Stopped from the dashboard
"""

MOVIE = """1 clip(s) at 165 Hz, into /state/runs/abc/media
  /state/runs/abc/media/fixation-hold.mp4  (0.50 s)
"""


class TestViewerReport:
    @pytest.mark.parametrize("mode", ["run", "test", "simulate", "training", "measure"])
    def test_a_mode_that_runs_trials_has_none(self, mode):
        assert viewer_report(mode, DEMO) is None

    def test_a_demo_reports_its_display_its_keys_and_its_screenshots(self):
        report = viewer_report("demo", DEMO)
        assert report["kind"] == "demo"
        assert report["showing"] == {"name": "coh-0.35-down", "index": 2, "count": 2}
        assert report["keys"][0] == {"key": "1", "does": "coh-0.35-up"}
        assert report["keys"][-1] == {"key": "ESC or Q", "does": "quit"}
        assert len(report["keys"]) == 6
        assert report["written"] == ["/state/runs/abc/media/coh-0.35-up-01.png"]

    def test_a_demo_of_an_alhazen_before_the_line_reports_no_display(self):
        old = "\n".join(line for line in DEMO.splitlines() if not line.startswith("showing"))
        report = viewer_report("demo", old)
        assert report["showing"] is None and len(report["keys"]) == 6

    def test_a_movie_run_reports_its_clips(self):
        report = viewer_report("movie", MOVIE)
        assert report["kind"] == "movie" and report["keys"] == []
        assert report["clips"] == [
            {"path": "/state/runs/abc/media/fixation-hold.mp4", "seconds": 0.5}
        ]

    def test_an_experiments_own_script_is_a_script(self):
        report = viewer_report("dot_probe.preview", "anything\n")
        assert report == {"kind": "script", "showing": None, "keys": [], "written": [], "clips": []}

    def test_an_empty_console_is_read(self):
        assert viewer_report("demo", "")["keys"] == []


class TestAStopEndsWithOneLine:
    """Stop run reaches a launch as KeyboardInterrupt, in every mode."""

    @pytest.mark.parametrize(
        ("who", "said"), [("the dashboard", "the dashboard"), (None, "the keyboard")]
    )
    def test_a_session_of_any_mode(self, monkeypatch, capsys, who, said):
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt

        monkeypatch.setattr(cli, "_dispatch_session", interrupted)
        if who is None:
            monkeypatch.delenv(cli.STOPPED_BY_ENV, raising=False)
        else:
            monkeypatch.setenv(cli.STOPPED_BY_ENV, who)
        assert cli._run_session(argparse.Namespace()) == cli.STOPPED_EXIT
        out = capsys.readouterr()
        assert out.err == f"Stopped from {said}\n" and "Traceback" not in out.err + out.out

    def test_a_command_outside_the_modes(self, monkeypatch, capsys):
        def interrupted(args, parser):
            raise KeyboardInterrupt

        monkeypatch.setenv(cli.STOPPED_BY_ENV, "the dashboard")
        assert cli._stoppable(interrupted)(None, None) == cli.STOPPED_EXIT
        assert capsys.readouterr().err == "Stopped from the dashboard\n"
