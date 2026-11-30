"""The TRACKPixx3's recording through the schedule calls (scientific review
1.4: B2-20).

The samples are read from the device's ring with ``TPxReadTPxData`` and
written by alhazen in the device's own CSV layout, and the run's report
says how many there are, how many are missing and whether the ring was
overwritten. The device is tests/fake_sdk.py: a ring that fills at 2 kHz on
a clock of its own. Nothing here has run on hardware.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from test_analysis_viewpixx import FIXTURES, write_snapshot

from alhazen.analysis.io.viewpixx import (
    REAL_HEADER,
    event_times,
    read_gaze_report,
    read_run,
    read_run_binocular,
    sample_continuity,
)
from alhazen.analysis.saccades import SaccadeParams, viewpixx_onsets
from alhazen.config.models import EyeTrackerConfig
from alhazen.data.journal import GAZE_COLUMNS, RunJournal, read_journal
from alhazen.devices.eyetracker import ViewPixxTracker
from alhazen.devices.eyetracker import trackpixx_recording as recording_module
from alhazen.devices.eyetracker import viewpixx as viewpixx_module
from alhazen.devices.eyetracker.trackpixx_recording import CSV_HEADER, Continuity
from alhazen.errors import TrackerError
from alhazen.testing import FakeClock
from fake_sdk import FakeTrackPixx, install_fake_pypixxlib, per_eye
from support import SCREEN

OFFSET_S = 8000.0
PERIOD_S = 0.0005
FRAME_S = 1.0 / 120.0


@pytest.fixture
def device(monkeypatch) -> FakeTrackPixx:
    return install_fake_pypixxlib(monkeypatch)


def rig(device: FakeTrackPixx, clock: FakeClock, **cfg) -> ViewPixxTracker:
    """A configured tracker on a device whose clock runs with the session's,
    8000 s ahead, so the ring fills at 2 kHz of session time."""
    device.libdpx.device_clock = lambda: OFFSET_S + clock.now()
    # Each register refresh takes a millisecond of session time.
    device.libdpx.after_latch = lambda: clock.advance(0.001)
    device.libdpx.sample_lag = 0.002
    # pypixxlib's TRACKPixx3.getTime(): a register refresh, then the time.
    device.getTime = lambda: (  # type: ignore[method-assign]
        device.libdpx.DPxUpdateRegCache(),
        device.libdpx.DPxGetTime(),
    )[1]
    device.positions = per_eye(right=(-40.0, 10.0), left=(100.0, 200.0))
    tracker = ViewPixxTracker(
        EyeTrackerConfig(backend="viewpixx", **cfg), None, SCREEN, clock, background_gaze=False
    )
    tracker.connect()
    tracker.configure(SCREEN, clock)
    return tracker


def trial(tracker: ViewPixxTracker, clock: FakeClock, index: int, seconds: float = 0.5) -> None:
    tracker.start_trial(index, "attempt 1")
    for frame in range(int(round(seconds / FRAME_S))):
        if frame == 10:
            tracker.send_event_message(
                "stim_on", trial_index=index, event_index=index, event_t=clock.now()
            )
        tracker.get_gaze()
        clock.advance(FRAME_S)
    tracker.send_message("trial_end")
    tracker.stop_trial()
    clock.advance(0.3)


def finish(tracker: ViewPixxTracker, tmp_path: Path) -> dict:
    tracker.shutdown(tmp_path / "run.edf")
    return json.loads((tmp_path / "run_gaze-report.json").read_text())


def timestamps(tmp_path: Path) -> np.ndarray:
    return pd.read_csv(tmp_path / "run_gaze.csv")["Timestamp"].to_numpy(dtype=float)


class TestContinuity:
    def run_of(self, start: float, count: int) -> np.ndarray:
        return start + PERIOD_S * np.arange(count)

    def test_an_unbroken_run_has_its_count_its_period_and_no_gaps(self):
        continuity = Continuity()
        keep = continuity.accept(self.run_of(8000.0, 2000))
        summary = continuity.summary()
        assert keep.all()
        assert summary["frames_written"] == 2000
        assert summary["rate_hz"] == pytest.approx(2000.0)
        assert (summary["gaps"], summary["lost_samples"]) == (0, 0)
        assert summary["segments"][0]["expected_frames"] == 2000

    def test_missing_samples_are_counted_from_the_timestamps(self):
        t = self.run_of(8000.0, 2000)
        t[1000:] += 7 * PERIOD_S  # seven samples the device never wrote
        continuity = Continuity()
        continuity.accept(t)
        summary = continuity.summary()
        assert (summary["gaps"], summary["lost_samples"]) == (1, 7)
        (gap,) = summary["gap_list"]
        assert gap["missing"] == 7 and gap["step_ms"] == pytest.approx(4.0)
        assert gap["after_device_time_s"] == pytest.approx(t[999])
        assert summary["segments"][0]["expected_frames"] == 2007

    def test_a_gap_between_two_drains_is_a_gap(self):
        continuity = Continuity()
        continuity.accept(self.run_of(8000.0, 1000))
        continuity.accept(self.run_of(8000.0 + 1003 * PERIOD_S, 1000))
        assert (continuity.n_gaps, continuity.lost) == (1, 3)

    def test_a_frame_with_no_time_or_out_of_order_is_left_out_and_counted(self):
        t = self.run_of(8000.0, 200)
        t[50] = 0.0  # memory the device never wrote
        t[120] = t[100]  # an old frame where a new one should be
        continuity = Continuity()
        keep = continuity.accept(t)
        assert np.flatnonzero(~keep).tolist() == [50, 120]
        assert (continuity.invalid, continuity.out_of_order) == (1, 1)
        assert np.all(np.diff(t[keep]) > 0)

    def test_a_recording_stopped_on_purpose_is_a_new_segment_not_a_loss(self):
        continuity = Continuity()
        continuity.accept(self.run_of(8000.0, 1000))
        continuity.new_segment("re-armed: calibration")
        continuity.accept(self.run_of(8030.0, 1000))  # half a minute of calibration
        summary = continuity.summary()
        assert summary["lost_samples"] == 0
        assert [s["frames"] for s in summary["segments"]] == [1000, 1000]
        assert summary["segments"][1]["reason"] == "re-armed: calibration"


class TestTheScheduleRecording:
    def test_the_file_has_the_devices_own_header(self, device, tmp_path):
        assert CSV_HEADER == REAL_HEADER
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        trial(tracker, clock, 1)
        finish(tracker, tmp_path)
        first = (tmp_path / "run_gaze.csv").read_text().splitlines()[0]
        assert first == ",".join(REAL_HEADER)
        # Not through the writer pypixxlib prints is not implemented.
        assert device.drains == 0 and device.recording_folder is None

    def test_the_sample_count_matches_the_rate_with_no_gaps(self, device, tmp_path):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        for index in range(1, 6):
            trial(tracker, clock, index)
        report = finish(tracker, tmp_path)["recording"]
        t = timestamps(tmp_path)
        assert report["path"] == "schedule"
        assert report["frames_written"] == len(t)
        assert report["rate_hz"] == pytest.approx(2000.0)
        assert (report["gaps"], report["lost_samples"]) == (0, 0)
        # Every sample from the first to the last, once.
        assert len(t) == int(round((t[-1] - t[0]) / PERIOD_S)) + 1
        assert report["segments"][0]["expected_frames"] == len(t)
        assert np.allclose(np.diff(t), PERIOD_S, atol=1e-9)
        assert report["overflows"] == [] and report["problems"] == []
        assert report["drains"] >= 5

    def test_the_run_reads_like_any_other_recording(self, device, tmp_path):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        for index in range(1, 4):
            trial(tracker, clock, index)
        finish(tracker, tmp_path)
        write_snapshot(tmp_path)

        run = read_run(tmp_path)

        assert run.eye == "left"
        assert run.sample_rate_hz == pytest.approx(2000.0)
        assert run.samples["tracked"].all()
        # The session clock is the device's less 8000 s. The offline fit
        # still pairs each mark's device time with the session clock read
        # after the device answered (session_time_s), so its times are late
        # by the return leg of the round trip, a millisecond here. The mark's
        # session_before_s brackets it; which to fit to is not chosen here.
        late = run.samples["t_session"] - (run.samples["t_device"] - OFFSET_S)
        assert np.allclose(late, 0.001, atol=1e-6)
        assert run.trial_spans()["trial_index"].tolist() == [1, 2, 3]
        left = pd.read_csv(tmp_path / "run_gaze.csv")
        assert (left["\tLeft Screen X"] == 100.0).all()
        assert (left[" Right Screen X"] == -40.0).all()

    def test_samples_the_device_never_wrote_are_counted_and_the_session_goes_on(
        self, device, tmp_path, caplog
    ):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        trial(tracker, clock, 1)
        tracker.start_trial(2, "attempt 1")
        tracker.get_gaze()
        device.libdpx.skip_frames(12)
        for _ in range(30):
            clock.advance(FRAME_S)
            tracker.get_gaze()
        with caplog.at_level(logging.WARNING):
            tracker.stop_trial()  # no raise: a count, not a fault
        trial(tracker, clock, 3)
        report = finish(tracker, tmp_path)["recording"]
        assert (report["gaps"], report["lost_samples"]) == (1, 12)
        assert report["gap_list"][0]["missing"] == 12
        assert "missing 12 samples (6.0 ms)" in caplog.text
        assert sample_continuity(tmp_path)["lost_samples"] == 12

    def test_a_ring_overwritten_before_it_was_drained_is_reported(self, device, tmp_path, caplog):
        # A ring of 400 frames (0.2 s), and a second without a drain.
        device.buffer_size = 400 * device.libdpx.frame_bytes
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        tracker.start_trial(1, "attempt 1")
        for _ in range(120):
            tracker.get_gaze()
            clock.advance(FRAME_S)
        with caplog.at_level(logging.WARNING):
            tracker.stop_trial()
        report = finish(tracker, tmp_path)["recording"]
        (overflow,) = report["overflows"]
        assert overflow["lost_samples"] == report["lost_samples"] > 1500
        assert report["ring"]["capacity_frames"] == 400
        assert "the ring was overwritten before it was drained" in caplog.text
        # What is in the file is still in order, and the loss is in it as a
        # gap an analysis can see.
        t = timestamps(tmp_path)
        assert np.all(np.diff(t) > 0)
        assert sample_continuity(tmp_path)["lost_samples"] == report["lost_samples"]

    def test_a_ring_that_wraps_between_drains_loses_nothing(self, device, tmp_path):
        device.buffer_size = 400 * device.libdpx.frame_bytes
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        for index in range(1, 13):
            tracker.start_trial(index, "attempt 1")
            for _ in range(12):  # a tenth of a second between drains
                tracker.get_gaze()
                clock.advance(FRAME_S)
            tracker.stop_trial()
        report = finish(tracker, tmp_path)["recording"]
        t = timestamps(tmp_path)
        assert report["ring"]["wraps"] >= 5
        assert (report["gaps"], report["lost_samples"]) == (0, 0)
        assert len(t) == int(round((t[-1] - t[0]) / PERIOD_S)) + 1
        # No read ran past the end of the ring.
        base, size = device.buffer_base_addr, device.buffer_size
        for addr, frames in device.libdpx.ram_reads:
            assert base <= addr and addr + frames * device.libdpx.frame_bytes <= base + size

    def test_a_long_stretch_is_read_in_pieces(self, device, tmp_path, monkeypatch):
        monkeypatch.setattr(recording_module, "READ_CHUNK_FRAMES", 100)
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        trial(tracker, clock, 1, seconds=1.0)
        report = finish(tracker, tmp_path)["recording"]
        assert max(frames for _, frames in device.libdpx.ram_reads) == 100
        assert report["lost_samples"] == 0 and report["frames_written"] > 2000

    def test_a_ring_another_call_moved_is_rearmed_and_the_break_is_on_record(
        self, device, tmp_path, caplog
    ):
        # What the device's own calibration call does: free-run off, the
        # ring re-pointed. The time it was off is not a loss of samples.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        trial(tracker, clock, 1)
        device.libdpx.freerun = False
        device.libdpx.buffer_base = 0
        clock.advance(20.0)
        with caplog.at_level(logging.WARNING):
            tracker.start_trial(2, "attempt 1")
        assert device.libdpx.freerun
        assert device.libdpx.buffer_base == device.buffer_base_addr
        tracker.stop_trial()
        trial(tracker, clock, 3)
        report = finish(tracker, tmp_path)["recording"]
        assert report["rearms"] == ["free-run sampling is off"]
        assert [s["reason"] for s in report["segments"]] == [
            "start",
            "re-armed: free-run sampling is off",
        ]
        assert report["lost_samples"] == 0
        assert all(s["frames"] == s["expected_frames"] for s in report["segments"])


class TestRefusedBeforeTheSession:
    def configure(self, device) -> ViewPixxTracker:
        tracker = ViewPixxTracker(
            EyeTrackerConfig(backend="viewpixx"), None, SCREEN, FakeClock(), background_gaze=False
        )
        tracker.connect()
        tracker.configure(SCREEN, tracker._clock)
        return tracker

    def test_a_pypixxlib_without_the_schedule_calls(self, device, monkeypatch):
        monkeypatch.setattr(device.libdpx, "TPxReadTPxData", None)
        with pytest.raises(TrackerError) as refused:
            self.configure(device)
        assert "this pypixxlib has no TPxReadTPxData" in str(refused.value)
        assert "eyetracker.recording_path: legacy_csv" in str(refused.value)

    def test_a_device_that_writes_nothing_into_the_ring(self, device, monkeypatch):
        monkeypatch.setattr(viewpixx_module, "RECORDING_PROBE_S", 0.05)
        monkeypatch.setattr(device.libdpx, "_sample_frames", lambda: None)
        with pytest.raises(TrackerError, match="wrote 0 frames into the ring") as refused:
            self.configure(device)
        assert "recording_path: legacy_csv" in str(refused.value)

    def test_frames_that_are_not_on_the_devices_clock(self, device, monkeypatch):
        read = device.libdpx.TPxReadTPxData

        def other_clock(addr, frames=-1):
            answer = read(addr, frames)
            answer[0] = [v + 5000.0 if i % 22 == 0 else v for i, v in enumerate(answer[0])]
            return answer

        monkeypatch.setattr(device.libdpx, "TPxReadTPxData", other_clock)
        with pytest.raises(TrackerError, match="is not the device's clock"):
            self.configure(device)

    def test_a_schedule_the_library_refuses(self, device):
        device.libdpx.raise_on["TPxSetupSchedule"] = Exception(
            "Specified buffer size exceeds Datapixx RAM."
        )
        with pytest.raises(TrackerError, match="exceeds Datapixx RAM") as refused:
            self.configure(device)
        assert "recording_path: legacy_csv" in str(refused.value)

    def test_the_legacy_path_still_records_when_asked_for(self, device, tmp_path, caplog):
        clock = FakeClock(start=10.0)
        with caplog.at_level(logging.WARNING):
            tracker = rig(device, clock, recording_path="legacy_csv")
        assert "lost samples and ring overflow are not counted on this path" in caplog.text
        trial(tracker, clock, 1)
        report = finish(tracker, tmp_path)
        assert device.drains == 2 and device.libdpx.ram_reads == []
        assert "drain 1" in (tmp_path / "run_gaze.csv").read_text()
        assert report["recording"]["path"] == "legacy_csv"
        assert "lost_samples" not in report["recording"]


class TestARunningSessionIsNotAborted:
    def test_a_read_that_returns_the_wrong_count_is_recorded_and_skipped(
        self, device, tmp_path, caplog
    ):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        trial(tracker, clock, 1)
        read = device.libdpx.TPxReadTPxData
        device.libdpx.TPxReadTPxData = lambda addr, frames=-1: [[0.0] * 7, addr, 0, 0, frames]
        tracker.start_trial(2, "attempt 1")
        clock.advance(0.2)
        with caplog.at_level(logging.ERROR):
            tracker.stop_trial()  # recorded, not raised
        device.libdpx.TPxReadTPxData = read
        trial(tracker, clock, 3)
        report = finish(tracker, tmp_path)["recording"]
        (problem,) = report["problems"]
        assert "TPxReadTPxData returned 7 numbers" in problem and problem in caplog.text
        # The frames not read are missing from the file, and counted there.
        assert report["lost_samples"] > 300
        assert np.all(np.diff(timestamps(tmp_path)) > 0)

    def test_a_file_that_cannot_be_written_is_recorded_and_the_session_goes_on(
        self, device, tmp_path, caplog
    ):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        recorder = tracker._recorder
        good = recorder.path
        tracker.start_trial(1, "attempt 1")
        clock.advance(0.2)
        recorder.path = tmp_path / "gone" / "samples.csv"
        with caplog.at_level(logging.ERROR):
            tracker.stop_trial()
        recorder.path = good
        trial(tracker, clock, 2)
        report = finish(tracker, tmp_path)["recording"]
        assert "could not be written to the file" in report["problems"][0]
        assert "could not be written" in caplog.text

    def test_a_device_that_stops_answering_the_drain_is_still_a_device_fault(self, device):
        # Not bookkeeping: the device is gone. As on the old path, the drain
        # raises unless the trial already ended as a dropout.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        tracker.start_trial(1, "attempt 1")
        device.libdpx.unplug()
        with pytest.raises(TrackerError, match="did not answer the drain"):
            tracker.stop_trial()

    def test_after_a_dropout_the_failed_drain_is_logged_not_raised(self, device, caplog):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        tracker.start_trial(1, "attempt 1")
        device.libdpx.unplug()
        clock.advance(0.2)
        assert tracker.recording_fault() is not None
        with caplog.at_level(logging.ERROR):
            tracker.stop_trial()
        assert "could not be saved after this trial's dropout" in caplog.text

    def test_a_report_that_cannot_be_written_does_not_keep_the_samples_back(
        self, device, tmp_path, monkeypatch, caplog
    ):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        trial(tracker, clock, 1)
        monkeypatch.setattr(tracker, "timing_report", lambda: {"bad": object()})
        with caplog.at_level(logging.ERROR):
            tracker.shutdown(tmp_path / "run.edf")
        assert (tmp_path / "run_gaze.csv").exists()
        assert (tmp_path / "run_gaze-messages.csv").exists()
        assert "report" in caplog.text and "could not be written" in caplog.text


class TestExistingRecordingsStillRead:
    def test_a_recording_the_devices_own_writer_made(self, tmp_path):
        for path in FIXTURES.glob("*.csv"):
            shutil.copy(path, tmp_path / path.name)
        write_snapshot(tmp_path)
        assert len(read_run(tmp_path).samples) == 40
        # It has no report; its continuity is still there to be counted.
        assert read_gaze_report(tmp_path) is None
        summary = sample_continuity(tmp_path)
        assert summary["frames_written"] == 40
        assert summary["rate_hz"] == pytest.approx(2000.0, rel=1e-3)
        assert (summary["gaps"], summary["lost_samples"]) == (0, 0)

    def test_it_reads_through_every_reader(self, tmp_path):
        # The fixture is a run of September 2026: pypixxlib's CSV, and a
        # message file of three columns (no marks, no bracket, no fit).
        for path in FIXTURES.glob("*.csv"):
            shutil.copy(path, tmp_path / path.name)
        write_snapshot(tmp_path)
        header = next(tmp_path.glob("*_gaze-messages.csv")).read_text().splitlines()[0]
        assert header == "device_time_s,session_time_s,message"

        run = read_run(tmp_path)
        both = read_run_binocular(tmp_path)
        assert len(run.samples) == len(both.samples) == 40
        assert np.isfinite(run.samples["t_session"]).all()
        assert run.trial_spans()["trial_index"].tolist() == [1, 2]
        events = event_times(run.messages, "FIX_ON")
        assert len(events) == 2 and set(events["time_base"]) == {"message"}
        onsets = viewpixx_onsets(
            run, "FIX_ON", params=SaccadeParams(blink_pad_s=0.0), span_s=(-0.005, 0.005)
        )
        assert len(onsets) == 2
        assert sample_continuity(tmp_path)["frames_written"] == 40

    def test_a_journal_from_before_the_time_base_columns_reads(self, tmp_path):
        # Nine values a record, as review 1.3 wrote them.
        path = tmp_path / "old_journal.jsonl"
        journal = RunJournal(path)
        journal.gaze(0, [[1, 0, 10.0, 9.996, True, 12.5, -3.0, 0.0, 0.0]])
        journal.close()
        (record,) = read_journal(path).gaze
        assert len(record) == len(GAZE_COLUMNS)
        named = dict(zip(GAZE_COLUMNS, record, strict=True))
        assert named["t_sample"] == 9.996
        assert named["time_base"] is None and named["t_read"] is None

    def test_a_new_runs_report_is_read_beside_it(self, device, tmp_path):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        trial(tracker, clock, 1)
        finish(tracker, tmp_path)
        report = read_gaze_report(tmp_path)
        assert report is not None and report["schema_version"] == 1
        assert report["recording"]["frames_written"] == len(timestamps(tmp_path))
        assert report["sample_time"]["samples_on_device_time"] > 0
