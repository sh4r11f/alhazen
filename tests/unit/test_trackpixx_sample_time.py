"""The TRACKPixx3's sample time (scientific review 1.4: B2-07, B2-14, B2-15).

A gaze sample's time is the device's own timestamp for it, mapped to the
session clock by a running fit of the two clocks; a sample that is old by
that time is no position; a sample with no usable timestamp keeps its read
time and says so. Everything here is synthetic: the device is
tests/fake_sdk.py with a clock of its own, offset from the session's and
running at a slightly different rate, and a USB round trip that takes
session time.
"""

from __future__ import annotations

import csv
import json

import numpy as np
import pytest

from alhazen.config.models import EyeTrackerConfig
from alhazen.core.trial import InputFrame
from alhazen.devices.eyetracker import ViewPixxTracker
from alhazen.devices.eyetracker.protocol import (
    TIME_BASE_DEVICE_SAMPLE,
    TIME_BASE_FIRST_READ,
    TIME_BASE_READ,
    GazeSample,
)
from alhazen.devices.eyetracker.trackpixx_clock import (
    MAX_SKEW,
    RunningClockFit,
    SampleAgeLog,
)
from alhazen.session.builder import make_gaze_input_provider
from alhazen.session.recorder import GazeInputLog
from alhazen.testing import FakeClock
from fake_sdk import FakeTrackPixx, install_fake_pypixxlib, per_eye
from support import SCREEN

# The device's clock against the session's: 8000 s ahead and 40 ppm fast.
OFFSET_S = 8000.0
SKEW = 40e-6
# One USB round trip of the register refresh, split around the latch.
OUT_S = 0.0006
BACK_S = 0.0010


def device_time(session_t: float) -> float:
    return OFFSET_S + session_t * (1.0 + SKEW)


def session_time(device_t: float) -> float:
    return (device_t - OFFSET_S) / (1.0 + SKEW)


@pytest.fixture
def device(monkeypatch) -> FakeTrackPixx:
    return install_fake_pypixxlib(monkeypatch)


def rig(device: FakeTrackPixx, clock: FakeClock, *, lag_s: float | None = 0.003, **cfg):
    """A configured tracker on a device with its own clock and a round trip
    that takes session time; ``lag_s`` is how old the sample is, on the
    device's clock, at each refresh (None: the gaze call returns no time)."""
    libdpx = device.libdpx
    libdpx.device_clock = lambda: device_time(clock.now())
    libdpx.before_latch = lambda: clock.advance(OUT_S)
    libdpx.after_latch = lambda: clock.advance(BACK_S)
    libdpx.sample_lag = lag_s
    tracker = ViewPixxTracker(
        EyeTrackerConfig(backend="viewpixx", **cfg), None, SCREEN, clock, background_gaze=False
    )
    tracker.connect()
    tracker.configure(SCREEN, clock)
    return tracker


def new_sample(device: FakeTrackPixx, step: int) -> None:
    """A camera that measured the eye again: the values move."""
    device.libdpx.raw_positions = [0.01, 0.02, 0.03, 0.04 + 1e-6 * step]
    device.positions = per_eye(right=(0.0, 0.0), left=(100.0 + step % 500, 200.0))


class TestRunningClockFit:
    def test_before_any_pair_there_is_no_mapping(self):
        fit = RunningClockFit()
        assert fit.state is None and fit.to_session(8000.0) is None

    def test_one_pair_gives_the_offset_at_the_middle_of_its_bracket(self):
        fit = RunningClockFit()
        fit.add(8000.0, before=1.000, after=1.002)
        assert fit.state is not None and fit.state.mode == "offset"
        assert fit.to_session(8000.0) == pytest.approx(1.001)
        # Half the round trip is what the middle can be wrong by, and it is
        # in the record.
        assert fit.summary()["fit"]["latch_uncertainty_ms"] == pytest.approx(1.0)

    def test_the_rate_is_fitted_once_the_pairs_span_enough_time(self):
        fit = RunningClockFit()
        rng = np.random.default_rng(1)
        for t in np.arange(0.0, 30.0, 0.004):
            jitter = float(rng.uniform(0.0, 0.0004))
            fit.add(device_time(t), t - 0.0005 - jitter, t + 0.0005 + jitter)
        state = fit.state
        assert state is not None and state.mode == "line"
        assert state.slope == pytest.approx(1.0 / (1.0 + SKEW), abs=2e-6)
        for t in (5.0, 29.9, 31.0):
            assert fit.to_session(device_time(t)) == pytest.approx(t, abs=20e-6)

    def test_only_the_quickest_read_of_each_stretch_is_kept(self):
        # One read in five takes 20-40 ms on the rig. Its bracket is wide and
        # its middle says little; the quick read beside it is the one used.
        fit = RunningClockFit()
        for i, t in enumerate(np.arange(0.0, 20.0, 0.004)):
            if i % 5 == 0:
                # A slow read whose latch came early in the round trip.
                fit.add(device_time(t), t - 0.001, t + 0.030)
            else:
                fit.add(device_time(t), t - 0.0005, t + 0.0005)
        assert fit.state is not None
        assert fit.state.round_trip_s == pytest.approx(0.001, abs=1e-6)
        assert fit.to_session(device_time(19.0)) == pytest.approx(19.0, abs=20e-6)

    def test_a_rate_no_two_clocks_have_is_refused_and_counted(self):
        fit = RunningClockFit()
        for t in np.arange(0.0, 20.0, 0.25):
            fit.add(8000.0 + t * (1.0 + 5 * MAX_SKEW), t, t)
        assert fit.state is not None and fit.state.mode == "offset"
        assert fit.n_skew_refused > 0
        assert fit.summary()["rate_fits_refused"] == fit.n_skew_refused

    def test_a_device_clock_that_went_back_starts_the_fit_again(self):
        fit = RunningClockFit()
        for t in np.arange(0.0, 10.0, 0.25):
            fit.add(device_time(t), t, t)
        fit.add(12.0, 10.5, 10.5)  # power cycled: its clock restarted
        assert fit.n_resets == 1
        assert fit.to_session(12.0) == pytest.approx(10.5)

    def test_a_pair_that_cannot_be_one_is_left_out(self):
        fit = RunningClockFit()
        fit.add(float("nan"), 1.0, 1.001)
        fit.add(0.0, 1.0, 1.001)
        fit.add(8000.0, 1.002, 1.001)
        assert fit.state is None and fit.n_rejected == 3


class TestSampleAgeLog:
    def test_the_distribution_is_kept_as_a_histogram(self):
        ages = SampleAgeLog()
        for age_ms in [2.5] * 90 + [30.5] * 10:
            ages.note(age_ms / 1000)
        summary = ages.summary()
        assert summary["samples_on_device_time"] == 100
        age = summary["age_ms"]
        assert age["mean"] == pytest.approx(5.3)
        assert age["max"] == pytest.approx(30.5)
        assert (age["p50_upper"], age["p95_upper"]) == (3.0, 31.0)
        assert sum(age["histogram"]) == 100 and age["histogram"][2] == 90


class TestTheSampleTime:
    def test_a_sample_carries_the_devices_time_for_it_not_its_read_time(self, device):
        # B2-07. The sample was taken 3 ms before the refresh that returned
        # it; the read came back a millisecond after that refresh.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.003)
        new_sample(device, 1)
        sample = tracker.get_gaze()
        assert sample is not None
        assert sample.time_base == TIME_BASE_DEVICE_SAMPLE
        stamped = tracker._reader.latest_stamped()
        latched = session_time(stamped.report.refresh_t)
        # To within half the round trip: where in it the latch came is not
        # known, and the middle is assumed.
        assert sample.t == pytest.approx(latched - 0.003, abs=(OUT_S + BACK_S) / 2 + 1e-6)
        assert sample.t_read - sample.t > 0.003

    def test_the_time_follows_the_devices_clock_over_minutes(self, device):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.002)
        errors = []
        for step in range(15000):  # a minute and a half of reads
            new_sample(device, step)
            sample = tracker.get_gaze()
            assert sample is not None and sample.time_base == TIME_BASE_DEVICE_SAMPLE
            stamp = tracker._reader.latest_stamped().report.sample_t
            errors.append(sample.t - session_time(stamp))
            clock.advance(0.004)
        # Constant: the middle of the bracket against a latch 0.6 ms into a
        # 1.6 ms round trip. Until the rate is fitted (five seconds of pairs)
        # the clocks are taken to run together, and 40 ppm shows as a slow
        # slide; after it, none.
        assert np.ptp(errors) < 300e-6
        assert np.ptp(errors[2000:]) < 20e-6
        assert abs(np.mean(errors)) <= (OUT_S + BACK_S) / 2

    def test_times_never_run_backwards(self, device):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.002)
        times = []
        for step in range(3000):
            new_sample(device, step)
            # An uneven round trip, so the fit moves under the samples.
            device.libdpx.after_latch = lambda s=step: clock.advance(BACK_S + (s % 7) * 2e-4)
            sample = tracker.get_gaze()
            assert sample is not None
            times.append(sample.t)
            clock.advance(0.0005)
        assert all(b > a for a, b in zip(times, times[1:], strict=False))

    def test_a_repeat_keeps_its_time_while_its_read_time_moves_on(self, device):
        # The device answers, the camera has not measured again: the same
        # sample, so the same time. Its read time is new on every read.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=None)
        device.libdpx.sample_time = device_time(clock.now()) - 0.002
        new_sample(device, 1)
        first = tracker.get_gaze()
        clock.advance(0.004)
        second = tracker.get_gaze()
        assert first is not None and second is not None
        assert first.time_base == second.time_base == TIME_BASE_DEVICE_SAMPLE
        assert (second.t, second.seq) == (first.t, first.seq)
        assert second.t_read > first.t_read

    def test_a_sample_with_no_timestamp_keeps_its_read_time_and_says_so(self, device):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=None)  # the gaze call returns 0.0
        new_sample(device, 1)
        sample = tracker.get_gaze()
        assert sample is not None
        assert sample.time_base == TIME_BASE_READ
        assert sample.t == sample.t_read <= clock.now()
        summary = tracker.timing_report()["sample_time"]
        assert summary["read_time_because_no_timestamp"] >= 1
        assert summary["samples_on_device_time"] == 0

    def test_a_timestamp_from_the_future_is_not_believed(self, device, caplog):
        # A timestamp on some other clock would put the sample after the
        # read that returned it. It is stamped with its read time, labelled,
        # counted and said once.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=-0.5)
        new_sample(device, 1)
        with caplog.at_level("WARNING"):
            sample = tracker.get_gaze()
            new_sample(device, 2)
            tracker.get_gaze()
        assert sample is not None and sample.time_base == TIME_BASE_READ
        assert tracker.timing_report()["sample_time"]["read_time_because_timestamp_in_the_future"]
        assert caplog.text.count("not on the clock the session is fitted to") == 1

    def test_read_time_can_be_asked_for(self, device):
        # eyetracker.sample_time: read is the stamp before review 1.4.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.003, sample_time="read")
        new_sample(device, 1)
        sample = tracker.get_gaze()
        assert sample is not None
        assert sample.time_base == TIME_BASE_READ
        assert sample.t == sample.t_read <= clock.now()
        assert tracker.timing_report()["sample_time"]["clock_fit"] is None


class TestAnOldSampleIsMissing:
    def test_a_sample_older_than_the_limit_is_no_position(self, device):
        # B2-14. Read a moment ago, but taken 40 ms before that: where the
        # eye was then is not where it is now.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.040, max_sample_age_ms=25)
        new_sample(device, 1)
        assert tracker.get_gaze() is None
        assert "too old to be a position" in tracker.gaze_status()
        assert tracker.timing_report()["sample_time"]["reads_missing_by_age"] == 1

    def test_a_fresh_sample_under_the_same_limit_is_one(self, device):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.004, max_sample_age_ms=25)
        new_sample(device, 1)
        assert tracker.get_gaze() is not None

    def test_a_camera_that_stopped_measuring_goes_missing_while_usb_answers(self, device):
        # The link is alive and every read is answered at once, so the read
        # time is always fresh; only the sample's own time shows its age.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=None, max_sample_age_ms=25)
        device.libdpx.sample_time = device_time(clock.now()) - 0.002
        new_sample(device, 1)
        seen = []
        for _ in range(12):
            seen.append(tracker.get_gaze() is not None)
            clock.advance(0.004)
        assert seen[0] and not seen[-1]
        assert seen == sorted(seen, reverse=True)  # a position, then never again

    def test_unset_the_limit_is_the_old_cutoff_on_the_samples_own_time(self, device):
        # No policy chosen for the rig: the age at which a report already
        # stopped counting (100 ms), measured from when the sample was taken.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.090)
        new_sample(device, 1)
        assert tracker.get_gaze() is not None
        clock.advance(0.5)
        device.libdpx.sample_lag = 0.110
        new_sample(device, 2)
        assert tracker.get_gaze() is None
        report = tracker.timing_report()["sample_time"]
        assert report["max_sample_age_from"] == "the read-age cutoff (unset)"

    def test_a_limit_of_zero_or_less_is_refused_when_the_rig_is_read(self):
        with pytest.raises(ValueError, match="max_sample_age_ms"):
            EyeTrackerConfig(backend="viewpixx", max_sample_age_ms=0)

    def test_the_new_settings_belong_to_the_trackpixx3(self):
        for field, value in (
            ("sample_time", "read"),
            ("max_sample_age_ms", 25),
            ("recording_path", "legacy_csv"),
        ):
            with pytest.raises(ValueError, match=f"ignores {field}"):
                EyeTrackerConfig(backend="eyelink", **{field: value})


class TestAlignmentMarks:
    def marks(self, tracker, tmp_path) -> list[dict[str, str]]:
        target = tmp_path / "run_gaze-messages.csv"
        tracker._write_messages(target)
        with target.open(newline="") as f:
            return list(csv.DictReader(f))

    def test_a_mark_brackets_the_devices_answer_and_carries_its_fitted_time(self, device, tmp_path):
        # B2-15. The device latched its clock between two reads of the
        # session clock; both are kept, and the device time is also written
        # on the clock the live samples are stamped on.
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock)
        device.getTime = lambda: (  # type: ignore[method-assign]
            device.libdpx.DPxUpdateRegCache(),
            device.libdpx.DPxGetTime(),
        )[1]
        clock.advance(1.0)
        tracker.send_event_message("stim_on", trial_index=3, event_index=9, event_t=10.99)
        (row,) = self.marks(tracker, tmp_path)
        before, after = float(row["session_before_s"]), float(row["session_time_s"])
        assert after - before == pytest.approx(OUT_S + BACK_S)
        latched = session_time(float(row["device_time_s"]))
        assert before < latched < after
        assert float(row["fit_session_time_s"]) == pytest.approx(
            latched, abs=(OUT_S + BACK_S) / 2 + 1e-6
        )
        # What review 1.3 wrote is where it was.
        assert (row["message"], row["trial_index"], row["event_time_s"]) == (
            "stim_on",
            "3",
            "10.99",
        )

    def test_without_a_fit_the_fitted_time_is_empty_not_a_guess(self, device, tmp_path):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, sample_time="read")
        tracker.send_message("TRIAL 1 attempt 1")
        (row,) = self.marks(tracker, tmp_path)
        assert row["fit_session_time_s"] == "" and row["session_before_s"] != ""


class TestTheTimeBaseIsOnTheRecord:
    def test_the_frame_and_the_journal_record_say_which_time_it_is(self, device):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.003)
        new_sample(device, 1)
        provide = make_gaze_input_provider(tracker, SCREEN)
        frame = provide()
        assert isinstance(frame, InputFrame)
        assert frame.gaze_time_base == TIME_BASE_DEVICE_SAMPLE
        assert frame.gaze_t < frame.gaze_read_t <= clock.now()
        log = GazeInputLog()
        log.note(1, 0, clock.now(), frame)
        (record,) = log.take()
        assert record[3] == frame.gaze_t
        assert record[-2:] == (TIME_BASE_DEVICE_SAMPLE, frame.gaze_read_t)

    def test_a_read_time_is_never_labelled_a_sample_time(self, device):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=None)
        new_sample(device, 1)
        frame = make_gaze_input_provider(tracker, SCREEN)()
        assert frame.gaze_time_base == TIME_BASE_READ
        assert frame.gaze_t == frame.gaze_read_t <= clock.now()

    def test_the_time_base_takes_no_part_in_comparing_samples_or_frames(self):
        assert GazeSample(1.0, 2.0, 3.0) == GazeSample(
            1.0, 2.0, 3.0, time_base=TIME_BASE_FIRST_READ, t_read=3.5
        )
        assert InputFrame(gaze=(0.0, 0.0), gaze_t=1.0) == InputFrame(
            gaze=(0.0, 0.0), gaze_t=1.0, gaze_time_base=TIME_BASE_READ, gaze_read_t=1.0
        )

    def test_the_runs_report_holds_the_age_distribution_and_the_fit(self, device, tmp_path):
        clock = FakeClock(start=10.0)
        tracker = rig(device, clock, lag_s=0.003)
        for step in range(200):
            new_sample(device, step)
            tracker.get_gaze()
            clock.advance(0.004)
        tracker.shutdown(tmp_path / "run.edf")
        report = json.loads((tmp_path / "run_gaze-report.json").read_text())
        times = report["sample_time"]
        assert times["configured"] == "device"
        assert times["samples_on_device_time"] >= 200
        # 3 ms on the device's clock, a millisecond more before the read
        # returned, less the 0.2 ms the middle of the bracket sits late.
        assert times["age_ms"]["mean"] == pytest.approx(3.0 + 1.0 - 0.2, abs=0.1)
        fit = times["clock_fit"]["fit"]
        assert fit["round_trip_ms"] == pytest.approx((OUT_S + BACK_S) * 1000)
        assert times["clock_fit"]["pair_session_time"].startswith("middle of the bracket")
