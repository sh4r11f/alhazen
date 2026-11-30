"""Review 2.3: the drift limit and what a drift correction records, the
offline readers applying the corrections a session had in force, and the
EyeLink's commands, EDF transfer and Host file name being checked.

Synthetic throughout: the scripted tracker of test_eyetracker_procedures,
the run builder of test_analysis_viewpixx, the simulated Host PC of
fake_sdk.
"""

from __future__ import annotations

import json
import logging

import numpy as np
import pandas as pd
import pytest
from test_analysis_viewpixx import PX_PER_DEG, RunBuilder
from test_eyetracker_procedures import Rig

from alhazen.analysis.io.drift import correction_at, correction_timeline
from alhazen.analysis.io.eyelink import EyeLinkRecording
from alhazen.analysis.io.viewpixx import read_run
from alhazen.config.models import DevicesConfig, DisplayConfig, EyeTrackerConfig, RigConfig
from alhazen.devices.eyetracker import host_file_marker, make_tracker
from alhazen.devices.eyetracker.eyelink import (
    EyeLinkCommandError,
    EyeLinkDataFileError,
    EyeLinkTracker,
    HostFileNotRecovered,
)
from alhazen.errors import DataError, TrackerError
from alhazen.session import checks
from alhazen.testing import FakeClock
from fake_sdk import FakeEyeLinkHost, install_fake_pylink
from support import MONITOR, SCREEN

# ----------------------------------------------------------------------
# The drift limit
# ----------------------------------------------------------------------


class TestTheDriftLimit:
    def test_left_out_it_is_the_accuracy_limit(self):
        cfg = EyeTrackerConfig(backend="eyelink")
        assert cfg.drift_max_deg is None
        assert cfg.drift_limit_deg == cfg.accuracy_max_deg == 1.0
        assert cfg.drift_limit_rule == "default accuracy_max_deg"

    def test_it_follows_the_rigs_own_accuracy_limit(self):
        cfg = EyeTrackerConfig(backend="eyelink", accuracy_max_deg=0.75)
        assert cfg.drift_limit_deg == 0.75

    def test_a_number_written_on_the_rig_means_what_it_did(self):
        cfg = EyeTrackerConfig(backend="eyelink", drift_max_deg=3.0)
        assert cfg.drift_limit_deg == 3.0
        assert cfg.drift_limit_rule == "drift_max_deg"

    def test_an_offset_over_the_default_limit_is_refused_with_recalibrate(self):
        rig = Rig()
        rig.subject.offset_px = (SCREEN.deg2px(1.5), 0.0)
        rig.experimenter.press(0.3, "space")
        result = rig.drift_correct()
        assert not result.applied
        assert result.max_deg == 1.0
        assert "recalibrate" in result.note
        assert "1° drift limit" in result.note
        assert rig.correction.offset == (0.0, 0.0)

    def test_the_same_offset_is_applied_on_a_rig_that_keeps_three_degrees(self):
        rig = Rig(drift_max_deg=3.0)
        rig.subject.offset_px = (SCREEN.deg2px(1.5), 0.0)
        rig.experimenter.press(0.3, "space")
        assert rig.drift_correct().applied

    def test_the_event_states_the_limit_rule_and_the_correction_in_force(self):
        rig = Rig()
        rig.subject.offset_px = (SCREEN.deg2px(0.5), 0.0)
        rig.experimenter.press(0.3, "space")
        first = rig.drift_correct().payload()
        assert first["limit_rule"] == "default accuracy_max_deg"
        assert first["correction_px"] == pytest.approx([-SCREEN.deg2px(0.5), 0.0])
        assert first["t_result"] == rig.correction.t
        # A refused one states the correction too: the one still in force.
        rig.subject.offset_px = (SCREEN.deg2px(2.5), 0.0)
        rig.experimenter.press(rig.clock.now() + 0.3, "space")
        refused = rig.drift_correct().payload()
        assert refused["applied"] is False
        assert refused["correction_px"] == first["correction_px"]


# ----------------------------------------------------------------------
# The corrections' timeline
# ----------------------------------------------------------------------


def events_table(rows: list[tuple[str, float, dict]]) -> pd.DataFrame:
    return pd.DataFrame(
        [(0, name, t, json.dumps(payload)) for name, t, payload in rows],
        columns=["trial_index", "event", "t", "payload_json"],
    )


STATED = [
    ("CALIBRATION", 0.5, {"ok": True, "correction_reset": True, "t_result": 0.4}),
    (
        "DRIFT_CORRECTION",
        2.01,
        {
            "applied": True,
            "offset_px": [10.0, -4.0],
            "correction_px": [10.0, -4.0],
            "t_result": 2.0,
        },
    ),
    (
        "DRIFT_CORRECTION",
        3.01,
        {
            "applied": False,
            "offset_px": [90.0, 0.0],
            "correction_px": [10.0, -4.0],
            "t_result": 3.0,
        },
    ),
    (
        "DRIFT_CORRECTION",
        4.01,
        {"applied": True, "offset_px": [5.0, 0.0], "correction_px": [15.0, -4.0], "t_result": 4.0},
    ),
    ("CALIBRATION", 6.01, {"ok": True, "correction_reset": True, "t_result": 6.0}),
]

# The same session as a run recorded before 2.3 wrote it.
LEGACY = [
    ("CALIBRATION", 0.5, {"ok": True}),
    ("DRIFT_CORRECTION", 2.01, {"applied": True, "offset_px": [10.0, -4.0]}),
    ("DRIFT_CORRECTION", 3.01, {"applied": False, "offset_px": [90.0, 0.0]}),
    ("DRIFT_CORRECTION", 4.01, {"applied": True, "offset_px": [5.0, 0.0]}),
    ("CALIBRATION", 5.0, {"ok": False}),
    ("CALIBRATION", 6.01, {"ok": True}),
]


class TestTheTimeline:
    def test_stated_corrections_take_effect_when_they_were_applied(self):
        timeline = correction_timeline(events_table(STATED))
        assert timeline["t"].tolist() == [0.4, 2.0, 4.0, 6.0]
        assert timeline["dx_px"].tolist() == [0.0, 10.0, 15.0, 0.0]
        assert timeline["dy_px"].tolist() == [0.0, -4.0, -4.0, 0.0]
        assert timeline["stated"].all()

    def test_an_earlier_runs_events_are_added_up_as_the_session_added_them(self):
        timeline = correction_timeline(events_table(LEGACY))
        assert timeline["t"].tolist() == [0.5, 2.01, 4.01, 6.01]
        assert timeline["dx_px"].tolist() == [0.0, 10.0, 15.0, 0.0]
        assert not timeline["stated"].any()

    def test_the_correction_at_a_time_is_the_last_change_before_it(self):
        timeline = correction_timeline(events_table(STATED))
        dx, dy = correction_at(timeline, np.array([0.0, 1.99, 2.0, 3.5, 4.5, 7.0]))
        assert dx.tolist() == [0.0, 0.0, 10.0, 10.0, 15.0, 0.0]
        assert dy.tolist() == [0.0, 0.0, -4.0, -4.0, -4.0, 0.0]

    def test_a_run_with_no_events_has_no_corrections(self):
        assert len(correction_timeline(None)) == 0
        assert len(correction_timeline(pd.DataFrame())) == 0


# ----------------------------------------------------------------------
# The TRACKPixx3 reader
# ----------------------------------------------------------------------


def drifted_run(tmp_path, events: list[tuple[str, float, dict]] | None):
    builder = RunBuilder(tmp_path)
    for _ in range(3):
        builder.trial_of(gaze_px=(PX_PER_DEG * 1.0, 0.0))
    run_dir = builder.write()
    if events is not None:
        events_table(events).to_csv(
            run_dir / "sub-x01_ses-001_run-01_task-demo_20260101_events.csv", index=False
        )
    return run_dir


# Trials run 1.0-1.5, 1.8-2.3 and 2.6-3.1 s: a correction of half a degree
# left, a quarter up, from 2.0 s on.
ONE_CORRECTION = [
    (
        "DRIFT_CORRECTION",
        2.004,
        {
            "applied": True,
            "offset_px": [-PX_PER_DEG * 0.5, PX_PER_DEG * 0.25],
            "correction_px": [-PX_PER_DEG * 0.5, PX_PER_DEG * 0.25],
            "t_result": 2.0,
        },
    )
]


class TestTheTrackpixxReaderAppliesThem:
    def test_gaze_is_corrected_from_the_correction_on_and_raw_is_kept(self, tmp_path):
        recording = read_run(drifted_run(tmp_path, ONE_CORRECTION))
        samples = recording.samples
        before = samples[samples["t_session"] < 2.0]
        after = samples[samples["t_session"] >= 2.0]
        assert len(before) and len(after)
        assert before["x_dva"].to_numpy() == pytest.approx(1.0)
        assert after["x_dva"].to_numpy() == pytest.approx(0.5)
        assert after["y_dva"].to_numpy() == pytest.approx(0.25)
        # The device's own positions, on every row.
        assert samples["x_dva_raw"].to_numpy() == pytest.approx(1.0)
        assert samples["y_dva_raw"].to_numpy() == pytest.approx(0.0)
        assert recording.drift_applied
        assert len(recording.drift) == 1

    def test_every_row_records_the_offset_added_to_it(self, tmp_path):
        samples = read_run(drifted_run(tmp_path, ONE_CORRECTION)).samples
        assert set(samples[samples["t_session"] < 2.0]["drift_x_dva"]) == {0.0}
        after = samples[samples["t_session"] >= 2.0]
        assert after["drift_x_dva"].to_numpy() == pytest.approx(-0.5)
        assert after["drift_y_dva"].to_numpy() == pytest.approx(0.25)
        assert (samples["x_dva_raw"] + samples["drift_x_dva"]).to_numpy() == pytest.approx(
            samples["x_dva"].to_numpy()
        )

    def test_raw_can_be_asked_for_and_still_says_what_was_in_force(self, tmp_path):
        recording = read_run(drifted_run(tmp_path, ONE_CORRECTION), drift="raw")
        assert recording.samples["x_dva"].to_numpy() == pytest.approx(1.0)
        assert not recording.drift_applied
        assert len(recording.drift) == 1

    def test_a_run_from_before_2_3_is_corrected_from_its_own_events(self, tmp_path):
        legacy = [("DRIFT_CORRECTION", 2.004, {"applied": True, "offset_px": [-18.0, 0.0]})]
        samples = read_run(drifted_run(tmp_path, legacy)).samples
        after = samples[samples["t_session"] >= 2.004]
        assert after["x_dva"].to_numpy() == pytest.approx(1.0 - 18.0 / PX_PER_DEG)

    def test_a_run_without_corrections_reads_as_it_always_did(self, tmp_path):
        recording = read_run(drifted_run(tmp_path, []))
        assert recording.samples["x_dva"].to_numpy() == pytest.approx(1.0)
        assert (recording.samples["drift_x_dva"] == 0.0).all()
        assert not recording.drift_applied

    def test_a_run_directory_without_an_events_table_is_read_raw_and_said(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING):
            recording = read_run(drifted_run(tmp_path, None))
        assert recording.samples["x_dva"].to_numpy() == pytest.approx(1.0)
        assert "drift corrections cannot be read" in caplog.text

    def test_the_other_eye_is_not_given_the_tracked_eyes_correction(self, tmp_path):
        recording = read_run(drifted_run(tmp_path, ONE_CORRECTION), eye="right")
        assert not recording.drift_applied
        assert (recording.samples["drift_x_dva"] == 0.0).all()

    def test_an_unknown_choice_is_refused(self, tmp_path):
        with pytest.raises(DataError, match="drift must be"):
            read_run(drifted_run(tmp_path, []), drift="maybe")


# ----------------------------------------------------------------------
# The EyeLink reader
# ----------------------------------------------------------------------


def edf_recording(messages: list[tuple[float, str]]) -> EyeLinkRecording:
    times = np.arange(1000.0, 9000.0, 500.0)  # tracker ms
    return EyeLinkRecording(
        times_ms=times,
        gaze_x=np.full(times.shape, 960.0),
        gaze_y=np.full(times.shape, 540.0),
        pupil=np.full(times.shape, 1000.0),
        messages=messages,
        coordinates="gaze",
    )


class TestTheEyelinkReaderAppliesThem:
    # Tracker clock = session clock * 1000 + 1000 ms; each message was
    # written 10 ms after its event, and its tag says 10 ms.
    MESSAGES = [
        (1510.0, "calibration ## trial=0 event=1 offset_ms=10.000"),
        (3020.0, "drift_correction ## trial=0 event=2 offset_ms=10.000"),
        (4020.0, "drift_correction ## trial=0 event=3 offset_ms=10.000"),
        (5020.0, "drift_correction ## trial=0 event=4 offset_ms=10.000"),
        (7020.0, "calibration ## trial=0 event=5 offset_ms=10.000"),
    ]

    def test_the_corrections_are_placed_on_the_tracker_clock(self):
        corrected = edf_recording(self.MESSAGES).drift_corrected(events_table(STATED))
        # t_result 2.0 s is tracker 3000 ms: the event's 3010 less its 10 ms.
        assert corrected.timeline["t_ms"].tolist() == pytest.approx(
            [1400.0, 3000.0, 5000.0, 7000.0]
        )
        by_time = dict(zip(corrected.times_ms, corrected.offset_x_px, strict=True))
        assert by_time[2500.0] == 0.0
        assert by_time[3000.0] == 10.0
        assert by_time[4500.0] == 10.0
        assert by_time[5000.0] == 15.0
        assert by_time[7000.0] == 0.0

    def test_raw_is_kept_and_y_is_in_the_edfs_downward_pixels(self):
        recording = edf_recording(self.MESSAGES)
        corrected = recording.drift_corrected(events_table(STATED))
        at = corrected.times_ms == 4500.0
        assert corrected.x[at] == 970.0
        # The session's -4 px is 4 px down its y-up frame: +4 in the EDF's.
        assert corrected.y[at] == 544.0
        assert corrected.offset_y_px[at] == 4.0
        assert (corrected.x_raw == 960.0).all() and (corrected.y_raw == 540.0).all()
        assert (recording.gaze_x == 960.0).all()

    def test_messages_that_do_not_pair_with_the_events_are_refused(self):
        with pytest.raises(DataError, match="cannot be placed on the tracker clock"):
            edf_recording(self.MESSAGES[:2]).drift_corrected(events_table(STATED))

    def test_href_samples_are_refused(self):
        recording = edf_recording(self.MESSAGES)
        recording.coordinates = "href"
        with pytest.raises(DataError, match="screen pixels"):
            recording.drift_corrected(events_table(STATED))


# ----------------------------------------------------------------------
# EyeLink commands, the EDF and the Host PC's file name
# ----------------------------------------------------------------------


@pytest.fixture
def host_pylink(monkeypatch):
    return install_fake_pylink(monkeypatch, FakeClock(start=10.0))


def refusing(host_pylink, monkeypatch, **faults) -> None:
    """Every Host PC made from now on has these attributes set."""
    make = host_pylink.module.EyeLink

    def faulty(host_ip: str) -> FakeEyeLinkHost:
        host = make(host_ip)
        for name, value in faults.items():
            setattr(host, name, value)
        return host

    monkeypatch.setattr(host_pylink.module, "EyeLink", faulty)


def tracker_on(host_pylink, guard=None, **cfg) -> EyeLinkTracker:
    return EyeLinkTracker(
        EyeTrackerConfig(backend="eyelink", **cfg),
        None,
        SCREEN,
        host_pylink.clock,
        host_file_guard=guard,
    )


def eyelink_rig(tmp_path) -> RigConfig:
    return RigConfig(
        monitor=MONITOR,
        display=DisplayConfig(backend="simulated"),
        devices=DevicesConfig(eyetracker=EyeTrackerConfig(backend="eyelink")),
        data_root=tmp_path / "data",
    )


class TestSetupStopsWithANamedError:
    def test_a_command_the_host_refuses_stops_the_connect_and_is_named(
        self, host_pylink, monkeypatch
    ):
        refusing(host_pylink, monkeypatch, refused_commands={"add_file_preamble_text"})
        tracker = tracker_on(host_pylink)
        with pytest.raises(EyeLinkCommandError) as excinfo:
            tracker.connect()
        assert "add_file_preamble_text 'RECORDED BY alhazen'" in str(excinfo.value)
        assert "error code 1" in str(excinfo.value)
        assert host_pylink.hosts[-1].closed

    def test_a_send_that_answers_a_code_is_named_too(self, host_pylink, monkeypatch):
        tracker = tracker_on(host_pylink)
        tracker.connect()
        (host,) = host_pylink.hosts
        monkeypatch.setattr(host, "sendCommand", lambda text: 7)
        with pytest.raises(EyeLinkCommandError, match="'clear_screen 0'.*sendCommand code 7"):
            tracker._command("clear_screen 0")

    def test_a_file_name_the_host_will_not_open_stops_the_connect_and_is_named(
        self, host_pylink, monkeypatch
    ):
        refusing(host_pylink, monkeypatch, open_error=-1)
        tracker = tracker_on(host_pylink)
        with pytest.raises(EyeLinkDataFileError) as excinfo:
            tracker.connect()
        assert "'alhazen.EDF'" in str(excinfo.value)
        assert "openDataFile code -1" in str(excinfo.value)
        assert host_pylink.hosts[-1].closed

    def test_both_are_trackererrors_so_every_caller_that_caught_one_still_does(self):
        assert issubclass(EyeLinkCommandError, TrackerError)
        assert issubclass(HostFileNotRecovered, EyeLinkDataFileError)
        assert issubclass(EyeLinkDataFileError, TrackerError)

    @pytest.mark.parametrize(
        ("faults", "named"),
        [
            ({"refused_commands": {"add_file_preamble_text"}}, "add_file_preamble_text"),
            ({"open_error": -1}, "did not open data file 'alhazen.EDF'"),
        ],
    )
    def test_check_rig_fails_the_eyetracker_with_the_name(
        self, tmp_path, monkeypatch, faults, named
    ):
        clock = FakeClock(start=100.0)
        sdk = install_fake_pylink(monkeypatch, clock)
        refusing(sdk, monkeypatch, **faults)
        result = checks._check_eyetracker(eyelink_rig(tmp_path), clock=clock, sleep=clock.advance)
        assert not result.ok
        assert named in result.detail

    def test_a_host_that_does_not_answer_in_time_has_refused_nothing(
        self, host_pylink, monkeypatch, caplog
    ):
        monkeypatch.setattr("alhazen.devices.eyetracker.eyelink.COMMAND_REPLY_MS", 2)
        refusing(
            host_pylink, monkeypatch, refused_commands={"add_file_preamble_text"}, refused_code=1000
        )  # NO_REPLY
        tracker = tracker_on(host_pylink)
        with caplog.at_level(logging.WARNING):
            tracker.connect()
        assert tracker.command_failures[0][0].startswith("add_file_preamble_text")
        assert "no answer from the Host PC" in caplog.text


class TestARunningSessionCarriesOn:
    def test_a_refused_host_screen_command_is_recorded_not_raised(self, host_pylink, caplog):
        tracker = tracker_on(host_pylink)
        tracker.connect()
        (host,) = host_pylink.hosts
        host.refused_commands = {"record_status_message", "clear_screen"}
        with caplog.at_level(logging.WARNING):
            tracker.start_trial(1, "attempt 1")
        assert host.recording
        assert [command.split()[0] for command, _ in tracker.command_failures] == [
            "clear_screen",
            "record_status_message",
        ]
        assert "carrying on" in caplog.text


class TestTheTransferIsVerified:
    def recorded(self, host_pylink, guard=None) -> tuple[EyeLinkTracker, FakeEyeLinkHost]:
        tracker = tracker_on(host_pylink, guard)
        tracker.connect()
        host = host_pylink.hosts[-1]
        tracker.start_trial(1, "attempt 1")
        tracker.stop_trial()
        return tracker, host

    @pytest.mark.parametrize(
        ("transfer", "said"),
        [
            ("cancelled", "the transfer answered 0"),
            ("nothing", "does not exist"),
            ("partial", "a partial copy"),
        ],
    )
    def test_a_transfer_that_returns_without_the_file_is_an_error(
        self, host_pylink, tmp_path, transfer, said
    ):
        tracker, host = self.recorded(host_pylink)
        host.transfer = transfer
        with pytest.raises(EyeLinkDataFileError) as excinfo:
            tracker.shutdown(tmp_path / "run.edf")
        assert said in str(excinfo.value)
        assert "'alhazen.EDF' was not retrieved" in str(excinfo.value)
        assert host.closed

    def test_a_whole_file_is_accepted(self, host_pylink, tmp_path, caplog):
        tracker, host = self.recorded(host_pylink)
        with caplog.at_level(logging.INFO):
            tracker.shutdown(tmp_path / "run.edf")
        assert (tmp_path / "run.edf").read_bytes() == host.edf_bytes
        assert "verified" in caplog.text

    def test_an_sdk_that_answers_nothing_is_held_to_the_file_on_disk(
        self, host_pylink, tmp_path, monkeypatch
    ):
        tracker, host = self.recorded(host_pylink)
        monkeypatch.setattr(host, "receiveDataFile", lambda source, destination: None)
        with pytest.raises(EyeLinkDataFileError, match="does not exist"):
            tracker.shutdown(tmp_path / "run.edf")


class TestTheHostFileNameIsNotReusedBeforeRecovery:
    def lost(self, host_pylink, tmp_path):
        guard = tmp_path / "data" / "eyelink" / "alhazen.EDF.on-host.json"
        tracker, host = TestTheTransferIsVerified().recorded(host_pylink, guard)
        host.transfer = "cancelled"
        destination = tmp_path / "run" / "run.edf"
        destination.parent.mkdir()
        with pytest.raises(EyeLinkDataFileError):
            tracker.shutdown(destination)
        return guard, destination

    def test_the_next_connect_is_refused_and_says_where_the_file_belongs(
        self, host_pylink, tmp_path
    ):
        guard, destination = self.lost(host_pylink, tmp_path)
        made = len(host_pylink.hosts)
        with pytest.raises(HostFileNotRecovered) as excinfo:
            tracker_on(host_pylink, guard).connect()
        message = str(excinfo.value)
        assert "'alhazen.EDF'" in message
        assert str(destination) in message
        assert str(guard) in message
        # Refused before the link was opened: nothing was replaced.
        assert len(host_pylink.hosts) == made

    def test_copying_the_file_to_its_run_clears_it(self, host_pylink, tmp_path):
        guard, destination = self.lost(host_pylink, tmp_path)
        destination.write_bytes(b"EDF copied by hand")
        tracker_on(host_pylink, guard).connect()
        assert host_pylink.hosts[-1].data_file == "alhazen.EDF"

    def test_a_retrieved_file_leaves_no_marker(self, host_pylink, tmp_path):
        guard = tmp_path / "eyelink" / "alhazen.EDF.on-host.json"
        tracker, _ = TestTheTransferIsVerified().recorded(host_pylink, guard)
        assert json.loads(guard.read_text())["state"] == "open"
        tracker.shutdown(tmp_path / "run.edf")
        assert not guard.exists()
        tracker_on(host_pylink, guard).connect()

    def test_a_session_that_never_closed_its_file_is_refused_too(self, host_pylink, tmp_path):
        guard = tmp_path / "eyelink" / "alhazen.EDF.on-host.json"
        TestTheTransferIsVerified().recorded(host_pylink, guard)  # and then the process died
        with pytest.raises(HostFileNotRecovered, match="has not closed it"):
            tracker_on(host_pylink, guard).connect()

    def test_a_check_that_asked_for_no_recording_leaves_none(self, host_pylink, tmp_path):
        guard = tmp_path / "eyelink" / "alhazen.EDF.on-host.json"
        tracker = tracker_on(host_pylink, guard)
        tracker.connect()
        tracker.shutdown(None)
        assert not guard.exists()

    def test_a_connect_that_failed_leaves_none(self, host_pylink, tmp_path, monkeypatch):
        guard = tmp_path / "eyelink" / "alhazen.EDF.on-host.json"
        refusing(host_pylink, monkeypatch, refused_commands={"add_file_preamble_text"})
        with pytest.raises(EyeLinkCommandError):
            tracker_on(host_pylink, guard).connect()
        assert not guard.exists()

    def test_a_tracker_built_without_a_data_root_keeps_no_marker(self, host_pylink, tmp_path):
        tracker = make_tracker(EyeTrackerConfig(backend="eyelink"), None, SCREEN, host_pylink.clock)
        tracker.connect()
        tracker.shutdown(None)

    def test_the_rigs_tracker_keeps_it_under_its_data_root(self, tmp_path):
        cfg = EyeTrackerConfig(backend="eyelink")
        assert host_file_marker(tmp_path, cfg) == tmp_path / "eyelink" / "alhazen.EDF.on-host.json"
        tracker = make_tracker(cfg, None, SCREEN, FakeClock(), data_root=tmp_path)
        assert tracker._host_file_guard == host_file_marker(tmp_path, cfg)
