"""Saccade onset from the recorded samples (scientific review 1.3: D-12,
B2-16, B1-02, B2-11).

Every trace here is synthetic, with saccades planted at known times
(tests/saccade_fixtures.py), so the detector and the readers are asked for a
number that is already known.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from test_analysis_viewpixx import PX_PER_DEG as PIXX_PX_PER_DEG
from test_analysis_viewpixx import write_snapshot

from alhazen.analysis import saccades
from alhazen.analysis.io.eyelink import ensure_asc, read_asc
from alhazen.analysis.io.viewpixx import REAL_HEADER, event_times, read_run
from alhazen.analysis.saccades import (
    ONSET_AFTER_GAP,
    ONSET_DETECTED,
    ONSET_NONE,
    ONSET_STATUSES,
    ONSET_UNMEASURED,
    PARSER_BLINK,
    PARSER_SACCADE,
    PARSER_UNMEASURED,
    SaccadeParams,
    compare_onsets,
    detect_saccades,
    eyelink_onsets,
    saccade_onsets,
    viewpixx_onsets,
)
from alhazen.errors import DataError
from saccade_fixtures import PX_PER_DEG, Planted, trace, write_eyelink_asc

PARAMS = SaccadeParams(blink_pad_s=0.02)
# How far a detected onset may sit from the planted one. A velocity
# threshold is crossed a little after the eye starts to move.
TOLERANCE_S = 0.004


class TestTheParameters:
    def test_blink_padding_has_no_default(self):
        # Engbert and Kliegl give lambda and a minimum duration; they give no
        # blink padding, so the caller chooses it.
        with pytest.raises(TypeError):
            SaccadeParams()  # type: ignore[call-arg]

    def test_the_paper_values_are_the_defaults_and_are_reported(self):
        assert PARAMS.velocity_lambda == 6.0
        assert PARAMS.min_duration_s == 0.012
        assert PARAMS.velocity_half_width_samples == 2

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"blink_pad_s": -0.01},
            {"blink_pad_s": 0.0, "velocity_lambda": 0.0},
            {"blink_pad_s": 0.0, "min_duration_s": -1.0},
            {"blink_pad_s": 0.0, "velocity_half_width_samples": 0},
        ],
    )
    def test_a_parameter_that_cannot_be_meant_is_refused(self, kwargs):
        with pytest.raises(ValueError):
            SaccadeParams(**kwargs)


class TestTheDetector:
    @pytest.mark.parametrize("rate_hz", [250.0, 500.0, 1000.0, 2000.0])
    def test_a_planted_saccade_is_found_at_its_onset(self, rate_hz):
        t, x, y = trace(rate_hz, 1.0, [Planted(0.4, 8.0)])
        found = detect_saccades(t, x, y, PARAMS)

        assert len(found.saccades) == 1
        saccade = found.saccades.iloc[0]
        # The velocity window reaches two samples each side, so at a slow
        # rate the threshold can be crossed that much before the movement.
        assert saccade["onset_s"] == pytest.approx(0.4, abs=max(TOLERANCE_S, 2.01 / rate_hz))
        assert saccade["amplitude_deg"] == pytest.approx(8.0, abs=0.2)
        assert not saccade["onset_at_gap"]
        assert found.sample_rate_hz == pytest.approx(rate_hz)
        assert len(found.gaps) == 0

    def test_noise_alone_holds_no_saccade(self):
        t, x, y = trace(1000.0, 1.0, [])
        assert detect_saccades(t, x, y, PARAMS).saccades.empty

    def test_a_blink_is_a_gap_and_never_a_saccade(self):
        # Samples go missing and come back at another position: differencing
        # across the hole would read as a fast movement.
        t, x, y = trace(1000.0, 1.0, [])
        x[300:400] = np.nan
        y[300:400] = np.nan
        x[400:] += 5.0
        found = detect_saccades(t, x, y, PARAMS)

        assert found.saccades.empty
        assert len(found.gaps) == 1
        gap = found.gaps.iloc[0]
        assert gap["kind"] == "missing"
        assert gap["start_s"] == pytest.approx(0.3)
        assert gap["n_samples"] == 100
        assert gap["duration_ms"] == pytest.approx(100.0, abs=1.0)
        # The padding takes blink_pad_s of measured samples on each side.
        assert found.n_padded == pytest.approx(2 * 0.02 * 1000, abs=2)

    def test_samples_missing_from_the_file_are_a_gap_too(self):
        t, x, y = trace(1000.0, 1.0, [])
        keep = np.r_[0:300, 400:1000]
        x[400:] += 5.0
        found = detect_saccades(t[keep], x[keep], y[keep], PARAMS)

        assert found.saccades.empty
        assert found.gaps["kind"].tolist() == ["time_jump"]
        assert found.gaps.iloc[0]["duration_ms"] == pytest.approx(100.0, abs=1.5)

    def test_a_saccade_that_starts_at_a_gap_says_so(self):
        # The eye is already moving when the samples come back.
        t, x, y = trace(1000.0, 1.0, [Planted(0.4, 8.0)])
        x[380:410] = np.nan
        found = detect_saccades(t, x, y, SaccadeParams(blink_pad_s=0.0))

        assert len(found.saccades) == 1
        assert found.saccades.iloc[0]["onset_at_gap"]

    def test_times_that_do_not_increase_are_refused(self):
        # A 2000 Hz EDF converted without -ftime has two samples per stamp.
        t = np.repeat(np.arange(500) / 1000.0, 2)
        with pytest.raises(DataError, match="-ftime"):
            detect_saccades(t, np.zeros(1000), np.zeros(1000), PARAMS)

    def test_the_threshold_is_reported(self):
        t, x, y = trace(1000.0, 1.0, [Planted(0.4, 8.0)])
        found = detect_saccades(t, x, y, PARAMS)
        assert found.threshold_deg_s[0] > 0 and found.threshold_deg_s[1] > 0
        assert found.params == PARAMS


def events(*times: float) -> pd.DataFrame:
    return pd.DataFrame({"trial_index": list(range(1, len(times) + 1)), "t": list(times)})


class TestOnsetsPerTrial:
    def test_latency_runs_from_the_event_to_the_detected_onset(self):
        t, x, y = trace(1000.0, 3.0, [Planted(0.7, 8.0), Planted(1.9, -8.0)])
        found = saccade_onsets(t, x, y, events(0.5, 1.6), params=PARAMS, span_s=(-0.2, 0.8))

        assert found["trial_index"].tolist() == [1, 2]
        assert found["saccade_onset_ms_sample"].tolist() == pytest.approx([200.0, 300.0], abs=4.0)
        assert found["saccade_onset_status"].tolist() == [ONSET_DETECTED, ONSET_DETECTED]
        assert found["saccade_amplitude_deg"].tolist() == pytest.approx([8.0, 8.0], abs=0.2)

    def test_no_saccade_is_none_not_a_number(self):
        t, x, y = trace(1000.0, 2.0, [])
        found = saccade_onsets(t, x, y, events(0.5), params=PARAMS, span_s=(-0.2, 0.8))
        assert np.isnan(found.iloc[0]["saccade_onset_ms_sample"])
        assert found.iloc[0]["saccade_onset_status"] == ONSET_NONE

    def test_a_saccade_before_after_s_is_not_the_response(self):
        t, x, y = trace(1000.0, 2.0, [Planted(0.55, 8.0), Planted(0.9, -8.0)])
        found = saccade_onsets(t, x, y, events(0.5), params=PARAMS, span_s=(-0.2, 0.8), after_s=0.1)
        assert found.iloc[0]["saccade_onset_ms_sample"] == pytest.approx(400.0, abs=4.0)

    def test_a_gap_before_the_onset_is_reported_with_it(self):
        # A blink between the event and the saccade: an earlier movement
        # could be hidden in it, so the onset is kept and marked.
        t, x, y = trace(1000.0, 2.0, [Planted(0.9, 8.0)])
        x[600:660] = np.nan
        found = saccade_onsets(t, x, y, events(0.5), params=PARAMS, span_s=(-0.2, 0.8))
        row = found.iloc[0]

        assert row["saccade_onset_status"] == ONSET_AFTER_GAP
        assert row["saccade_onset_ms_sample"] == pytest.approx(400.0, abs=4.0)
        assert row["saccade_n_gaps"] == 1
        # 60 ms of missing samples and 20 ms of padding on each side.
        assert row["saccade_gap_before_onset_ms"] == pytest.approx(100.0, abs=3.0)

    def test_a_trial_lost_to_a_gap_is_unmeasured(self):
        t, x, y = trace(1000.0, 2.0, [])
        x[450:1400] = np.nan
        found = saccade_onsets(t, x, y, events(0.5), params=PARAMS, span_s=(-0.2, 0.8))
        assert found.iloc[0]["saccade_onset_status"] == ONSET_UNMEASURED
        assert np.isnan(found.iloc[0]["saccade_onset_ms_sample"])

    def test_the_statuses_are_a_closed_vocabulary(self):
        assert ONSET_STATUSES == (ONSET_DETECTED, ONSET_AFTER_GAP, ONSET_NONE, ONSET_UNMEASURED)
        assert ONSET_STATUSES == ("detected", "after_gap", "none", "unmeasured")


# ----------------------------------------------------------------------
# EyeLink: the ASC reader, and the tracker's own saccade events
# ----------------------------------------------------------------------

ONSETS = (0.7, 1.9)
EVENTS = (0.5, 1.6)


def eyelink_run(tmp_path, *, rate_hz=2000.0, eyes=("left", "right"), tagged=True, **kwargs):
    t, x, y = trace(rate_hz, 3.0, [Planted(ONSETS[0], 8.0), Planted(ONSETS[1], -8.0)])
    messages = []
    for trial, flip in enumerate(EVENTS, start=1):
        if tagged:
            # Sent 3.5 ms after the flip it reports, and saying so.
            messages.append(
                (flip + 0.0035, f"stim_on ## trial={trial} event={trial * 2} offset_ms=3.500")
            )
        else:
            messages.append((flip - 0.05, f"TRIALID {trial}"))
            messages.append((flip + 0.0035, "stim_on"))
    path = write_eyelink_asc(
        tmp_path / "run.asc",
        t,
        x,
        y,
        rate_hz=rate_hz,
        eyes=eyes,
        messages=messages,
        parser_saccades=[(onset + 0.002, onset + 0.040) for onset in ONSETS],
        **kwargs,
    )
    return read_asc(path)


class TestTheAscReader:
    def test_both_eyes_are_kept(self, tmp_path):
        recording = eyelink_run(tmp_path)

        assert recording.eyes == ("left", "right")
        assert set(recording.eye_samples) == {"left", "right"}
        left, right = recording.eye_samples["left"], recording.eye_samples["right"]
        assert left.x.shape == right.x.shape == recording.times_ms.shape
        # The fixture's right eye sits a quarter of a degree to the right.
        assert np.nanmedian(right.x - left.x) == pytest.approx(0.25 * PX_PER_DEG, abs=0.11)
        assert np.nanmedian(right.pupil) > 0

    def test_the_legacy_fields_are_the_first_eye_recorded(self, tmp_path):
        recording = eyelink_run(tmp_path)
        assert np.array_equal(recording.gaze_x, recording.eye_samples["left"].x, equal_nan=True)

        right_only = eyelink_run(tmp_path, eyes=("right",))
        assert right_only.eyes == ("right",)
        assert np.array_equal(right_only.gaze_x, right_only.eye_samples["right"].x)

    def test_coordinate_type_pupil_units_and_rate_come_from_the_header(self, tmp_path):
        recording = eyelink_run(tmp_path, pupil="DIAMETER")
        assert recording.coordinates == "gaze"
        assert recording.pupil_units == "diameter"
        assert recording.sample_rate_hz == 2000.0

    def test_a_2000_hz_recording_keeps_its_half_milliseconds(self, tmp_path):
        recording = eyelink_run(tmp_path)
        assert recording.float_time
        assert np.diff(recording.times_ms).min() == pytest.approx(0.5)

    def test_a_2000_hz_recording_without_float_time_is_reported(self, tmp_path, caplog):
        with caplog.at_level("WARNING"):
            recording = eyelink_run(tmp_path, float_time=False)
        assert not recording.float_time
        assert "-ftime" in caplog.text

    def test_the_trackers_own_saccades_and_blinks_are_read(self, tmp_path):
        recording = eyelink_run(tmp_path, parser_blinks=[(2.5, 2.6)])

        assert sorted(recording.saccades["eye"]) == ["left", "left", "right", "right"]
        left = recording.saccades[recording.saccades["eye"] == "left"]
        assert (left["start_ms"] - 1_000_000.0).tolist() == pytest.approx([702.0, 1902.0])
        assert left["amplitude_deg"].tolist() == [8.0, 8.0]
        blinks = recording.blinks[recording.blinks["eye"] == "left"]
        assert (blinks["start_ms"] - 1_000_000.0).tolist() == pytest.approx([2500.0])
        assert blinks["duration_ms"].tolist() == [100.0]

    def test_an_asc_with_no_header_reads_as_it_always_did(self, tmp_path):
        path = tmp_path / "bare.asc"
        path.write_text(
            "MSG\t999 TRIALID 1\n1000\t960.0\t540.0\t1200.0\t...\n1001\t.\t.\t0.0\t...\n"
        )
        recording = read_asc(path)
        assert recording.n_samples == 2
        assert np.isnan(recording.gaze_x[1])
        assert recording.coordinates is None and recording.pupil_units is None
        assert recording.saccades.empty

    def test_edf2asc_is_asked_for_float_time(self, tmp_path, monkeypatch):
        edf = tmp_path / "run.edf"
        edf.write_bytes(b"not really an edf")
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            edf.with_suffix(".asc").write_text("")
            return type("Done", (), {"returncode": 0, "stderr": "", "stdout": ""})()

        monkeypatch.setattr("shutil.which", lambda name: "/opt/edf2asc")
        monkeypatch.setattr("subprocess.run", run)
        ensure_asc(edf)
        assert "-ftime" in calls[0]


class TestEyeLinkEventTimes:
    def test_a_tagged_message_gives_the_flip_time_and_its_trial(self, tmp_path):
        recording = eyelink_run(tmp_path)
        found = recording.event_times("STIM_ON")

        assert found["trial_index"].tolist() == [1, 2]
        assert found["event_index"].tolist() == [2, 4]
        assert (found["t_ms"] - 1_000_000.0).tolist() == pytest.approx([500.0, 1600.0])
        assert (found["t_message_ms"] - 1_000_000.0).tolist() == pytest.approx([503.5, 1603.5])
        assert found["time_base"].tolist() == ["event", "event"]

    def test_an_untagged_message_gives_the_message_time_and_says_so(self, tmp_path):
        recording = eyelink_run(tmp_path, tagged=False)
        found = recording.event_times("stim_on")

        assert (found["t_ms"] - 1_000_000.0).tolist() == pytest.approx([503.5, 1603.5])
        assert found["time_base"].tolist() == ["message", "message"]
        assert found["trial_index"].isna().all()

    def test_message_times_still_finds_a_tagged_message_by_its_text(self, tmp_path):
        recording = eyelink_run(tmp_path)
        assert len(recording.message_times("stim_on")) == 2


class TestEyeLinkOnsets:
    def onsets(self, recording, **kwargs):
        return eyelink_onsets(
            recording, "stim_on", px_per_deg=PX_PER_DEG, params=PARAMS, span_s=(-0.2, 0.8), **kwargs
        )

    def test_detector_and_parser_onsets_at_2000_hz(self, tmp_path):
        found = self.onsets(eyelink_run(tmp_path))

        # Planted 200 and 300 ms after each flip.
        assert found["saccade_onset_ms_sample"].tolist() == pytest.approx([200.0, 300.0], abs=4.0)
        # The fixture's parser events start 2 ms after the planted onset.
        assert found["saccade_onset_ms_parser"].tolist() == pytest.approx([202.0, 302.0], abs=0.01)
        assert found["saccade_parser_status"].tolist() == [PARSER_SACCADE, PARSER_SACCADE]
        assert found["parser_minus_sample_ms"].abs().max() < 6.0
        assert found["eye"].tolist() == ["left", "left"]
        assert found["event_time_base"].tolist() == ["event", "event"]

    def test_either_eye_can_be_asked_for(self, tmp_path):
        found = self.onsets(eyelink_run(tmp_path), eye="right")
        assert found["eye"].tolist() == ["right", "right"]
        assert found["saccade_onset_ms_sample"].tolist() == pytest.approx([200.0, 300.0], abs=4.0)

    def test_an_untagged_recording_is_measured_from_the_message(self, tmp_path):
        # Without the tag the reference is when the message was written,
        # 3.5 ms after the flip here: the onset reads that much early, and
        # the table says which reference it used.
        found = self.onsets(eyelink_run(tmp_path, tagged=False))
        assert found["saccade_onset_ms_sample"].tolist() == pytest.approx([196.5, 296.5], abs=4.0)
        assert found["event_time_base"].tolist() == ["message", "message"]

    def test_a_parser_saccade_that_holds_a_blink_is_not_an_onset(self, tmp_path):
        recording = eyelink_run(tmp_path, parser_blinks=[(0.705, 0.730)])
        found = self.onsets(recording)
        assert found["saccade_parser_status"].tolist() == [PARSER_BLINK, PARSER_SACCADE]
        assert np.isnan(found.iloc[0]["saccade_onset_ms_parser"])

    def test_coordinates_that_are_not_gaze_are_refused(self, tmp_path):
        recording = eyelink_run(tmp_path)
        recording.blocks["coordinates"] = "href"
        with pytest.raises(DataError, match="HREF"):
            self.onsets(recording)

    def test_integer_stamps_at_2000_hz_are_refused(self, tmp_path):
        with pytest.raises(DataError, match="-ftime"):
            self.onsets(eyelink_run(tmp_path, float_time=False))


def two_block_run(tmp_path):
    """A session whose eye and rate changed at a recalibration: block 0 is
    both eyes at 1000 Hz for 3 s, block 1 the right eye at 2000 Hz for 3 s
    more. STIM_ON flips at 0.5 s (trial 1), at 2.9 s (trial 2, whose stretch
    runs on into block 1) and at 3.5 s (trial 3); the eye leaves 200 ms
    after the first and the third."""
    first = tmp_path / "first.asc"
    second = tmp_path / "second.asc"

    def tag(trial):
        return f"stim_on ## trial={trial} event={trial} offset_ms=0.000"

    t, x, y = trace(1000.0, 3.0, [Planted(0.7, 8.0)])
    write_eyelink_asc(
        first,
        t,
        x,
        y,
        rate_hz=1000.0,
        messages=[(0.5, tag(1)), (2.9, tag(2))],
        parser_saccades=[(0.702, 0.740)],
    )
    t, x, y = trace(2000.0, 3.0, [Planted(0.7, 8.0)], seed=1)
    write_eyelink_asc(
        second,
        t,
        x,
        y,
        rate_hz=2000.0,
        eyes=("right",),
        start_ms=1_003_000.0,
        messages=[(0.5, tag(3))],
        parser_saccades=[(0.702, 0.740)],
        pupil="DIAMETER",
    )
    path = tmp_path / "run.asc"
    path.write_text(first.read_text() + "END\t1002999\tSAMPLES\tEVENTS\n" + second.read_text())
    return read_asc(path)


class TestBlocksThatDiffer:
    def test_the_file_is_read_and_each_block_says_what_it_is(self, tmp_path):
        recording = two_block_run(tmp_path)

        assert recording.n_samples == 3000 + 6000
        assert not recording.uniform
        blocks = recording.blocks
        assert blocks["block"].tolist() == [0, 1]
        assert blocks["eyes"].tolist() == ["left+right", "right"]
        assert blocks["sample_rate_hz"].tolist() == [1000.0, 2000.0]
        assert blocks["pupil_units"].tolist() == ["area", "diameter"]
        assert blocks["coordinates"].tolist() == ["gaze", "gaze"]
        assert blocks["first_sample"].tolist() == [0, 3000]
        assert blocks["n_samples"].tolist() == [3000, 6000]
        assert blocks["start_ms"].tolist() == [1_000_000.0, 1_003_000.0]
        assert blocks["end_ms"].tolist() == [1_002_999.0, 1_005_999.5]

    def test_the_blocks_join_to_the_samples(self, tmp_path):
        recording = two_block_run(tmp_path)

        assert recording.sample_block.shape == recording.times_ms.shape
        assert np.bincount(recording.sample_block).tolist() == [3000, 6000]
        rates = recording.blocks.set_index("block")["sample_rate_hz"]
        per_sample = rates.loc[recording.sample_block].to_numpy()
        assert per_sample[0] == 1000.0 and per_sample[-1] == 2000.0
        # An eye a block did not record is missing there, not a position.
        left, right = recording.eye_samples["left"], recording.eye_samples["right"]
        assert np.isfinite(left.x[:3000]).all() and np.isnan(left.x[3000:]).all()
        assert np.isfinite(right.x).all()

    def test_the_recordings_own_attributes_are_the_first_blocks(self, tmp_path):
        recording = two_block_run(tmp_path)
        assert recording.eyes == ("left", "right")
        assert recording.sample_rate_hz == 1000.0
        assert recording.pupil_units == "area"
        # The legacy fields: the first eye of each sample's own block.
        assert np.array_equal(recording.gaze_x[:3000], recording.eye_samples["left"].x[:3000])
        assert np.array_equal(recording.gaze_x[3000:], recording.eye_samples["right"].x[3000:])

    def test_the_blocks_join_to_a_trial_by_its_times(self, tmp_path):
        recording = two_block_run(tmp_path)
        assert recording.blocks_between(1_000_300.0, 1_001_300.0)["block"].tolist() == [0]
        assert recording.blocks_between(1_002_700.0, 1_003_700.0)["block"].tolist() == [0, 1]

    def test_a_uniform_recording_says_so(self, tmp_path):
        recording = eyelink_run(tmp_path)
        assert recording.uniform
        assert len(recording.blocks) == 1
        assert recording.blocks.iloc[0]["eyes"] == "left+right"

    def onsets(self, recording, **kwargs):
        return eyelink_onsets(
            recording, "stim_on", px_per_deg=PX_PER_DEG, params=PARAMS, span_s=(-0.2, 0.8), **kwargs
        )

    def test_only_the_trial_that_spans_the_blocks_is_unmeasured(self, tmp_path):
        found = self.onsets(two_block_run(tmp_path), eye="right")

        assert found["trial_index"].tolist() == [1, 2, 3]
        assert found["saccade_onset_status"].tolist() == [
            ONSET_DETECTED,
            ONSET_UNMEASURED,
            ONSET_DETECTED,
        ]
        # Measured in each block at that block's own rate.
        assert found["saccade_onset_ms_sample"].iloc[[0, 2]].tolist() == pytest.approx(
            [200.0, 200.0], abs=4.0
        )
        assert np.isnan(found.iloc[1]["saccade_onset_ms_sample"])
        assert found["saccade_onset_reason"].tolist()[0::2] == ["", ""]
        assert "different rates" in found.iloc[1]["saccade_onset_reason"]
        assert "blocks 0, 1" in found.iloc[1]["saccade_onset_reason"]
        assert found["saccade_parser_status"].tolist() == [
            PARSER_SACCADE,
            PARSER_UNMEASURED,
            PARSER_SACCADE,
        ]

    def test_a_trial_in_a_block_without_the_eye_asked_for_is_unmeasured(self, tmp_path):
        found = self.onsets(two_block_run(tmp_path))  # the left eye

        assert found["saccade_onset_status"].tolist() == [
            ONSET_DETECTED,
            ONSET_UNMEASURED,
            ONSET_UNMEASURED,
        ]
        assert "recorded the right eye, not the left" in found.iloc[2]["saccade_onset_reason"]

    def test_a_coarse_block_sets_aside_its_own_trials_only(self, tmp_path):
        recording = two_block_run(tmp_path)
        recording.blocks.loc[1, "float_time"] = False
        found = self.onsets(recording, eye="right")

        assert found["saccade_onset_status"].tolist()[0] == ONSET_DETECTED
        assert "-ftime" in found.iloc[2]["saccade_onset_reason"]


# ----------------------------------------------------------------------
# TRACKPixx3: the same detector on the device's samples
# ----------------------------------------------------------------------

DEVICE_OFFSET_S = 7000.0


def trackpixx_run(tmp_path, *, tagged=True, blink=None):
    """A 2000 Hz run of two trials. STIM_ON flips at 0.5 and 1.6 s on the
    session clock and its message is stamped 4 ms later; the eye leaves 200
    and 300 ms after the flips."""
    t, x, y = trace(2000.0, 3.0, [Planted(ONSETS[0], 8.0), Planted(ONSETS[1], -8.0)])
    frame = pd.DataFrame(
        {
            "Timestamp": t + DEVICE_OFFSET_S,
            "\tLeft Screen X": x * PIXX_PX_PER_DEG,
            " Left Screen Y": y * PIXX_PX_PER_DEG,
            " Right Screen X": x * PIXX_PX_PER_DEG,
            " Right Screen Y": y * PIXX_PX_PER_DEG,
            " Left Blink": 0.0,
            " Right Blink": 0.0,
        }
    )
    if blink is not None:
        lost = (t >= blink[0]) & (t < blink[1])
        frame.loc[lost, [" Left Blink", " Right Blink"]] = 1.0
    for column in REAL_HEADER:
        if column not in frame:
            frame[column] = np.nan
    base = tmp_path / "sub-x01_ses-001_run-01_task-demo_20260101"
    frame[list(REAL_HEADER)].to_csv(f"{base}_gaze.csv", index=False)

    rows = []
    for trial, flip in enumerate(EVENTS, start=1):

        def row(at, text, event_index=None, event_t=None, trial=trial):
            mark = (
                [trial, event_index, event_t] if tagged and event_index is not None else [None] * 3
            )
            rows.append([at + DEVICE_OFFSET_S, at, text, *mark])

        row(flip - 0.2, f"TRIAL {trial} attempt 1")
        row(flip - 0.2, "EYE_USED left file:Left")
        row(flip - 0.199, "trial_start", trial * 10, flip - 0.1995)
        row(flip + 0.004, "stim_on", trial * 10 + 1, flip)
        row(flip + 0.9, "trial_end", trial * 10 + 2, flip + 0.8995)
    columns = ["device_time_s", "session_time_s", "message"]
    messages = pd.DataFrame(rows, columns=[*columns, "trial_index", "event_index", "event_time_s"])
    if not tagged:
        messages = messages[columns]
    messages.to_csv(f"{base}_gaze-messages.csv", index=False)
    write_snapshot(tmp_path)
    return read_run(tmp_path)


class TestTrackPixxOnsets:
    def test_event_times_returns_the_flip_time(self, tmp_path):
        recording = trackpixx_run(tmp_path)
        found = event_times(recording.messages, "STIM_ON")

        assert found["trial_index"].tolist() == [1, 2]
        assert found["t_session"].tolist() == pytest.approx(list(EVENTS))
        assert found["t_message"].tolist() == pytest.approx([0.504, 1.604])
        assert found["event_index"].tolist() == [11, 21]
        assert found["time_base"].tolist() == ["event", "event"]

    def test_a_run_recorded_before_the_marks_gives_the_message_time(self, tmp_path):
        recording = trackpixx_run(tmp_path, tagged=False)
        found = event_times(recording.messages, "STIM_ON")

        assert found["t_session"].tolist() == pytest.approx([0.504, 1.604])
        assert found["time_base"].tolist() == ["message", "message"]
        assert found["trial_index"].tolist() == [1, 2]

    def test_onsets_at_2000_hz_run_from_the_flip(self, tmp_path):
        found = viewpixx_onsets(
            trackpixx_run(tmp_path), "STIM_ON", params=PARAMS, span_s=(-0.2, 0.8)
        )
        assert found["saccade_onset_ms_sample"].tolist() == pytest.approx([200.0, 300.0], abs=4.0)
        assert found["saccade_onset_status"].tolist() == [ONSET_DETECTED, ONSET_DETECTED]
        assert found["event_time_base"].tolist() == ["event", "event"]
        # The clock fit's worst residual rides along: the bound on putting
        # device samples on the session clock.
        assert (found["clock_fit_max_residual_ms"] < 0.5).all()

    def test_a_blink_the_device_flagged_is_a_gap_in_the_report(self, tmp_path):
        found = viewpixx_onsets(
            trackpixx_run(tmp_path, blink=(0.55, 0.62)),
            "STIM_ON",
            params=PARAMS,
            span_s=(-0.2, 0.8),
        )
        assert found["saccade_onset_status"].tolist() == [ONSET_AFTER_GAP, ONSET_DETECTED]
        assert found.iloc[0]["saccade_n_gaps"] == 1


class TestComparingOnsets:
    def frame(self):
        return pd.DataFrame(
            {
                "trial_index": [1, 2, 3, 4, 5],
                "condition": ["a", "a", "b", "b", "b"],
                "rt_ms_window_exit_frame": [220.0, 230.0, 310.0, 320.0, np.nan],
                "saccade_onset_ms_sample": [200.0, 214.0, 280.0, np.nan, 300.0],
            }
        )

    def test_the_difference_is_summarised_by_condition(self):
        table = compare_onsets(
            self.frame(), "rt_ms_window_exit_frame", "saccade_onset_ms_sample", by=["condition"]
        )
        a, b = table.set_index("condition").loc["a"], table.set_index("condition").loc["b"]

        assert (a["n_trials"], a["n_both"]) == (2, 2)
        assert a["median_difference_ms"] == pytest.approx(18.0)
        assert a["median_rt_ms_window_exit_frame"] == pytest.approx(225.0)
        assert a["median_saccade_onset_ms_sample"] == pytest.approx(207.0)
        # A trial with only one of the two is counted, and compared with nothing.
        assert (b["n_trials"], b["n_both"]) == (3, 1)
        assert b["median_difference_ms"] == pytest.approx(30.0)

    def test_without_a_condition_there_is_one_row(self):
        table = compare_onsets(self.frame(), "rt_ms_window_exit_frame", "saccade_onset_ms_sample")
        assert len(table) == 1
        assert table.iloc[0]["n_both"] == 3
        assert table.iloc[0]["max_abs_difference_ms"] == pytest.approx(30.0)

    def test_window_exit_joins_a_runs_trials_to_its_offline_onsets(self):
        trials = self.frame().drop(columns="saccade_onset_ms_sample")
        offline = self.frame()[["trial_index", "saccade_onset_ms_sample"]]
        table = saccades.compare_with_window_exit(trials, offline, by=["condition"])
        assert table["n_both"].tolist() == [2, 1]

    def test_a_run_without_the_window_exit_column_is_refused(self):
        with pytest.raises(DataError, match="rt_ms_window_exit_frame"):
            saccades.compare_with_window_exit(
                pd.DataFrame({"trial_index": [1], "rt_ms": [200.0]}),
                pd.DataFrame({"trial_index": [1], "saccade_onset_ms_sample": [180.0]}),
            )
