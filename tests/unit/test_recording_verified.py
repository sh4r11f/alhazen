"""Is the recorder saving this session? Asked of SpikeGLX's command server
through a fake connection that gives the SDK's documented replies."""

from __future__ import annotations

import json
import os
import time

import pytest
import yaml

from alhazen import Duration, build_session
from alhazen.config.models import DevicesConfig, DisplayConfig, RecordingConfig, RigConfig
from alhazen.core.events import EventSchema
from alhazen.devices import recording
from alhazen.devices.recording import (
    ACQUIRING_NOT_SAVING,
    NOT_ACQUIRING,
    SAVING,
    UNAVAILABLE,
    RecordingMonitor,
    SpikeGLXRecording,
    query_status,
)
from alhazen.errors import SessionError, SpikeSourceError
from alhazen.paradigms.base import Condition, SimpleSequence
from alhazen.session.checks import check_rig
from alhazen.task.plan import TrialPlan
from support import COMPLETED, MONITOR, RunForFrames


class FakeSglx:
    """A command-server connection whose replies a test sets. ``fail`` names
    a query that errors, as the SDK's does when the server does not answer."""

    def __init__(self, running=True, saving=True, run="monkeyA_day3", gate=0, trigger=0):
        self.running, self.saving = running, saving
        self.run, self.gate, self.trigger = run, gate, trigger
        self.fail: str | None = None
        self.closed = False
        self.queries = 0

    def _ask(self, name, value):
        self.queries += 1
        if self.fail in (name, "all"):
            raise SpikeSourceError(f"SpikeGLX {name} query failed (no reply)")
        return value

    def is_running(self):
        return self._ask("isRunning", self.running)

    def is_saving(self):
        return self._ask("isSaving", self.saving)

    def run_name(self):
        return self._ask("getRunName", self.run)

    def last_gt(self):
        return self._ask("getLastGT", (self.gate, self.trigger))

    def data_dir(self):
        return self._ask("getDataDir", "D:/SGL_DATA")

    def close(self):
        self.closed = True


class TestWhatTheRecorderSays:
    def test_acquiring_and_saving_with_a_file_is_verified(self):
        status = query_status(FakeSglx())
        assert (status.state, status.verified) == (SAVING, True)
        assert status.file_base == "monkeyA_day3_g0_t0"
        assert status.data_dir == "D:/SGL_DATA"

    def test_running_but_not_saving_is_not_a_recording(self):
        status = query_status(FakeSglx(saving=False))
        assert (status.state, status.verified) == (ACQUIRING_NOT_SAVING, False)
        assert "NOT saving" in status.reason

    def test_not_acquiring(self):
        status = query_status(FakeSglx(running=False, saving=False))
        assert (status.state, status.verified) == (NOT_ACQUIRING, False)

    def test_saving_with_no_file_written_yet_is_not_verified(self):
        # getLastGT: "{-1,-1} if no files written yet".
        status = query_status(FakeSglx(gate=-1, trigger=-1))
        assert (status.state, status.verified) == (SAVING, False)
        assert status.file_base is None
        assert "no file yet" in status.reason

    def test_the_wrong_run_is_saving_and_is_not_this_rigs(self):
        status = query_status(FakeSglx(run="yesterday"), expected_run="monkeyA_day3")
        assert (status.state, status.verified) == (SAVING, False)
        assert "'yesterday'" in status.reason and "'monkeyA_day3'" in status.reason
        assert query_status(FakeSglx(), expected_run="monkeyA_day3").verified

    @pytest.mark.parametrize(
        "query", ["isRunning", "isSaving", "getRunName", "getLastGT", "getDataDir"]
    )
    def test_any_failed_query_is_unavailable_never_a_pass(self, query):
        connection = FakeSglx()
        connection.fail = query
        status = query_status(connection)
        assert (status.state, status.verified) == (UNAVAILABLE, False)
        assert query in status.reason

    def test_answers_that_contradict_are_not_interpreted(self):
        status = query_status(FakeSglx(running=False, saving=True))
        assert (status.state, status.verified) == (UNAVAILABLE, False)

    def test_another_run_or_gate_than_the_session_started_on_is_the_wrong_file(self):
        start = query_status(FakeSglx())
        moved = query_status(FakeSglx(run="another_run"), baseline=start)
        assert (moved.state, moved.verified) == (SAVING, False)
        assert "started on monkeyA_day3_g0" in moved.reason
        assert not query_status(FakeSglx(gate=1), baseline=start).verified
        # A new trigger is a new file of the same recording.
        later = query_status(FakeSglx(trigger=4), baseline=start)
        assert later.verified and later.file_base == "monkeyA_day3_g0_t4"


class TestTheMonitor:
    def monitor(self, connection, poll_s=60.0, **kwargs):
        return RecordingMonitor(lambda: connection, poll_s, **kwargs)

    def test_latest_is_a_stored_answer_and_asks_nothing(self):
        connection = FakeSglx()
        monitor = self.monitor(connection)
        monitor.poll_once()
        asked = connection.queries
        for _ in range(100):
            assert monitor.latest().verified
        assert connection.queries == asked

    def test_before_any_answer_it_is_unavailable(self):
        status = self.monitor(FakeSglx()).latest()
        assert (status.state, status.verified) == (UNAVAILABLE, False)

    def test_a_recorder_that_stops_saving_is_seen_on_the_next_poll(self):
        connection = FakeSglx()
        monitor = self.monitor(connection)
        assert monitor.poll_once().verified
        connection.saving = False
        assert monitor.poll_once().state == ACQUIRING_NOT_SAVING
        assert not monitor.latest().verified

    def test_a_recorder_that_cannot_be_reached_is_unavailable(self):
        def refuse():
            raise SpikeSourceError("could not connect to SpikeGLX at 127.0.0.1:4142")

        monitor = RecordingMonitor(refuse, 60.0)
        status = monitor.poll_once()
        assert (status.state, status.verified) == (UNAVAILABLE, False)
        assert "could not be reached" in status.reason

    def test_a_failed_connection_is_dropped_and_reopened(self):
        made = []

        def connect():
            made.append(FakeSglx())
            return made[-1]

        monitor = RecordingMonitor(connect, 60.0)
        monitor.poll_once()
        made[0].fail = "all"
        assert monitor.poll_once().state == UNAVAILABLE
        assert made[0].closed
        assert monitor.poll_once().verified and len(made) == 2

    def test_an_answer_that_is_not_renewed_goes_stale(self, monkeypatch):
        connection = FakeSglx()
        monitor = self.monitor(connection, poll_s=1.0)
        monitor.poll_once()
        real = time.monotonic
        monkeypatch.setattr(recording.time, "monotonic", lambda: real() + 10.0)
        status = monitor.latest()
        assert (status.state, status.verified) == (UNAVAILABLE, False)
        assert "has not answered" in status.reason and "saving" in status.reason

    def test_the_thread_polls_and_stops(self):
        connection = FakeSglx()
        monitor = self.monitor(connection, poll_s=0.01)
        monitor.start()
        deadline = time.monotonic() + 5.0
        while monitor.polls < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        monitor.close()
        assert monitor.polls >= 3
        assert connection.closed


def rig(tmp_path, **recording_fields):
    (tmp_path / "sgl").mkdir(exist_ok=True)
    return RigConfig(
        monitor=MONITOR,
        display=DisplayConfig(backend="simulated"),
        devices=DevicesConfig(
            recording=RecordingConfig(
                backend="spikeglx", data_dir=tmp_path / "sgl", **recording_fields
            )
        ),
        data_root=tmp_path / "data",
    )


def session(tmp_path, n_trials=4, on_trial=None, **recording_fields):
    def build_trial(setup):
        if on_trial is not None:
            on_trial()
        return TrialPlan(phases=[RunForFrames(2, COMPLETED)])

    return build_session(
        rig=rig(tmp_path, **recording_fields),
        subject="t01",
        session=1,
        run=1,
        task_name="recording-demo",
        task_params=Duration(ms=1),
        event_schema=EventSchema(()),
        build_trial=build_trial,
        make_source=lambda params, rng: SimpleSequence(
            [Condition({"c": "a"})], n_repeats=n_trials, rng=rng
        ),
        seed=3,
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20260826",
        experiment_version="0.1.0",
    )


def run_dir_of(tmp_path):
    return next((tmp_path / "data").glob("v0.1.0/sub-t01/ses-001/run-*"))


@pytest.fixture
def sglx(monkeypatch):
    """One fake SpikeGLX behind every connection the recorder opens."""
    connection = FakeSglx()
    monkeypatch.setattr(SpikeGLXRecording, "_sdk_connection", lambda self: connection)
    return connection


class TestTheSessionsOwnPass:
    def test_by_default_nothing_is_asked_and_the_pointer_is_as_before(self, tmp_path, sglx):
        session(tmp_path).run()
        assert sglx.queries == 0
        pointer = yaml.safe_load((run_dir_of(tmp_path) / "recording_pointer.yaml").read_text())
        assert "verification" not in pointer
        card = json.loads(next(run_dir_of(tmp_path).glob("*session.json")).read_text())
        assert "recording" not in card

    def test_the_pass_is_written_with_the_run_it_was_taken_for(self, tmp_path, sglx):
        session(tmp_path, verify="record", poll_s=0.01).run()
        pointer = yaml.safe_load((run_dir_of(tmp_path) / "recording_pointer.yaml").read_text())
        found = pointer["verification"]
        assert (pointer["subject"], pointer["session"], pointer["run"]) == ("t01", 1, 1)
        assert found["asked_for"] == "sub-t01 ses-1 run-1"
        assert found["verified"] is True and found["state"] == "saving"
        assert (found["run_name"], found["gate"], found["trigger"]) == ("monkeyA_day3", 0, 0)
        assert found["file_base"] == "monkeyA_day3_g0_t0"
        card = json.loads(next(run_dir_of(tmp_path).glob("*session.json")).read_text())
        assert card["recording"]["start"]["verified"] is True
        assert card["recording"]["between_trial_reads"] == 4
        assert card["recording"]["unverified_reads"] == 0

    def test_running_but_not_saving_is_recorded_and_the_session_runs(self, tmp_path, sglx):
        sglx.saving = False
        session(tmp_path, verify="record", poll_s=0.01).run()
        pointer = yaml.safe_load((run_dir_of(tmp_path) / "recording_pointer.yaml").read_text())
        assert pointer["verification"]["verified"] is False
        assert pointer["verification"]["state"] == "acquiring_not_saving"
        card = json.loads(next(run_dir_of(tmp_path).glob("*session.json")).read_text())
        assert card["recording"]["unverified_reads"] == 4
        trials = next(run_dir_of(tmp_path).glob("*_trials.csv")).read_text().splitlines()
        assert len(trials) == 5  # every trial ran

    def test_require_refuses_before_anything_is_written(self, tmp_path, sglx):
        sglx.saving = False
        with pytest.raises(SessionError, match="acquiring and NOT saving"):
            session(tmp_path, verify="require")
        assert not list((tmp_path / "data").glob("v0.1.0/sub-t01/ses-001/run-*"))

    def test_require_refuses_the_wrong_run(self, tmp_path, sglx):
        with pytest.raises(SessionError, match="this rig expects 'monkeyA_day4'"):
            session(tmp_path, verify="require", expected_run="monkeyA_day4")

    def test_require_refuses_when_the_recorder_cannot_be_asked(self, tmp_path, monkeypatch):
        def refuse(self):
            raise SpikeSourceError("the SpikeGLX remote API bindings are not available")

        monkeypatch.setattr(SpikeGLXRecording, "_sdk_connection", refuse)
        with pytest.raises(SessionError, match="unavailable"):
            session(tmp_path, verify="require")

    def test_require_runs_when_verified(self, tmp_path, sglx):
        session(tmp_path, verify="require", expected_run="monkeyA_day3", poll_s=0.01).run()
        card = json.loads(next(run_dir_of(tmp_path).glob("*session.json")).read_text())
        assert card["recording"]["mode"] == "require"

    def events(self, tmp_path):
        rows = next(run_dir_of(tmp_path).glob("*_events.csv")).read_text().splitlines()
        return [row for row in rows if "RECORDING_STATUS" in row]

    def wait_for(self, runner, wanted):
        """Block (in the test, never in the session) until the monitor has
        stored an answer in the wanted state."""
        recorder = runner._recording
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = recorder.latest_status()
            if status is not None and wanted(status):
                return
            time.sleep(0.005)
        raise AssertionError("the monitor never saw the change")

    def test_saving_stopped_mid_session_is_an_event_and_the_session_carries_on(
        self, tmp_path, sglx
    ):
        calls = []
        holder = {}

        def on_trial():
            calls.append(1)
            if len(calls) == 3:  # before the third trial: SpikeGLX stops saving
                sglx.saving = False
                self.wait_for(holder["runner"], lambda status: not status.verified)

        holder["runner"] = session(tmp_path, verify="require", poll_s=0.005, on_trial=on_trial)
        holder["runner"].run()
        rows = self.events(tmp_path)
        assert len(rows) == 1 and "acquiring_not_saving" in rows[0]
        card = json.loads(next(run_dir_of(tmp_path).glob("*session.json")).read_text())
        assert card["recording"]["changes"] == 1
        assert card["recording"]["unverified_reads"] == 2  # the third and fourth trials
        assert card["recording"]["end"]["verified"] is False
        trials = next(run_dir_of(tmp_path).glob("*_trials.csv")).read_text().splitlines()
        assert len(trials) == 5  # all four trials ran: no abort

    def test_another_run_mid_session_is_the_wrong_file(self, tmp_path, sglx):
        calls = []
        holder = {}

        def on_trial():
            calls.append(1)
            if len(calls) == 2:
                sglx.run = "someone_elses_run"
                self.wait_for(holder["runner"], lambda status: not status.verified)

        holder["runner"] = session(tmp_path, verify="record", poll_s=0.005, on_trial=on_trial)
        holder["runner"].run()
        rows = self.events(tmp_path)
        assert len(rows) == 1
        assert "someone_elses_run" in rows[0] and "started on monkeyA_day3_g0" in rows[0]

    def test_a_recorder_that_stops_answering_is_unavailable_not_verified(self, tmp_path, sglx):
        calls = []
        holder = {}

        def on_trial():
            calls.append(1)
            if len(calls) == 2:
                sglx.fail = "all"
                self.wait_for(holder["runner"], lambda status: status.state == UNAVAILABLE)

        holder["runner"] = session(tmp_path, verify="record", poll_s=0.005, on_trial=on_trial)
        holder["runner"].run()
        rows = self.events(tmp_path)
        assert len(rows) == 1 and "unavailable" in rows[0]

    def test_the_run_still_verifies_its_manifest(self, tmp_path, sglx):
        from alhazen.analysis.io.session import load_run

        session(tmp_path, verify="record", poll_s=0.01).run()
        assert load_run(run_dir_of(tmp_path)).manifest_problems == []


class TestCheckRig:
    def result(self, tmp_path, **fields):
        results = check_rig(rig(tmp_path, **fields), pulse=False)
        return next(result for result in results if result.name == "recording")

    def test_without_verify_it_is_the_folder_check_it_was(self, tmp_path, sglx):
        result = self.result(tmp_path)
        assert result.ok and "verification" not in result.evidence
        assert sglx.queries == 0

    def test_it_reports_the_status_as_a_rig_level_answer(self, tmp_path, sglx):
        result = self.result(tmp_path, verify="record")
        assert result.ok and "verified saving monkeyA_day3_g0_t0" in result.detail
        assert result.evidence["verification"]["scope"] == "rig-level: bound to no session"

    def test_record_mode_passes_and_says_not_verified(self, tmp_path, sglx):
        sglx.saving = False
        result = self.result(tmp_path, verify="record")
        assert result.ok and "NOT verified" in result.detail

    def test_require_fails_a_recorder_that_is_not_saving(self, tmp_path, sglx):
        sglx.saving = False
        result = self.result(tmp_path, verify="require")
        assert not result.ok and "acquiring_not_saving" in result.detail


class TestConfig:
    def test_the_default_asks_nothing(self):
        assert RecordingConfig(backend="spikeglx").verify == "off"

    def test_a_simulated_recorder_cannot_be_verified(self):
        with pytest.raises(ValueError, match="only spikeglx can be verified"):
            RecordingConfig(backend="simulated", verify="record")

    def test_an_old_rig_file_still_reads(self):
        cfg = RecordingConfig.model_validate({"backend": "spikeglx", "run_glob": "*_g0"})
        assert (cfg.verify, cfg.host, cfg.port) == ("off", "127.0.0.1", 4142)


class FakeSdk:
    """The SDK's C calls as the header declares them: each fills the
    pointers it is handed and returns whether the query succeeded."""

    def __init__(self, ok=True):
        self.ok = ok
        self.closed = False

    def c_sglx_createHandle(self):
        return 1

    def c_sglx_connect(self, handle, host, port):
        return True

    def c_sglx_getError(self, handle):
        return b"no reply"

    def c_sglx_close(self, handle):
        self.closed = True

    def c_sglx_destroyHandle(self, handle):
        pass

    def c_sglx_isRunning(self, running, handle):
        running._obj.value = True
        return self.ok

    def c_sglx_isSaving(self, saving, handle):
        saving._obj.value = False
        return self.ok

    def c_sglx_getRunName(self, name, handle):
        name._obj.value = b"monkeyA_day3"
        return self.ok

    def c_sglx_getLastGT(self, gate, trigger, handle):
        gate._obj.value, trigger._obj.value = 2, 7
        return self.ok

    def c_sglx_getDataDir(self, directory, handle, idir):
        assert idir == 0
        directory._obj.value = b"D:/SGL_DATA"
        return self.ok


class TestTheSdkCalls:
    def connection(self, monkeypatch, ok=True):
        from alhazen.devices import spikes

        monkeypatch.setattr(spikes, "_import_sglx", lambda: FakeSdk(ok))
        return spikes._SglxConnection("127.0.0.1", 4142)

    def test_each_reply_is_read_from_the_pointer_the_call_fills(self, monkeypatch):
        connection = self.connection(monkeypatch)
        assert connection.is_running() is True
        assert connection.is_saving() is False
        assert connection.run_name() == "monkeyA_day3"
        assert connection.last_gt() == (2, 7)
        assert connection.data_dir() == "D:/SGL_DATA"
        status = query_status(connection)
        assert (status.state, status.verified) == (ACQUIRING_NOT_SAVING, False)

    @pytest.mark.parametrize("call", ["is_saving", "run_name", "last_gt", "data_dir"])
    def test_a_call_that_returns_false_raises_and_is_unavailable(self, monkeypatch, call):
        connection = self.connection(monkeypatch, ok=False)
        with pytest.raises(SpikeSourceError, match="query failed"):
            getattr(connection, call)()
        assert query_status(connection).state == UNAVAILABLE


class TestOnlyFullEvidenceVerifies:
    """Review of #318: a reply that is empty, of the wrong kind, or missing
    is not evidence, and nothing it causes escapes as an error."""

    def reply(self, **replies):
        connection = FakeSglx()
        for name, value in replies.items():
            setattr(connection, name, lambda value=value: value)
        return connection

    def test_no_data_directory_is_not_verified(self):
        status = query_status(self.reply(run_name="session", data_dir=""))
        assert (status.state, status.verified) == (SAVING, False)
        assert "no data directory" in status.reason

    @pytest.mark.parametrize("name", ["", "   ", "\t"])
    def test_an_empty_or_blank_run_name_is_not_verified(self, name):
        status = query_status(self.reply(run_name=name))
        assert not status.verified and status.file_base is None

    def test_a_blank_data_directory_is_not_verified(self):
        assert not query_status(self.reply(data_dir="   ")).verified

    @pytest.mark.parametrize(
        ("call", "value"),
        [
            ("run_name", None),
            ("run_name", 7),
            ("data_dir", None),
            ("is_running", None),
            ("is_saving", "yes"),
            ("is_saving", 1),
            ("last_gt", None),
            ("last_gt", (0,)),
            ("last_gt", ("0", "0")),
            ("last_gt", (0.0, 0)),
            ("last_gt", (True, 0)),
            ("last_gt", (-2, 0)),
            ("last_gt", 5),
        ],
    )
    def test_a_reply_of_the_wrong_kind_is_unavailable(self, call, value):
        status = query_status(self.reply(**{call: value}))
        assert (status.state, status.verified) == (UNAVAILABLE, False)
        assert _CALL_NAMES[call] in status.reason

    def test_none_never_becomes_a_run_called_none(self):
        status = query_status(self.reply(run_name=None))
        assert status.run_name is None and status.file_base is None

    def test_a_run_name_that_is_a_path_is_not_a_run_name(self):
        assert not query_status(self.reply(run_name="a/b")).verified

    def test_the_run_folder_must_match_the_rigs_run_glob(self):
        assert query_status(FakeSglx(), run_glob="*_g0").verified
        status = query_status(FakeSglx(gate=1), run_glob="*_g0")
        assert (status.state, status.verified) == (SAVING, False)
        assert "monkeyA_day3_g1" in status.reason and "'*_g0'" in status.reason

    def test_a_programming_error_in_a_reply_is_unavailable_not_a_crash(self):
        connection = FakeSglx()

        def broken():
            raise RuntimeError("ctypes argument error")

        connection.data_dir = broken
        status = query_status(connection)
        assert status.state == UNAVAILABLE and "getDataDir did not answer" in status.reason


_CALL_NAMES = {
    "is_running": "isRunning",
    "is_saving": "isSaving",
    "run_name": "getRunName",
    "last_gt": "getLastGT",
    "data_dir": "getDataDir",
}


class LegacyConnection:
    """A wrapper written before getLastGT was wanted: it has no last_gt."""

    def is_running(self):
        return True

    def is_saving(self):
        return True

    def run_name(self):
        return "monkeyA_day3"

    def data_dir(self):
        return "D:/SGL_DATA"

    def close(self):
        pass


class TestBindingsThatCannotAsk:
    def test_a_connection_without_the_call_is_unavailable_with_a_remedy(self):
        status = query_status(LegacyConnection())
        assert (status.state, status.verified) == (UNAVAILABLE, False)
        assert "getLastGT" in status.reason and "SpikeGLX-CPP-SDK" in status.reason

    def legacy_sdk(self, monkeypatch):
        """The real adapter over an SDK module with no c_sglx_getLastGT."""
        from alhazen.devices import spikes

        sdk = FakeSdk()
        sdk.c_sglx_isSaving = lambda saving, handle: setattr(saving._obj, "value", True) or True

        class Legacy:
            def __getattr__(self, name):
                if name == "c_sglx_getLastGT":
                    raise AttributeError(name)
                return getattr(sdk, name)

        monkeypatch.setattr(spikes, "_import_sglx", lambda: Legacy())
        return spikes

    def test_an_sdk_without_the_function_is_refused_at_the_adapter(self, monkeypatch):
        spikes = self.legacy_sdk(monkeypatch)
        connection = spikes._SglxConnection("127.0.0.1", 4142)
        with pytest.raises(SpikeSourceError, match="have no c_sglx_getLastGT"):
            connection.last_gt()
        status = query_status(connection)
        assert status.state == UNAVAILABLE and "c_sglx_getLastGT" in status.reason

    def test_record_runs_the_session_and_writes_unavailable(self, tmp_path, monkeypatch):
        self.legacy_sdk(monkeypatch)
        session(tmp_path, verify="record", poll_s=0.01).run()
        pointer = yaml.safe_load((run_dir_of(tmp_path) / "recording_pointer.yaml").read_text())
        assert pointer["verification"]["state"] == "unavailable"
        assert pointer["verification"]["verified"] is False
        trials = next(run_dir_of(tmp_path).glob("*_trials.csv")).read_text().splitlines()
        assert len(trials) == 5

    def test_require_refuses_cleanly(self, tmp_path, monkeypatch):
        self.legacy_sdk(monkeypatch)
        with pytest.raises(SessionError, match="c_sglx_getLastGT"):
            session(tmp_path, verify="require")
        assert not list((tmp_path / "data").glob("v0.1.0/sub-t01/ses-001/run-*"))

    @pytest.mark.parametrize(("mode", "ok"), [("record", True), ("require", False)])
    def test_check_rig_reports_it(self, tmp_path, monkeypatch, mode, ok):
        self.legacy_sdk(monkeypatch)
        results = check_rig(rig(tmp_path, verify=mode), pulse=False)
        result = next(result for result in results if result.name == "recording")
        assert result.ok is ok and "unavailable" in result.detail
        assert result.evidence["verification"]["verified"] is False

    def test_a_monitor_iteration_stores_unavailable_and_goes_on(self):
        monitor = RecordingMonitor(LegacyConnection, 60.0)
        assert monitor.poll_once().state == UNAVAILABLE
        assert monitor.poll_once().state == UNAVAILABLE
        assert monitor.polls == 2 and not monitor.latest().verified

    def test_a_connect_that_raises_anything_is_unavailable(self):
        def connect():
            raise AttributeError("module 'sglx' has no attribute 'c_sglx_connect'")

        assert RecordingMonitor(connect, 60.0).poll_once().state == UNAVAILABLE
        recorder = SpikeGLXRecording(RecordingConfig(backend="spikeglx", verify="record"), connect)
        assert recorder.verify_now().state == UNAVAILABLE


class Scripted(FakeSglx):
    """A recorder that changes after a given number of questions."""

    def __init__(self, after, change, **kwargs):
        super().__init__(**kwargs)
        self.after, self.change = after, change

    def _ask(self, name, value):
        if self.queries == self.after:
            self.change(self)
            self.after = -1
            return getattr(self, _CALL_NAMES_TO_METHOD[name])()
        return super()._ask(name, value)


_CALL_NAMES_TO_METHOD = {call: method for method, call in _CALL_NAMES.items()}


class TestARecorderThatChangesWhileAsked:
    def stop_saving(self, connection):
        connection.saving = False

    def new_run(self, connection):
        connection.run = "another_run"

    def test_saving_stopped_between_the_calls_is_never_verified(self):
        # isSaving answered true (question 2), then saving stops before
        # getRunName: the answers are asked again, and it is what it is now.
        status = query_status(Scripted(2, self.stop_saving))
        assert (status.state, status.verified) == (ACQUIRING_NOT_SAVING, False)

    def test_the_run_changing_between_the_calls_is_not_mixed(self):
        # The run name answered (question 3), then a new run starts before
        # getLastGT: old name with the new run's gate would be a file that
        # never existed.
        status = query_status(Scripted(3, self.new_run), expected_run="monkeyA_day3")
        assert not status.verified and status.run_name == "another_run"

    def test_a_recorder_that_keeps_changing_is_unavailable(self):
        class Restless(FakeSglx):
            def run_name(self):
                self.queries += 1
                return f"run{self.queries}"

        status = query_status(Restless())
        assert (status.state, status.verified) == (UNAVAILABLE, False)
        assert "changed while it was being asked" in status.reason

    def test_a_recorder_that_holds_still_is_asked_each_thing_twice(self):
        connection = FakeSglx()
        assert query_status(connection).verified
        assert connection.queries == 10


class TestWhatWasSeenOfTheFile:
    """The recorder naming a file is its word; a file on the share is
    something this machine saw. They are written apart."""

    def share(self, tmp_path, size=0):
        folder = tmp_path / "monkeyA_day3_g0"
        (folder / "monkeyA_day3_g0_imec0").mkdir(parents=True)
        (folder / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * size)
        (folder / "monkeyA_day3_g0_imec0" / "monkeyA_day3_g0_t0.imec0.ap.bin").write_bytes(b"x")
        (folder / "monkeyA_day3_g0_t1.nidq.bin").write_bytes(b"other trigger")
        return tmp_path

    def test_verified_with_no_file_on_the_share_says_so(self, tmp_path):
        status = query_status(FakeSglx(), share=tmp_path)
        assert status.verified
        assert status.files == {
            "looked": True,
            "run_folder_found": False,
            "binaries": [],
            "metadata": 0,
        }
        assert "does not mean a file was seen" in status.to_dict()["evidence"]

    def test_the_files_of_the_named_trigger_are_counted(self, tmp_path):
        status = query_status(FakeSglx(), share=self.share(tmp_path, size=10))
        assert status.files == {
            "looked": True,
            "run_folder_found": True,
            "binaries": [
                {"file": "monkeyA_day3_g0_imec0/monkeyA_day3_g0_t0.imec0.ap.bin", "bytes": 1},
                {"file": "monkeyA_day3_g0_t0.nidq.bin", "bytes": 10},
            ],
            "metadata": 0,
        }

    def test_nothing_looked_at_is_none(self):
        assert query_status(FakeSglx()).to_dict()["files_on_share"] is None

    def test_two_polls_say_whether_the_file_grew(self, tmp_path):
        connection = FakeSglx()
        monitor = RecordingMonitor(lambda: connection, 60.0, share=self.share(tmp_path, size=10))
        assert "growing" not in monitor.poll_once().files
        assert monitor.poll_once().files["growing"] is False
        (tmp_path / "monkeyA_day3_g0" / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * 50)
        assert monitor.poll_once().files["growing"] is True

    def test_no_path_reaches_the_record(self, tmp_path):
        status = query_status(FakeSglx(), share=self.share(tmp_path))
        assert str(tmp_path) not in json.dumps(status.to_dict())


class TestTheDirectoryIsPartOfTheRecording:
    """Review of #318: the same run, gate and trigger reported in another
    directory is another recording."""

    def moved(self):
        connection = FakeSglx()
        connection.data_dir = lambda: "D:/other"
        return connection

    def test_a_later_reply_from_another_directory_is_not_this_sessions(self):
        start = query_status(FakeSglx())
        status = query_status(self.moved(), baseline=start)
        assert (status.state, status.verified) == (SAVING, False)
        assert "'D:/other'" in status.reason and "'D:/SGL_DATA'" in status.reason
        assert status.identity() != start.identity()

    def test_without_a_baseline_any_reported_directory_is_accepted(self, tmp_path):
        # The recorder's drive path is never compared with the local share.
        status = query_status(self.moved(), share=tmp_path)
        assert status.verified and status.data_dir == "D:/other"

    def test_the_directory_changing_while_asked_is_not_mixed(self):
        class Moving(FakeSglx):
            def data_dir(self):
                self.queries += 1
                return f"D:/dir{self.queries}"

        status = query_status(Moving())
        assert (status.state, status.verified) == (UNAVAILABLE, False)
        assert "changed while it was being asked" in status.reason

    def test_the_session_writes_the_change(self, tmp_path, sglx):
        calls = []
        holder = {}

        def on_trial():
            calls.append(1)
            if len(calls) == 2:
                sglx.data_dir = lambda: "D:/other"
                recorder = holder["runner"]._recording
                deadline = time.monotonic() + 5.0
                while recorder.latest_status().verified and time.monotonic() < deadline:
                    time.sleep(0.005)

        holder["runner"] = session(tmp_path, verify="record", poll_s=0.005, on_trial=on_trial)
        holder["runner"].run()
        rows = next(run_dir_of(tmp_path).glob("*_events.csv")).read_text().splitlines()
        changes = [row for row in rows if "RECORDING_STATUS" in row]
        assert len(changes) == 1 and "D:/other" in changes[0]
        card = json.loads(next(run_dir_of(tmp_path).glob("*session.json")).read_text())
        assert card["recording"]["changes"] == 1
        assert card["recording"]["end"]["verified"] is False


class TestOnlyTheRecordingsOwnFilesAreSeen:
    def folder(self, tmp_path):
        folder = tmp_path / "monkeyA_day3_g0"
        folder.mkdir()
        return folder

    def monitor(self, tmp_path, connection=None):
        connection = connection or FakeSglx()
        return RecordingMonitor(lambda: connection, 60.0, share=tmp_path), connection

    def test_a_notes_file_is_not_the_recording(self, tmp_path):
        notes = self.folder(tmp_path) / "monkeyA_day3_g0_t0.notes.txt"
        notes.write_bytes(b"x" * 10)
        monitor, _ = self.monitor(tmp_path)
        first = monitor.poll_once()
        assert first.files["binaries"] == [] and first.files["metadata"] == 0
        notes.write_bytes(b"x" * 500)
        assert "growing" not in monitor.poll_once().files

    def test_metadata_is_counted_apart_and_never_grows_anything(self, tmp_path):
        meta = self.folder(tmp_path) / "monkeyA_day3_g0_t0.nidq.meta"
        meta.write_bytes(b"x")
        monitor, _ = self.monitor(tmp_path)
        assert monitor.poll_once().files == {
            "looked": True,
            "run_folder_found": True,
            "binaries": [],
            "metadata": 1,
        }
        meta.write_bytes(b"x" * 99)
        assert "growing" not in monitor.poll_once().files

    @pytest.mark.parametrize(
        "name",
        ["nidq.bin", "imec0.ap.bin", "imec12.lf.bin", "obx0.obx.bin"],
    )
    def test_each_stream_binary_is_recognised(self, tmp_path, name):
        (self.folder(tmp_path) / f"monkeyA_day3_g0_t0.{name}").write_bytes(b"x")
        status = query_status(FakeSglx(), share=tmp_path)
        assert status.files["binaries"] == [{"file": f"monkeyA_day3_g0_t0.{name}", "bytes": 1}]

    @pytest.mark.parametrize("name", ["nidq.bin.bak", "nidq.binx", "exported.nidq.bin", "bin"])
    def test_other_names_are_not(self, tmp_path, name):
        (self.folder(tmp_path) / f"monkeyA_day3_g0_t0.{name}").write_bytes(b"x")
        assert query_status(FakeSglx(), share=tmp_path).files["binaries"] == []

    def test_growth_is_of_the_same_file(self, tmp_path):
        folder = self.folder(tmp_path)
        (folder / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * 10)
        monitor, _ = self.monitor(tmp_path)
        monitor.poll_once()
        # A second binary appears, larger in total; the one seen twice did
        # not grow, and that is what is said.
        (folder / "monkeyA_day3_g0_t0.imec0.ap.bin").write_bytes(b"x" * 500)
        files = monitor.poll_once().files
        assert files["growing"] is False and files["grown"] == []
        (folder / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * 20)
        files = monitor.poll_once().files
        assert files["growing"] is True and files["grown"] == ["monkeyA_day3_g0_t0.nidq.bin"]

    def test_no_comparison_across_another_reported_recording(self, tmp_path):
        folder = self.folder(tmp_path)
        (folder / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * 10)
        monitor, connection = self.monitor(tmp_path)
        monitor.poll_once()
        (folder / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * 20)
        connection.data_dir = lambda: "D:/other"
        assert "growing" not in monitor.poll_once().files

    def test_no_comparison_across_triggers(self, tmp_path):
        folder = self.folder(tmp_path)
        (folder / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * 10)
        (folder / "monkeyA_day3_g0_t1.nidq.bin").write_bytes(b"x" * 99)
        monitor, connection = self.monitor(tmp_path)
        monitor.poll_once()
        connection.trigger = 1
        assert "growing" not in monitor.poll_once().files

    def test_growth_never_changes_what_the_recorder_said(self, tmp_path):
        (self.folder(tmp_path) / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x")
        monitor, connection = self.monitor(tmp_path)
        monitor.poll_once()
        status = monitor.poll_once()
        assert status.files["growing"] is False and status.verified
        connection.saving = False
        (tmp_path / "monkeyA_day3_g0" / "monkeyA_day3_g0_t0.nidq.bin").write_bytes(b"x" * 9)
        assert not monitor.poll_once().verified

    def test_no_share_is_no_obstacle(self):
        monitor = RecordingMonitor(FakeSglx, 60.0)
        status = monitor.poll_once()
        assert status.verified and status.files is None


class TestGrowthIsOfTheVerySameFile:
    """Review of #318: a file of the same name is not the same file."""

    NAME = "monkeyA_day3_g0_t0.nidq.bin"

    def start(self, tmp_path, content=b"a"):
        folder = tmp_path / "monkeyA_day3_g0"
        folder.mkdir()
        (folder / self.NAME).write_bytes(content)
        connection = FakeSglx()
        monitor = RecordingMonitor(lambda: connection, 60.0, share=tmp_path)
        monitor.poll_once()
        return folder, monitor

    def test_an_append_in_place_is_growth(self, tmp_path):
        folder, monitor = self.start(tmp_path)
        with (folder / self.NAME).open("ab") as handle:
            handle.write(b"more")
        files = monitor.poll_once().files
        assert files["growing"] is True
        assert files["grown"] == [self.NAME] and files["compared"] == 1

    def test_an_untouched_file_is_not_growing(self, tmp_path):
        _, monitor = self.start(tmp_path)
        files = monitor.poll_once().files
        assert files["growing"] is False and files["grown"] == []

    def test_a_moved_file_and_a_larger_namesake_elsewhere_is_not_growth(self, tmp_path):
        folder, monitor = self.start(tmp_path)
        (folder / self.NAME).rename(folder / "set_aside.bin")
        (folder / "probe").mkdir()
        (folder / "probe" / self.NAME).write_bytes(b"bb")
        files = monitor.poll_once().files
        assert files["binaries"] == [{"file": f"probe/{self.NAME}", "bytes": 2}]
        assert "growing" not in files and "grown" not in files

    def test_a_larger_replacement_at_the_same_place_is_not_growth(self, tmp_path):
        folder, monitor = self.start(tmp_path)
        other = folder / "incoming"
        other.write_bytes(b"a" + b"b" * 9)  # even with the same first byte
        os.replace(other, folder / self.NAME)
        files = monitor.poll_once().files
        assert files["binaries"] == [{"file": self.NAME, "bytes": 10}]
        assert "growing" not in files

    def test_a_rewrite_in_place_with_other_content_is_not_growth(self, tmp_path):
        folder, monitor = self.start(tmp_path, b"first recording")
        (folder / self.NAME).write_bytes(b"another, longer recording")  # same inode
        assert "growing" not in monitor.poll_once().files

    def test_a_file_that_shrank_is_not_compared(self, tmp_path):
        folder, monitor = self.start(tmp_path, b"aaaa")
        (folder / self.NAME).write_bytes(b"aa")
        assert "growing" not in monitor.poll_once().files

    def test_a_filesystem_without_inodes_shows_no_continuity(self, tmp_path, monkeypatch):
        folder, monitor = self.start(tmp_path)
        real = os.fstat

        def no_inode(fd):
            found = real(fd)
            return os.stat_result((found.st_mode, 0, *tuple(found)[2:10]))

        monkeypatch.setattr(os, "fstat", no_inode)
        monitor.poll_once()
        with (folder / self.NAME).open("ab") as handle:
            handle.write(b"more")
        assert "growing" not in monitor.poll_once().files

    def test_namesakes_in_two_folders_are_both_said_and_kept_apart(self, tmp_path):
        folder = tmp_path / "monkeyA_day3_g0"
        for probe, content in (("a", b"x"), ("b", b"yyy")):
            (folder / probe).mkdir(parents=True)
            (folder / probe / self.NAME).write_bytes(content)
        monitor = RecordingMonitor(FakeSglx, 60.0, share=tmp_path)
        assert monitor.poll_once().files["binaries"] == [
            {"file": f"a/{self.NAME}", "bytes": 1},
            {"file": f"b/{self.NAME}", "bytes": 3},
        ]
        with (folder / "b" / self.NAME).open("ab") as handle:
            handle.write(b"y")
        files = monitor.poll_once().files
        assert files["grown"] == [f"b/{self.NAME}"] and files["compared"] == 2

    def test_nothing_internal_or_absolute_is_written(self, tmp_path):
        folder, monitor = self.start(tmp_path)
        with (folder / self.NAME).open("ab") as handle:
            handle.write(b"more")
        status = monitor.poll_once()
        inode = (folder / self.NAME).stat().st_ino
        written = json.dumps(status.to_dict())
        assert str(tmp_path) not in written and tmp_path.name not in written
        assert str(inode) not in written and "inode" not in written and "head" not in written
        assert set(status.to_dict()["files_on_share"]) == {
            "looked",
            "run_folder_found",
            "binaries",
            "metadata",
            "growing",
            "grown",
            "compared",
        }

    def test_growth_stays_advisory(self, tmp_path):
        folder, monitor = self.start(tmp_path)
        (folder / self.NAME).rename(folder / "set_aside.bin")
        status = monitor.poll_once()
        assert status.verified and status.files["binaries"] == []
