"""The first trial of the gaze_fixation example on the EyeLink backend, end
to end, against a simulated Host PC that is strict about its drawing
commands: taken only while offline, each ending with a color 0 to 15.

The fault this pins: the session opened the trial's recording and THEN sent
``draw_cross x y`` and ``draw_box x1 y1 x2 y2``, with no color. The Host PC
answered "Unexpected EOL", pylink raised RuntimeError, and the session
ended FAILED on trial 1 with no row and no TRIAL_START.
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any

import pytest

from alhazen import Duration
from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker.eyelink import HOST_OVERLAY_COLOR, EyeLinkTracker
from alhazen.devices.eyetracker.protocol import HostShape
from alhazen.devices.reward import SimulatedReward
from alhazen.errors import TrackerError
from alhazen.testing import FakeClock
from fake_sdk import FakeEyeLinkHost, install_fake_pylink
from support import SCREEN, SessionHarness, load_example_task

EXAMPLE_DIR = Path(__file__).parents[2] / "examples" / "gaze_fixation"

SHAPES = [
    HostShape(kind="cross", x1=960, y1=540),
    HostShape(kind="box", x1=900, y1=480, x2=1020, y2=600),
]


class TrialViews:
    """A live monitor that keeps what the session sent it."""

    url = "http://127.0.0.1:0/"

    def __init__(self) -> None:
        self.states: list[dict[str, Any]] = []
        self.views: list[dict[str, Any]] = []

    def publish(self, state: dict[str, Any]) -> None:
        self.states.append(state)

    def publish_trial(self, view: dict[str, Any]) -> None:
        self.views.append(view)

    def publish_camera(self, pixels: Any, t: float, eyes: Any = None) -> None:
        return

    def poll_settings(self) -> list[Any]:
        return []

    def poll_commands(self) -> list[Any]:
        return []

    def save(self, figures_dir: Path, state: dict[str, Any]) -> None:
        return

    def stop(self) -> None:
        return


@pytest.fixture
def eyelink(monkeypatch) -> tuple[EyeLinkTracker, FakeEyeLinkHost, FakeClock]:
    clock = FakeClock()
    sdk = install_fake_pylink(monkeypatch, clock)
    tracker = EyeLinkTracker(EyeTrackerConfig(backend="eyelink"), None, SCREEN, clock)
    tracker.connect()
    (host,) = sdk.hosts
    return tracker, host, clock


def session(tmp_path, eyelink, **kwargs: Any) -> SessionHarness:
    tracker, _, clock = eyelink
    task = load_example_task(EXAMPLE_DIR)
    params = task.GazeFixationParams(
        acquire_timeout=Duration(frames=30), hold_duration=Duration(frames=3)
    )
    return SessionHarness(
        tmp_path,
        n_trials=1,
        build_trial=task.GazeFixationTask(params).build_trial,
        declared_events=("FIX_ON", "FIX_ACQUIRED"),
        tracker=tracker,
        reward=SimulatedReward(),
        clock=clock,
        **kwargs,
    )


def rows(harness: SessionHarness) -> list[dict[str, str]]:
    with harness.paths.trials_path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def trial_calls(host: FakeEyeLinkHost) -> list[str]:
    """What the Host PC was asked from the trial's first call to its
    recording's stop, each command by its first word."""
    calls = [call.split()[0] for call in host.calls]
    start = len(calls) - 1 - calls[::-1].index("record")
    while start and calls[start - 1] != "stop" and calls[start - 1] in DRAWN_BEFORE:
        start -= 1
    return calls[start : calls.index("stop", start) + 1]


DRAWN_BEFORE = {"offline", "clear_screen", "draw_cross", "draw_box", "record_status_message"}


class TestTheHostOverlayIsDrawnOfflineWithItsColor:
    def test_each_drawing_command_ends_with_a_color(self, eyelink):
        tracker, host, _ = eyelink
        tracker.draw_host_overlay(SHAPES)
        color = HOST_OVERLAY_COLOR
        assert 0 <= color <= 15
        assert [c for c in host.commands if c.startswith(("clear", "draw"))][-3:] == [
            "clear_screen 0",
            f"draw_cross 960 540 {color}",
            f"draw_box 900 480 1020 600 {color}",
        ]
        assert tracker.command_failures == []

    def test_the_double_refuses_what_3_19_1_sent(self, eyelink):
        # The double is what makes the tests below mean something: the old
        # commands, and any drawing while recording, raise as pylink does.
        _, host, _ = eyelink
        with pytest.raises(RuntimeError, match="Unexpected EOL"):
            host.sendCommand("draw_cross 960 540")
        with pytest.raises(RuntimeError, match="Unexpected EOL"):
            host.sendCommand("draw_box 900 480 1020 600")
        host.startRecording(1, 1, 1, 1)
        with pytest.raises(RuntimeError, match="draws only offline"):
            host.sendCommand("draw_cross 960 540 15")

    def test_the_screen_is_drawn_offline_and_the_recording_starts_on_it(self, eyelink):
        tracker, host, _ = eyelink
        del host.calls[:]
        tracker.draw_host_overlay(SHAPES)
        tracker.start_trial(1, "attempt 1")
        assert [call.split()[0] for call in host.calls] == [
            "offline",
            "clear_screen",
            "draw_cross",
            "draw_box",
            "offline",
            "record_status_message",
            "record",
        ]
        # Nothing drawn once recording: the overlay is not cleared again.
        assert host.recording

    def test_a_start_with_no_overlay_drawn_clears_the_screen(self, eyelink):
        # A validation's segment, or the trial after one whose overlay was
        # used: the last trial's boxes do not stay up.
        tracker, host, _ = eyelink
        tracker.draw_host_overlay(SHAPES)
        tracker.start_trial(1, "attempt 1")
        tracker.stop_trial()
        del host.calls[:]
        tracker.start_trial(2, "attempt 1")
        assert [call.split()[0] for call in host.calls][:2] == ["offline", "clear_screen"]

    def test_an_overlay_asked_for_while_recording_sends_nothing(self, eyelink, caplog):
        tracker, host, _ = eyelink
        tracker.start_trial(1, "attempt 1")
        sent = len(host.commands)
        with caplog.at_level(logging.WARNING):
            tracker.draw_host_overlay(SHAPES)
        assert len(host.commands) == sent and host.recording
        assert "draws only while offline" in caplog.text

    def test_a_drawing_the_host_pc_cannot_parse_does_not_end_the_trial(self, eyelink, caplog):
        tracker, host, _ = eyelink
        host.unparsed_commands = {"draw_box"}
        with caplog.at_level(logging.WARNING):
            tracker.draw_host_overlay(SHAPES)
            tracker.start_trial(1, "attempt 1")
        assert host.recording
        ((command, problem),) = tracker.command_failures
        assert command.startswith("draw_box ") and "Unknown command" in problem
        assert "carrying on" in caplog.text

    def test_a_dead_link_is_not_taken_for_a_refused_drawing(self, eyelink):
        tracker, host, _ = eyelink
        host.link_down()
        tracker.draw_host_overlay(SHAPES)  # the courtesy itself does not raise
        assert tracker.command_failures == []
        with pytest.raises(TrackerError, match="could not start recording at trial 1"):
            tracker.start_trial(1, "attempt 1")

    def test_a_refused_start_is_still_raised(self, eyelink):
        tracker, host, _ = eyelink
        host.start_error = 5
        tracker.draw_host_overlay(SHAPES)
        with pytest.raises(TrackerError, match=r"startRecording failed \(code 5\)"):
            tracker.start_trial(1, "attempt 1")


class TestTheFirstTrialOfGazeFixation:
    def test_it_runs_to_its_row_on_a_strict_host_pc(self, tmp_path, eyelink):
        _, host, _ = eyelink
        harness = session(tmp_path, eyelink)
        frames_at_record: list[int] = []
        start = host.startRecording

        def recording_starts(*flags: int) -> int:
            frames_at_record.append(harness.display.flip_count)
            return start(*flags)

        host.startRecording = recording_starts  # type: ignore[method-assign]
        harness.runner.run()

        (row,) = rows(harness)
        assert (row["trial_index"], row["outcome"], row["success"]) == ("1", "FIXATED", "True")
        assert "TRIAL_START" in harness.collector.names()
        assert trial_calls(host) == [
            "offline",
            "clear_screen",
            "draw_cross",
            "draw_box",
            "offline",
            "record_status_message",
            "record",
            "stop",
        ]
        drawn = [c for c in host.commands if c.startswith("draw_")]
        assert all(c.split()[-1] == str(HOST_OVERLAY_COLOR) for c in drawn)
        # The Host PC was drawn and recording before the subject's screen
        # showed the trial's first frame.
        assert frames_at_record == [0]
        assert harness.runner._tracker.command_failures == []

    def test_a_failed_first_trial_is_marked_on_the_monitor(self, tmp_path, eyelink):
        _, host, _ = eyelink
        monitor = TrialViews()
        harness = session(tmp_path, eyelink, live_monitor=monitor)
        host.start_error = 5
        with pytest.raises(TrackerError):
            harness.runner.run()

        assert rows(harness) == []
        assert monitor.states[-1]["status"] == "failed"
        last = monitor.views[-1]
        assert last["trial_index"] == 1
        assert last["failed"]["completed"] == 0
        assert last["failed"]["reason"].startswith("TrackerError: EyeLink could not start")
        # Nothing of the trial was shown to the subject.
        assert harness.display.flip_count == 0

    def test_a_completed_session_marks_no_trial_failed(self, tmp_path, eyelink):
        monitor = TrialViews()
        harness = session(tmp_path, eyelink, live_monitor=monitor)
        harness.runner.run()
        assert monitor.states[-1]["status"] == "complete"
        assert not any("failed" in view for view in monitor.views)
