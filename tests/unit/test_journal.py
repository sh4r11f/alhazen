"""The run's journal: a session that dies without a teardown loses at most
the trial in progress (audit findings E-01, A-09, C-13), and a run an
operator quit is not "complete" (E-07)."""

from __future__ import annotations

import csv
import io
import json
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from alhazen import RewardPolicy
from alhazen.core.commands import Command
from alhazen.core.events import Event
from alhazen.data.journal import (
    JOURNAL_SCHEMA_VERSION,
    RunJournal,
    find_journal,
    read_journal,
)
from alhazen.data.manifest import verify_manifest
from alhazen.devices.reward import RewardPulses
from alhazen.display.frames import FrameRecord
from alhazen.errors import DataError, RewardUncertainError
from alhazen.session.recorder import DataRecorder, ordered_trial_columns
from alhazen.session.recover import recover_run
from alhazen.testing import ScriptedCommands, ScriptedReward
from support import SessionHarness

TESTS_DIR = Path(__file__).resolve().parents[1]
POLICY = RewardPolicy(by_outcome={"COMPLETED": RewardPulses()})


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def card(run_dir: Path) -> dict:
    return json.loads((run_dir / "session.json").read_text(encoding="utf-8"))


def legacy_trials_bytes(rows: list[dict]) -> bytes:
    """trials.csv as DataRecorder._write_trials wrote it before the journal."""
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=ordered_trial_columns(rows), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: v for k, v in row.items() if v is not None})
    return out.getvalue().encode("utf-8")


def legacy_events_bytes(rows: list[dict]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=["trial_index", "event", "t", "payload_json"])
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def legacy_frames_bytes(records: list[FrameRecord]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["trial_index", "t", "interval_s", "dropped"])
    for r in records:
        writer.writerow([r.trial_index, f"{r.t:.6f}", f"{r.interval_s:.6f}", r.dropped])
    return out.getvalue().encode("utf-8")


class TestJournalDuringASession:
    def test_each_trial_is_on_disk_before_the_next_one_starts(self, tmp_path):
        """E-01 / A-09: no teardown has run, and the rows are in the journal."""
        seen: list[int] = []

        def score(record):
            path = find_journal(harness.paths.run_dir)
            assert path is not None
            seen.append(len(read_journal(path).trials))
            return record

        harness = SessionHarness(tmp_path, n_trials=3, score=score)
        harness.runner.run()
        # score runs just before a trial's row is recorded.
        assert seen == [0, 1, 2]

    def test_the_first_line_is_the_schema_version(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=1)
        harness.runner.run()
        first = lines(harness.paths.journal_path)[0]
        assert first["type"] == "header"
        assert first["schema_version"] == JOURNAL_SCHEMA_VERSION

    def test_session_json_says_running_before_trial_1_and_how_it_ended(self, tmp_path):
        during: list[dict] = []

        def score(record):
            during.append(card(harness.paths.run_dir))
            return record

        harness = SessionHarness(tmp_path, n_trials=1, score=score)
        harness.runner.run()
        assert during[0]["status"] == "running"
        assert during[0]["journal"] == harness.paths.journal_path.name
        after = card(harness.paths.run_dir)
        assert after["status"] == "complete"
        assert after["ended"]
        assert verify_manifest(harness.paths.run_dir, harness.paths.manifest_path) == []

    def test_a_normal_sessions_csvs_are_what_they_were(self, tmp_path):
        """The CSVs are still built from memory, byte for byte as before."""
        harness = SessionHarness(
            tmp_path, n_trials=3, reward=ScriptedReward(), reward_policy=POLICY
        )
        harness.runner.run()
        paths = harness.paths
        assert paths.trials_path.read_bytes() == legacy_trials_bytes(harness.recorder.trials)
        assert paths.events_path.read_bytes() == legacy_events_bytes(harness.recorder.events)
        assert paths.frames_path.read_bytes() == legacy_frames_bytes(harness.frame_monitor.records)
        assert not list(paths.run_dir.glob("*.tmp"))

    def test_the_journal_rebuilds_the_same_csvs(self, tmp_path):
        harness = SessionHarness(
            tmp_path, n_trials=3, reward=ScriptedReward(), reward_policy=POLICY
        )
        harness.runner.run()
        paths = harness.paths
        expected = [
            p.read_bytes() for p in (paths.trials_path, paths.events_path, paths.frames_path)
        ]
        delivered = card(paths.run_dir)["reward"]["delivered"]
        assert delivered["deliveries"] == 3

        recover_run(paths.run_dir, force=True)
        assert [
            p.read_bytes() for p in (paths.trials_path, paths.events_path, paths.frames_path)
        ] == expected
        assert card(paths.run_dir)["reward"]["delivered"] == delivered

    def test_a_finished_run_is_not_recovered_unasked(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=1)
        harness.runner.run()
        with pytest.raises(DataError, match="not 'running'"):
            recover_run(harness.paths.run_dir)
        assert card(harness.paths.run_dir)["status"] == "complete"

    def test_a_journal_that_failed_part_way_never_replaces_the_tables(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=2)
        harness.runner.run()
        paths = harness.paths
        session = card(paths.run_dir)
        session["journal_error"] = "OSError: [Errno 28] No space left on device"
        (paths.run_dir / "session.json").write_text(json.dumps(session), encoding="utf-8")
        before = paths.trials_path.read_bytes()
        with pytest.raises(DataError, match="Nothing was rebuilt"):
            recover_run(paths.run_dir, force=True)
        assert paths.trials_path.read_bytes() == before

    def test_a_failed_journal_is_still_used_when_the_teardown_left_no_trials_table(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=2)
        harness.runner.run()
        paths = harness.paths
        session = card(paths.run_dir)
        session["journal_error"] = "OSError: [Errno 28] No space left on device"
        (paths.run_dir / "session.json").write_text(json.dumps(session), encoding="utf-8")
        before = paths.trials_path.read_bytes()
        paths.trials_path.unlink()
        assert recover_run(paths.run_dir, force=True).n_trials == 2
        assert paths.trials_path.read_bytes() == before


class TestRewardEvents:
    def reward(self, n: int = 1) -> Event:
        return Event(
            name="REWARD", t=1.0, trial_index=n, payload={"pulses": {"n_pulses": 2, "pulse_ms": 50}}
        )

    def test_a_reward_event_is_on_disk_as_it_is_recorded(self, tmp_path):
        """C-13: before the trial ends, and without any commit."""
        journal_path = tmp_path / "run_journal.jsonl"
        recorder = DataRecorder(tmp_path / "trials.csv", tmp_path / "events.csv")
        recorder.attach_journal(RunJournal(journal_path, {"reward": True}))
        recorder.on_event(Event(name="FIX_ON", t=0.5, trial_index=1, payload={}))
        recorder.on_event(self.reward())

        written = read_journal(journal_path).events
        assert [e["event"] for e in written] == ["REWARD"]

    @pytest.mark.parametrize(
        "name",
        [
            "REWARD",
            "REWARD_DELIVERED",
            "REWARD_FAILED",
            # That rewards were stopped, and that the operator reset them.
            "REWARD_FAULT_LATCHED",
            "REWARD_FAULT_RESET",
        ],
    )
    def test_every_reward_event_is_written_at_once_even_inside_a_trial(self, tmp_path, name):
        journal_path = tmp_path / "run_journal.jsonl"
        journal = RunJournal(journal_path)
        journal.in_trial = True
        recorder = DataRecorder(tmp_path / "trials.csv", tmp_path / "events.csv")
        recorder.attach_journal(journal)
        recorder.on_event(Event(name=name, t=1.0, trial_index=1, payload={"manual": True}))
        assert [e["event"] for e in read_journal(journal_path).events] == [name]

    def test_events_come_back_in_the_order_they_were_recorded(self, tmp_path):
        journal_path = tmp_path / "run_journal.jsonl"
        recorder = DataRecorder(tmp_path / "trials.csv", tmp_path / "events.csv")
        recorder.attach_journal(RunJournal(journal_path))
        recorder.on_event(Event(name="FIX_ON", t=0.5, trial_index=1, payload={}))
        recorder.on_event(self.reward())
        recorder.on_event(Event(name="TRIAL_END", t=1.5, trial_index=1, payload={}))
        recorder.commit()
        assert read_journal(journal_path).events == recorder.events


class TestATruncatedJournal:
    def session(self, tmp_path) -> SessionHarness:
        harness = SessionHarness(
            tmp_path, n_trials=3, reward=ScriptedReward(), reward_policy=POLICY
        )
        harness.runner.run()
        return harness

    def crash(self, harness: SessionHarness, keep_trials: int) -> list[dict]:
        """Leave the run as a crash after ``keep_trials`` trials would: the
        journal cut inside the next trial's row, no CSVs, no manifest, and a
        card that still says running. Returns the events that survive."""
        paths = harness.paths
        raw = paths.journal_path.read_bytes().split(b"\n")
        cut = next(
            n
            for n, line in enumerate(raw)
            if line.startswith(b'{"type":"trial"') and json.loads(line)["i"] == keep_trials
        )
        kept = b"\n".join(raw[:cut]) + b"\n" + raw[cut][: len(raw[cut]) // 2]
        paths.journal_path.write_bytes(kept)
        for path in (paths.trials_path, paths.events_path, paths.frames_path, paths.manifest_path):
            path.unlink()
        session = card(paths.run_dir)
        session["status"] = "running"
        session.pop("ended")
        session["reward"].pop("delivered")
        (paths.run_dir / "session.json").write_text(json.dumps(session), encoding="utf-8")
        return [json.loads(line)["row"] for line in raw[:cut] if b'"type":"event"' in line]

    def test_the_trials_before_a_truncated_last_line_are_recovered(self, tmp_path):
        harness = self.session(tmp_path)
        events = self.crash(harness, keep_trials=2)

        found = recover_run(harness.paths.run_dir)

        assert found.n_trials == 2
        assert len(found.problems) == 1 and "last line" in found.problems[0]
        rows = harness.recorder.trials[:2]
        assert harness.paths.trials_path.read_bytes() == legacy_trials_bytes(rows)
        with harness.paths.events_path.open(newline="") as f:
            recovered_events = list(csv.DictReader(f))
        assert len(recovered_events) == len(events) == found.n_events
        with harness.paths.frames_path.open(newline="") as f:
            assert {row["trial_index"] for row in csv.DictReader(f)} >= {"1", "2"}

    def test_a_recovered_run_says_so_and_keeps_its_fluid_record(self, tmp_path):
        harness = self.session(tmp_path)
        self.crash(harness, keep_trials=2)

        found = recover_run(harness.paths.run_dir)

        session = card(harness.paths.run_dir)
        assert session["status"] == "recovered"
        assert "2 trial rows" in session["status_reason"]
        # Trial 3's reward was recorded before its row was cut short.
        assert session["reward"]["delivered"]["deliveries"] == 3
        assert found.reward == session["reward"]["delivered"]
        assert verify_manifest(harness.paths.run_dir, harness.paths.manifest_path) == []
        with pytest.raises(DataError):
            recover_run(harness.paths.run_dir)

    def test_an_uncertain_delivery_recovers_as_a_lower_bound(self, tmp_path):
        """C-13: a train that failed after it may have started is in the
        journal with what was commanded, and the recovered totals say "at
        least", with that amount beside the total and not in it."""

        class UncertainOnSecond(ScriptedReward):
            calls = 0

            def deliver(self, pulses: RewardPulses) -> None:
                self.calls += 1
                if self.calls == 2:
                    raise RewardUncertainError("train started, then the link failed")
                super().deliver(pulses)

        harness = SessionHarness(
            tmp_path, n_trials=3, reward=UncertainOnSecond(), reward_policy=POLICY
        )
        harness.runner.run()
        failed = [
            e
            for e in read_journal(harness.paths.journal_path).events
            if e["event"] == "REWARD_FAILED"
        ]
        assert len(failed) == 1 and '"uncertain": true' in failed[0]["payload_json"]
        self.crash(harness, keep_trials=len(harness.recorder.trials) - 1)

        found = recover_run(harness.paths.run_dir)

        delivered = card(harness.paths.run_dir)["reward"]["delivered"]
        assert found.reward == delivered
        assert delivered["lower_bound"] is True
        commanded = RewardPulses()
        assert delivered["uncertain"]["deliveries"] == 1
        assert delivered["uncertain"]["pulses"] == commanded.n_pulses
        # Outside the total: only the trains known to have been delivered.
        known = len(harness.reward.deliveries)
        assert delivered["deliveries"] == known
        assert delivered["pulses"] == known * commanded.n_pulses

    def test_the_reader_points_at_recovery(self, tmp_path):
        from alhazen.analysis.io.session import load_run

        harness = self.session(tmp_path)
        self.crash(harness, keep_trials=1)
        with pytest.raises(DataError, match="alhazen recover --run"):
            load_run(harness.paths.run_dir)
        recover_run(harness.paths.run_dir)
        assert len(load_run(harness.paths.run_dir).trials) == 1

    def test_the_cli_recovers(self, tmp_path, capsys):
        from alhazen.cli.main import main

        harness = self.session(tmp_path)
        self.crash(harness, keep_trials=2)
        assert main(["recover", "--run", str(harness.paths.run_dir)]) == 0
        assert "2 trial rows" in capsys.readouterr().out
        assert main(["recover", "--run", str(harness.paths.run_dir)]) == 1

    def test_a_file_that_is_not_a_journal_is_refused(self, tmp_path):
        path = tmp_path / "run_journal.jsonl"
        path.write_text('{"type":"trial","i":0,"row":{}}\n', encoding="utf-8")
        with pytest.raises(ValueError, match="header"):
            read_journal(path)


class TestAJournalThatCannotBeWritten:
    def test_the_session_keeps_its_records_and_writes_them_at_the_end(self, tmp_path, caplog):
        """A full disk ends the journal, not the session."""

        class FullDisk(io.StringIO):
            def write(self, text):
                raise OSError(28, "No space left on device")

        recorder = DataRecorder(tmp_path / "trials.csv", tmp_path / "events.csv")
        journal = RunJournal(tmp_path / "run_journal.jsonl")
        journal._file = FullDisk()
        recorder.attach_journal(journal)
        recorder.add_trial({"trial_index": 1, "outcome": "COMPLETED"})
        recorder.commit()
        recorder.add_trial({"trial_index": 2, "outcome": "COMPLETED"})
        recorder.commit()
        recorder.write()

        assert journal.error
        assert caplog.text.count("could not be written") == 1
        with (tmp_path / "trials.csv").open() as f:
            assert len(list(csv.DictReader(f))) == 2


CRASHING_SESSION = """
import sys, time
sys.path.insert(0, {tests!r})
from pathlib import Path
from alhazen import RewardPolicy
from alhazen.devices.reward import RewardPulses
from alhazen.testing import ScriptedReward
from support import SessionHarness

N = {n}

def score(record):
    if record["trial_index"] == N + 1:
        # Trial N + 1 has run and been paid; its row is not recorded yet.
        print("READY", flush=True)
        time.sleep(600)
    return record

POLICY = RewardPolicy(by_outcome={{"COMPLETED": RewardPulses()}})
harness = SessionHarness(
    Path({root!r}), n_trials=N + 3, score=score, reward=ScriptedReward(), reward_policy=POLICY
)
print(harness.paths.run_dir, flush=True)
harness.runner.run()
"""


class TestAKilledSession:
    def test_the_trials_before_a_sigkill_are_recoverable(self, tmp_path):
        """E-01: the process is killed outright, so no teardown and no
        finally block runs, after N trials."""
        n = 4
        script = textwrap.dedent(CRASHING_SESSION).format(
            tests=str(TESTS_DIR), n=n, root=str(tmp_path)
        )
        child = subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert child.stdout is not None
            run_dir = Path(child.stdout.readline().strip())
            ready = child.stdout.readline().strip()
            assert ready == "READY", child.stderr.read() if child.stderr else ""
            os.kill(child.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            child.wait(timeout=30)
        finally:
            if child.poll() is None:
                child.kill()
            for stream in (child.stdout, child.stderr):
                if stream is not None:
                    stream.close()

        # Nothing a teardown writes is there, and the card says running.
        assert not list(run_dir.glob("*_trials.csv"))
        assert card(run_dir)["status"] == "running"

        found = recover_run(run_dir)

        assert found.n_trials == n
        with next(run_dir.glob("*_trials.csv")).open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert [row["trial_index"] for row in rows] == [str(i) for i in range(1, n + 1)]
        assert [row["outcome"] for row in rows] == ["COMPLETED"] * n
        with next(run_dir.glob("*_events.csv")).open(newline="") as f:
            events = list(csv.DictReader(f))
        for trial in range(1, n + 1):
            names = [e["event"] for e in events if e["trial_index"] == str(trial)]
            assert "FIX_ON" in names and "REWARD" in names
        # The trial in progress had been paid: its reward is in the ledger.
        assert found.reward is not None and found.reward["deliveries"] == n + 1
        with next(run_dir.glob("*_frames.csv")).open(newline="") as f:
            assert {row["trial_index"] for row in csv.DictReader(f)} == {
                str(i) for i in range(1, n + 1)
            }
        assert card(run_dir)["status"] == "recovered"


class TestAnOperatorQuit:
    """E-07: a run the operator quit did not reach its scheduler's finish."""

    def test_a_quit_during_a_trial_is_stopped_with_the_reason(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=5, commands=ScriptedCommands([[Command.QUIT]]))
        harness.runner.run()
        session = card(harness.paths.run_dir)
        assert session["status"] == "stopped"
        assert session["status_reason"] == "operator quit during trial 1"
        log = harness.paths.log_path.read_text(encoding="utf-8")
        assert "session end: stopped (operator quit during trial 1)" in log
        assert "session end: complete" not in log

    def test_a_session_that_reached_its_finish_is_complete(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=2)
        harness.runner.run()
        session = card(harness.paths.run_dir)
        assert session["status"] == "complete"
        assert session["status_reason"] is None
