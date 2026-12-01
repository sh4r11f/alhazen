"""Scientific review E-10: a key at the rig and a pause a fault opened leave
the trail a live monitor command leaves (an OPERATOR_COMMAND event), and a
run stopped with an interrupt is "stopped" with its reason, not "failed"."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from alhazen.config.models import RewardPulses
from alhazen.core.commands import Command
from alhazen.devices.reward import SimulatedReward
from alhazen.errors import RewardError
from alhazen.task.reward_policy import RewardPolicy
from alhazen.testing import ScriptedCommands
from support import SessionHarness

# Spelled out, not imported: both are on disk or in the environment, and a
# rename must fail here.
STOPPED_BY_ENV = "ALHAZEN_STOPPED_BY"
TIMING_SOFTWARE_RECORD = "software_record"


def recorded(harness) -> list[dict]:
    return [e.payload for e in harness.collector.events if e.name == "OPERATOR_COMMAND"]


def trail(harness) -> list[tuple[str, str, str]]:
    return [(p["name"], p["source"], p["result"]) for p in recorded(harness)]


def card(harness) -> dict:
    return json.loads(harness.paths.session_json_path.read_text(encoding="utf-8"))


class QueueOfClicks:
    """The live monitor as the session reads it: scripted clicks."""

    url = "http://live-monitor.test"

    def __init__(self, batches) -> None:
        from alhazen.live_monitor.runtime import LiveMonitorCommand

        self._batches = [
            [
                LiveMonitorCommand(f"page-{i}-{j}", name, status)
                for j, (name, status) in enumerate(b)
            ]
            for i, b in enumerate(batches)
        ]
        self.states: list[dict] = []
        self.records: list[list[dict]] = []

    def poll_commands(self):
        return self._batches.pop(0) if self._batches else []

    def publish_commands(self, records) -> None:
        self.records.append(records)

    def publish(self, state) -> None:
        self.states.append(state)

    def save(self, *args, **kwargs) -> None:
        pass

    def stop(self) -> None:
        pass


class TestKeysDuringATrial:
    def test_a_pause_key_and_the_menus_resume_are_on_the_record(self, tmp_path: Path):
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=ScriptedCommands([[Command.PAUSE]]),
            on_pause=lambda menu: "resume",
        )
        harness.runner.run()

        assert trail(harness) == [
            ("pause", "keyboard", "applied"),
            ("resume", "keyboard", "applied"),
        ]
        pause, resume = recorded(harness)
        assert pause["request_id"] == "keyboard-1" and resume["request_id"] == "keyboard-2"
        # The time is the session's record of the key, and says so: it is
        # not when the key went down.
        assert pause["timing"] == resume["timing"] == TIMING_SOFTWARE_RECORD
        # On the record before the PAUSED and RESUMED they caused.
        names = [e.name for e in harness.collector.events]
        assert names.index("OPERATOR_COMMAND") < names.index("PAUSED") < names.index("RESUMED")
        # And in events.csv, where an analysis reads it.
        with harness.paths.events_path.open(newline="") as f:
            rows = [row for row in csv.DictReader(f) if row["event"] == "OPERATOR_COMMAND"]
        assert len(rows) == 2

    def test_skip_reward_and_quit_keys_are_on_the_record(self, tmp_path: Path):
        harness = SessionHarness(
            tmp_path,
            n_trials=2,
            commands=ScriptedCommands(
                [[Command.MANUAL_REWARD], [Command.SKIP_TRIAL], [Command.QUIT]]
            ),
        )
        harness.runner.run()

        assert trail(harness) == [
            ("manual_reward", "keyboard", "applied"),
            ("skip_trial", "keyboard", "applied"),
            ("quit", "keyboard", "applied"),
        ]
        # The reward's note points at the valve's own event; it claims nothing.
        assert "reward event that follows" in recorded(harness)[0]["note"]

    def test_a_key_dropped_behind_one_that_ended_the_trial_is_discarded(self, tmp_path: Path):
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=ScriptedCommands([[Command.SKIP_TRIAL, Command.MANUAL_REWARD]]),
        )
        harness.runner.run()

        assert trail(harness) == [
            ("skip_trial", "keyboard", "applied"),
            ("manual_reward", "keyboard", "discarded"),
        ]
        # The engine dropped it, as it always has: no reward was given.
        assert not [
            e for e in harness.collector.events if e.name == "REWARD" and e.payload.get("manual")
        ]

    def test_a_stage_key_with_no_curriculum_is_refused(self, tmp_path: Path):
        harness = SessionHarness(
            tmp_path, n_trials=1, commands=ScriptedCommands([[Command.PROMOTE_STAGE]])
        )
        harness.runner.run()

        assert trail(harness) == [("promote_stage", "keyboard", "refused")]
        assert recorded(harness)[0]["note"] == "this session runs no curriculum"

    def test_a_pages_command_is_not_recorded_a_second_time(self, tmp_path: Path):
        queue = QueueOfClicks([[], [("pause", "running")], [], [("resume", "paused")]])
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            live_monitor=queue,
            on_pause=lambda menu: "resume",
            merge_live_monitor=True,
        )
        harness.runner.run()

        assert trail(harness) == [
            ("pause", "live_monitor", "applied"),
            ("resume", "live_monitor", "applied"),
        ]
        # A page's command is as it was: no timing key.
        assert all("timing" not in payload for payload in recorded(harness))

    def test_a_key_is_listed_for_the_page_beside_its_own_commands(self, tmp_path: Path):
        queue = QueueOfClicks([[], [], [("resume", "paused")]])
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=ScriptedCommands([[Command.PAUSE]]),
            live_monitor=queue,
            on_pause=lambda menu: "resume",
            merge_live_monitor=True,
        )
        harness.runner.run()

        assert trail(harness) == [
            ("pause", "keyboard", "applied"),
            ("resume", "live_monitor", "applied"),
        ]
        assert [(r["name"], r["source"]) for r in queue.records[-1]] == [
            ("pause", "keyboard"),
            ("resume", "live_monitor"),
        ]


class TestKeysOnThePauseMenu:
    def test_every_row_a_key_picks_is_on_the_record(self, tmp_path: Path):
        answers = iter(["manual_reward", "promote_stage", "quit"])
        harness = SessionHarness(
            tmp_path,
            n_trials=2,
            commands=ScriptedCommands([[Command.PAUSE]]),
            on_pause=lambda menu: next(answers),
        )
        harness.runner.run()

        assert trail(harness) == [
            ("pause", "keyboard", "applied"),
            ("manual_reward", "keyboard", "refused"),  # no reward line
            ("promote_stage", "keyboard", "refused"),  # no curriculum
            ("quit", "keyboard", "applied"),
        ]
        assert card(harness)["status"] == "stopped"


class DeadPump(SimulatedReward):
    def deliver(self, pulses) -> None:
        raise RewardError("solenoid did not open")


class TestAPauseAFaultOpened:
    def test_it_is_on_the_record_as_the_sessions_own_with_the_fault(self, tmp_path: Path):
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            reward=DeadPump(),
            reward_policy=RewardPolicy(by_outcome={"COMPLETED": RewardPulses(n_pulses=1)}),
            on_pause=lambda menu: "resume",
        )
        harness.runner.run()

        assert trail(harness) == [
            ("pause", "fault", "applied"),
            ("resume", "keyboard", "applied"),
        ]
        fault = recorded(harness)[0]
        assert fault["request_id"] == "fault-1"
        assert fault["note"].startswith("REWARD FAILURE")
        assert fault["timing"] == TIMING_SOFTWARE_RECORD


class InterruptOnPoll:
    """A command source whose ``at``-th poll is interrupted: the dashboard's
    Stop run, or Ctrl+C, landing in a trial's frame loop."""

    def __init__(self, at: int, error: BaseException) -> None:
        self._left = at
        self._error = error

    def poll(self):
        self._left -= 1
        if self._left == 0:
            raise self._error
        return []

    def poll_raw_keys(self):
        return []


class Statuses:
    def __init__(self) -> None:
        self.statuses: list[str] = []

    def write_run(self, cfg, paths, *, status, **kwargs) -> None:
        self.statuses.append(status)


class TestAnInterruptedRun:
    def run(self, tmp_path, error: BaseException):
        database = Statuses()
        harness = SessionHarness(
            tmp_path, n_trials=3, commands=InterruptOnPoll(5, error), database=database
        )
        with pytest.raises(type(error)):
            harness.runner.run()
        return harness, database

    def test_a_stop_from_the_dashboard_is_stopped_with_the_reason(self, tmp_path, monkeypatch):
        monkeypatch.setenv(STOPPED_BY_ENV, "the dashboard")
        harness, database = self.run(tmp_path, KeyboardInterrupt())

        session = card(harness)
        assert session["status"] == "stopped"
        assert session["status_reason"] == "stopped from the dashboard during or after trial 2"
        assert database.statuses == ["stopped"]
        log = harness.paths.log_path.read_text(encoding="utf-8")
        assert "session end: stopped (stopped from the dashboard" in log
        assert "FAILED" not in log
        # The trial before the stop is saved, as after a quit.
        with harness.paths.trials_path.open(newline="") as f:
            assert len(list(csv.DictReader(f))) == 1

    def test_ctrl_c_is_stopped_and_says_it_was_the_keyboard(self, tmp_path, monkeypatch):
        monkeypatch.delenv(STOPPED_BY_ENV, raising=False)
        harness, _ = self.run(tmp_path, KeyboardInterrupt())

        session = card(harness)
        assert session["status"] == "stopped"
        assert session["status_reason"] == (
            "interrupted from the keyboard (Ctrl+C) during or after trial 2"
        )

    def test_a_crash_is_still_failed(self, tmp_path, monkeypatch):
        monkeypatch.setenv(STOPPED_BY_ENV, "the dashboard")
        harness, database = self.run(tmp_path, RuntimeError("the display driver died"))

        session = card(harness)
        assert session["status"] == "failed"
        assert session["status_reason"] == "RuntimeError: the display driver died"
        assert database.statuses == ["failed"]
        assert "session end: FAILED" in harness.paths.log_path.read_text(encoding="utf-8")
