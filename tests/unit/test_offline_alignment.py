"""Offline alignment past the NI stream: where the sync word is, which bit
an event reached, how loose a fit may be, and each probe's own map."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from alhazen.analysis import streams
from alhazen.analysis.io import spikeglx
from alhazen.analysis.io.session import RunData
from alhazen.analysis.photodiode import diode_against_ttl, measure_latency
from alhazen.analysis.sync import (
    AcceptanceLimits,
    AlignmentFit,
    bit_index_for_line,
    fit_alignment,
    recorded_bit_map,
)
from alhazen.config.models import SyncHwConfig, VisualTriggerConfig
from alhazen.errors import DataError
from fixtures_neural import analog_with, word_with, write_imec, write_nidq, write_stream

SYNC_META = ["syncSourceIdx=1", "syncSourcePeriod=1", "syncNiChanType=0", "syncNiChan=7"]


def run_with(sync: dict, events: dict[str, list[float]] | None = None, photodiode=()) -> RunData:
    """A run as the reader hands it over, with this sync section in its
    snapshot and these event times in its event table."""
    rows = [{"name": name, "t": time} for name, times in (events or {}).items() for time in times]
    return RunData(
        run_dir=Path("run"),
        base="run",
        trials=pd.DataFrame(),
        events=pd.DataFrame(rows, columns=["name", "t"]),
        frames=pd.DataFrame(),
        snapshot={
            "config": {
                "rig": {
                    "devices": {"sync": sync},
                    "display": {"photodiode": {"events": list(photodiode)}},
                }
            }
        },
    )


class TestTheSyncWordComesFromTheMeta:
    def test_a_recording_that_saved_no_word_is_refused_not_read_from_analog(self, tmp_path):
        # The word was acquired (acqMnMaXaDw says 1) and only the two analog
        # channels were saved. The last saved channel is the photodiode.
        files = write_nidq(
            tmp_path / "run_g0",
            {0: [1.0, 2.0]},
            analog_edges=[1.0, 2.0, 3.0],
            save_digital_word=False,
        )
        with pytest.raises(DataError, match="adds up to 3 while nSavedChans=2"):
            spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=0)

    def test_saved_counts_that_hold_no_word_say_so(self, tmp_path):
        files = write_nidq(
            tmp_path / "run_g0", {0: [1.0]}, save_digital_word=False, saved_counts=True
        )
        with pytest.raises(DataError, match="saved no digital word"):
            spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=0)

    def test_saved_counts_locate_the_word(self, tmp_path):
        files = write_nidq(tmp_path / "run_g0", {3: [1.0, 2.5]}, saved_counts=True)
        meta = spikeglx.parse_meta(files["meta_path"])
        assert spikeglx.digital_word_column(meta) == 2
        edges = spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=3)
        assert edges == pytest.approx([1.0, 2.5])

    def test_an_old_meta_with_only_acquired_counts_still_reads(self, tmp_path):
        files = write_nidq(tmp_path / "run_g0", {0: [1.0, 2.5]})
        assert "snsMnMaXaDw" not in files["meta_path"].read_text()
        edges = spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=0)
        assert edges == pytest.approx([1.0, 2.5])

    def test_counts_that_disagree_with_the_file_are_refused(self, tmp_path):
        files = write_nidq(tmp_path / "run_g0", {0: [1.0]})
        with files["meta_path"].open("a") as handle:
            handle.write("snsMnMaXaDw=0,0,8,1\n")
        with pytest.raises(DataError, match="does not describe its own binary"):
            spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=0)

    def test_a_probes_sync_word_is_its_sy_channel(self, tmp_path):
        files = write_imec(tmp_path / "run_g0", [1.0, 2.0, 3.0])
        meta = spikeglx.parse_meta(files["meta_path"])
        assert spikeglx.digital_word_column(meta) == 3
        assert spikeglx.sync_source(meta) == spikeglx.SyncSource(
            kind="digital", column=3, bit=6, period_s=1.0
        )
        assert spikeglx.sync_wave_edges(**files) == pytest.approx([1.0, 2.0, 3.0])

    def test_a_probe_that_saved_no_sy_is_refused(self, tmp_path):
        files = write_imec(tmp_path / "run_g0", [1.0], save_sync=False)
        with pytest.raises(DataError, match="saved no"):
            spikeglx.sync_wave_edges(**files)

    def test_the_ni_sync_line_is_the_one_the_meta_names(self, tmp_path):
        files = write_nidq(
            tmp_path / "run_g0", {7: [1.0, 2.0, 3.0], 0: [1.5]}, extra_meta=SYNC_META
        )
        assert spikeglx.sync_wave_edges(**files) == pytest.approx([1.0, 2.0, 3.0])

    def test_a_meta_that_does_not_say_where_the_wave_is_gets_no_guess(self, tmp_path):
        files = write_nidq(tmp_path / "run_g0", {0: [1.0]})
        with pytest.raises(DataError, match="no channel is guessed"):
            spikeglx.sync_wave_edges(**files)


RATE = 1000.0
N = 5000
WAVE = [1.0, 2.0, 3.0]
# 5 V range, 16-bit: 2.5 V is 16384 counts.
ANALOG_SYNC = [
    "typeThis=nidq",
    "syncSourceIdx=1",
    "syncSourcePeriod=1",
    "syncNiChanType=1",
    "niAiRangeMax=5.0",
    "niMaxInt=32768",
]


def ni(tmp_path, columns, meta):
    return write_stream(tmp_path / "run_g0_t0.nidq.bin", columns, meta, "niSampRate", RATE)


class TestTheNiAnalogSyncChannel:
    """syncNiChan is an index in the ACQUIRED stream and syncNiThresh a
    voltage (SpikeGLX Metadata_Help; ConfigCtl.cpp, CniCfg::vToInt16)."""

    def wave_and_bump(self):
        # The wave reaches 20000 counts (3.05 V). A 12000-count bump (1.83 V)
        # is above the trace's midpoint and below the 2.5 V threshold.
        return analog_with(N, RATE, [(t, 20000) for t in WAVE] + [(1.5, 12000)], 0.2)

    def test_the_metas_threshold_is_used_not_the_traces_midpoint(self, tmp_path):
        files = ni(
            tmp_path,
            [self.wave_and_bump(), word_with(N, RATE, {}, 0.1)],
            [
                *ANALOG_SYNC,
                "acqMnMaXaDw=0,0,1,1",
                "snsMnMaXaDw=0,0,1,1",
                "snsSaveChanSubset=all",
                "syncNiChan=0",
                "syncNiThresh=2.5",
            ],
        )
        source = spikeglx.sync_source(spikeglx.parse_meta(files["meta_path"]))
        assert (source.kind, source.column, source.threshold_v) == ("analog", 0, 2.5)
        assert source.threshold == pytest.approx(16384.0)
        assert spikeglx.sync_wave_edges(**files) == pytest.approx(WAVE)

    @pytest.mark.parametrize("missing", ["syncNiThresh=2.5", "niAiRangeMax=5.0"])
    def test_without_the_threshold_or_the_range_the_wave_is_not_read(self, tmp_path, missing):
        meta = [*ANALOG_SYNC, "acqMnMaXaDw=0,0,1,1", "syncNiChan=0", "syncNiThresh=2.5"]
        meta.remove(missing)
        files = ni(tmp_path, [self.wave_and_bump(), word_with(N, RATE, {}, 0.1)], meta)
        with pytest.raises(DataError, match="midpoint is not used"):
            spikeglx.sync_wave_edges(**files)

    def test_the_channel_is_an_acquired_index_found_through_the_saved_subset(self, tmp_path):
        # Acquired: MA 0-1, XA 2-3, DW 4. Saved: MA1, XA3, DW. The wave is on
        # acquired channel 3, which is file column 1, and not XA number 3.
        files = ni(
            tmp_path,
            [
                analog_with(N, RATE, [(0.5, 20000)], 0.2),
                self.wave_and_bump(),
                word_with(N, RATE, {}, 0.1),
            ],
            [
                *ANALOG_SYNC,
                "acqMnMaXaDw=0,2,2,1",
                "snsMnMaXaDw=0,1,1,1",
                "snsSaveChanSubset=1,3:4",
                "syncNiChan=3",
                "syncNiThresh=2.5",
            ],
        )
        assert spikeglx.sync_source(spikeglx.parse_meta(files["meta_path"])).column == 1
        assert spikeglx.sync_wave_edges(**files) == pytest.approx(WAVE)

    def test_an_ma_channels_gain_scales_the_threshold(self, tmp_path):
        # Gain 2: 1.25 V at the input is 16384 counts in the file.
        meta = [*ANALOG_SYNC, "acqMnMaXaDw=0,1,0,1", "syncNiChan=0", "syncNiThresh=1.25"]
        columns = [self.wave_and_bump(), word_with(N, RATE, {}, 0.1)]
        files = ni(tmp_path, columns, [*meta, "niMAGain=2.0"])
        source = spikeglx.sync_source(spikeglx.parse_meta(files["meta_path"]))
        assert source.threshold == pytest.approx(16384.0)
        assert spikeglx.sync_wave_edges(**files) == pytest.approx(WAVE)
        files = ni(tmp_path / "no_gain", columns, meta)
        with pytest.raises(DataError, match="niMAGain"):
            spikeglx.sync_wave_edges(**files)

    def test_a_channel_that_is_not_auxiliary_analog_is_refused(self, tmp_path):
        files = ni(
            tmp_path,
            [self.wave_and_bump(), word_with(N, RATE, {}, 0.1)],
            [*ANALOG_SYNC, "acqMnMaXaDw=0,0,1,1", "syncNiChan=1", "syncNiThresh=2.5"],
        )
        with pytest.raises(DataError, match="not an auxiliary analog channel"):
            spikeglx.sync_wave_edges(**files)

    def test_a_sync_channel_that_was_not_saved_is_refused(self, tmp_path):
        files = ni(
            tmp_path,
            [self.wave_and_bump(), word_with(N, RATE, {}, 0.1)],
            [
                *ANALOG_SYNC,
                "acqMnMaXaDw=0,0,2,1",
                "snsMnMaXaDw=0,0,1,1",
                "snsSaveChanSubset=0,2",
                "syncNiChan=1",
                "syncNiThresh=2.5",
            ],
        )
        with pytest.raises(DataError, match="was not saved"):
            spikeglx.sync_wave_edges(**files)


class TestSavedSubsetsAndDamagedLayouts:
    DIGITAL = ["typeThis=nidq", "syncSourceIdx=1", "syncNiChanType=0"]

    def test_a_digital_word_is_found_through_the_saved_subset(self, tmp_path):
        # Acquired: XA 0-2, DW 3-4. Saved: XA1 and the SECOND word. Bit 17 of
        # the acquired lines is bit 1 of that word, in file column 1.
        files = ni(
            tmp_path,
            [analog_with(N, RATE, [], 0.1), word_with(N, RATE, {1: WAVE}, 0.2)],
            [
                *self.DIGITAL,
                "acqMnMaXaDw=0,0,3,2",
                "snsMnMaXaDw=0,0,1,1",
                "snsSaveChanSubset=1,4",
                "syncNiChan=17",
            ],
        )
        source = spikeglx.sync_source(spikeglx.parse_meta(files["meta_path"]))
        assert (source.column, source.bit) == (1, 1)
        assert spikeglx.sync_wave_edges(**files) == pytest.approx(WAVE)
        edges = spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=17)
        assert edges == pytest.approx(WAVE)

    def test_a_word_left_out_of_the_subset_is_not_replaced_by_another(self, tmp_path):
        # Only the second word was saved; bit 3 lives in the first.
        files = ni(
            tmp_path,
            [analog_with(N, RATE, [], 0.1), word_with(N, RATE, {3: WAVE}, 0.2)],
            [
                *self.DIGITAL,
                "acqMnMaXaDw=0,0,3,2",
                "snsMnMaXaDw=0,0,1,1",
                "snsSaveChanSubset=1,4",
                "syncNiChan=3",
            ],
        )
        with pytest.raises(DataError, match="digital word 0 .* was not saved"):
            spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=3)

    @pytest.mark.parametrize(
        ("line", "says"),
        [
            ("snsMnMaXaDw=0,0,x,1", "is not 4 channel counts"),
            ("snsMnMaXaDw=0,0,2", "is not 4 channel counts"),
            ("snsMnMaXaDw=", "is not 4 channel counts"),
            ("snsSaveChanSubset=0:two", "neither 'all' nor a channel list"),
            ("snsSaveChanSubset=2,1,0", "increasing list"),
        ],
    )
    def test_a_damaged_layout_field_is_refused_not_read_as_absent(self, tmp_path, line, says):
        # acqMnMaXaDw alone would read: the damaged field must stop it.
        files = ni(
            tmp_path,
            [analog_with(N, RATE, [], 0.1)] * 2 + [word_with(N, RATE, {0: WAVE}, 0.2)],
            ["typeThis=nidq", "acqMnMaXaDw=0,0,2,1", line],
        )
        with pytest.raises(DataError, match=says):
            spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=0)

    def test_a_subset_that_contradicts_the_saved_counts_is_refused(self, tmp_path):
        files = ni(
            tmp_path,
            [analog_with(N, RATE, [], 0.1), word_with(N, RATE, {0: WAVE}, 0.2)],
            [
                "typeThis=nidq",
                "acqMnMaXaDw=0,0,2,1",
                "snsMnMaXaDw=0,0,1,1",
                "snsSaveChanSubset=0:1",
            ],
        )
        with pytest.raises(DataError, match="contradicts itself"):
            spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=0)

    def test_counts_that_differ_with_no_subset_named_are_ambiguous(self, tmp_path):
        files = ni(
            tmp_path,
            [analog_with(N, RATE, [], 0.1), word_with(N, RATE, {0: WAVE}, 0.2)],
            ["typeThis=nidq", "acqMnMaXaDw=0,0,2,1", "snsMnMaXaDw=0,0,1,1"],
        )
        with pytest.raises(DataError, match="ambiguous"):
            spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=0)


class TestOneBox:
    def obx(self, tmp_path, meta, columns=None):
        # XA, a DW word pulsing bit 6 at other times, and the SY word.
        columns = columns or [
            analog_with(N, RATE, [], 0.1),
            word_with(N, RATE, {6: [0.3, 1.4, 2.6]}, 0.2),
            word_with(N, RATE, {6: WAVE}, 0.2),
        ]
        return write_stream(
            tmp_path / "run_g0_t0.obx0.obx.bin",
            columns,
            ["typeThis=obx", *meta],
            "obSampRate",
            RATE,
        )

    def test_the_wave_is_read_from_the_sy_word_not_the_digital_word(self, tmp_path):
        files = self.obx(tmp_path, ["acqXaDwSy=1,1,1", "snsXaDwSy=1,1,1", "snsSaveChanSubset=all"])
        source = spikeglx.sync_source(spikeglx.parse_meta(files["meta_path"]))
        assert (source.kind, source.column, source.bit) == ("digital", 2, 6)
        assert spikeglx.sync_wave_edges(**files) == pytest.approx(WAVE)

    def test_a_onebox_that_saved_no_sy_word_is_refused(self, tmp_path):
        files = self.obx(
            tmp_path,
            ["acqXaDwSy=1,1,1", "snsXaDwSy=1,1,0", "snsSaveChanSubset=0:1"],
            columns=[analog_with(N, RATE, [], 0.1), word_with(N, RATE, {6: WAVE}, 0.2)],
        )
        with pytest.raises(DataError, match="saved no SY word"):
            spikeglx.sync_wave_edges(**files)

    def test_a_onebox_stream_is_mapped_like_a_probe(self, tmp_path):
        run_dir = tmp_path / "run_g0"
        write_nidq(
            run_dir,
            {7: WAVE},
            duration_s=5.0,
            pulse_width_s=0.2,
            extra_meta=SYNC_META,
            name="run_g0_t0",
        )
        self.obx(run_dir, ["snsXaDwSy=1,1,1"])
        found = streams.align_streams(run_dir)
        assert list(found) == ["obx0"]
        assert found["obx0"].n_matched == 3


class TestWhichBitAnEventReached:
    def test_a_datapixx_line_reads_as_its_own_dout(self):
        assert bit_index_for_line("DATAPIXX3/dout3") == 3
        assert bit_index_for_line("Dev1/port0/line3") == 3

    def test_a_dout_past_the_word_asks_for_the_wiring(self):
        with pytest.raises(DataError, match="recorded_bits"):
            bit_index_for_line("DATAPIXX3/dout17")

    def test_a_datapixx_run_aligns_on_its_dout_line(self):
        run = run_with({"event_lines": {"STIM_ON": "DATAPIXX3/dout2"}})
        assert recorded_bit_map(run) == {"STIM_ON": (2, "the line's own number")}

    def test_the_latched_words_event_bits_are_read(self):
        run = run_with({"visual_trigger": {"event_bits": {"STIM_ON": 4}, "trial_bits": [8, 9]}})
        assert recorded_bit_map(run) == {"STIM_ON": (4, "the DOUT's own number")}

    def test_the_rigs_recorded_bits_say_where_a_high_dout_lands(self):
        run = run_with(
            {
                "event_lines": {"STIM_ON": "DATAPIXX3/dout17"},
                "recorded_bits": {"STIM_ON": 1},
            }
        )
        assert recorded_bit_map(run) == {"STIM_ON": (1, "sync.recorded_bits")}

    def test_the_caller_can_say_and_wins(self):
        run = run_with(
            {"event_lines": {"STIM_ON": "DATAPIXX3/dout17"}, "recorded_bits": {"STIM_ON": 1}}
        )
        assert recorded_bit_map(run, {"STIM_ON": 5}) == {"STIM_ON": (5, "--sync-bit")}

    def test_an_override_for_an_event_that_was_not_wired_is_refused(self):
        run = run_with({"event_lines": {"STIM_ON": "Dev1/port0/line0"}})
        with pytest.raises(DataError, match="did not wire"):
            recorded_bit_map(run, {"REWARD": 3})

    def test_two_events_on_one_recorded_bit_are_refused(self):
        run = run_with(
            {
                "event_lines": {"A": "Dev1/port0/line0", "B": "DATAPIXX3/dout20"},
                "recorded_bits": {"B": 0},
            }
        )
        with pytest.raises(DataError, match="indistinguishable"):
            recorded_bit_map(run)

    def test_an_old_run_with_ni_lines_maps_as_before(self):
        run = run_with({"event_lines": {"A": "Dev1/port0/line0", "B": "Dev1/port0/line5"}})
        assert {name: bit for name, (bit, _) in recorded_bit_map(run).items()} == {"A": 0, "B": 5}

    def test_the_rig_file_accepts_recorded_bits_and_checks_them(self):
        config = SyncHwConfig(
            backend="simulated",
            event_lines={"STIM_ON": "Dev1/port0/line0"},
            recorded_bits={"STIM_ON": 9},
        )
        assert config.recorded_bits == {"STIM_ON": 9}
        assert SyncHwConfig(backend="simulated").recorded_bits == {}
        with pytest.raises(ValueError, match="no sync output"):
            SyncHwConfig(backend="simulated", recorded_bits={"STIM_ON": 9})
        trigger = VisualTriggerConfig(event_bits={"STIM_ON": 0})
        assert SyncHwConfig(
            backend="simulated", visual_trigger=trigger, recorded_bits={"STIM_ON": 3}
        ).recorded_bits == {"STIM_ON": 3}


def jittered(n=60, jitter_s=0.0, scale=1.00002, seed=1):
    rng = np.random.default_rng(seed)
    behavior = 1000.0 + np.cumsum(rng.uniform(1.0, 2.5, n))
    pulses = 12.5 + scale * (behavior - behavior[0]) + rng.normal(0.0, jitter_s, n)
    return behavior, pulses


class TestAcceptanceLimits:
    def test_with_no_limits_a_loose_fit_is_returned_with_a_warning(self):
        fit = fit_alignment("STIM_ON", *jittered(jitter_s=0.004))
        assert fit.residual_rms_ms > 2.0
        assert fit.limits is None
        assert any("no limit was set" in note for note in fit.warnings)

    def test_a_tight_fit_carries_no_warning(self):
        assert fit_alignment("STIM_ON", *jittered()).warnings == ()

    def test_a_residual_past_the_limit_is_refused(self):
        limits = AcceptanceLimits(max_residual_rms_ms=1.0)
        with pytest.raises(DataError, match="residual rms .* past the limit of 1 ms"):
            fit_alignment("STIM_ON", *jittered(jitter_s=0.004), limits=limits)

    def test_one_far_pulse_is_caught_by_the_peak_limit(self):
        behavior, pulses = jittered()
        pulses[30] += 0.02
        limits = AcceptanceLimits(max_residual_max_ms=5.0)
        with pytest.raises(DataError, match="largest residual"):
            fit_alignment("STIM_ON", behavior, pulses, limits=limits)

    def test_drift_past_the_limit_is_refused_in_either_direction(self):
        limits = AcceptanceLimits(max_drift_ppm=100.0)
        for scale in (1.0005, 0.9995):
            with pytest.raises(DataError, match="clock drift"):
                fit_alignment("STIM_ON", *jittered(scale=scale), limits=limits)

    def test_a_fit_inside_its_limits_records_them(self, tmp_path):
        limits = AcceptanceLimits(max_residual_rms_ms=1.0, max_drift_ppm=100.0)
        fit = fit_alignment("STIM_ON", *jittered(), limits=limits)
        saved = fit.to_dict()
        assert saved["limits"] == {
            "max_residual_rms_ms": 1.0,
            "max_residual_max_ms": None,
            "max_drift_ppm": 100.0,
        }
        assert saved["warnings"] == []

    def test_a_fit_with_no_limits_says_none_were_set(self):
        assert fit_alignment("STIM_ON", *jittered()).to_dict()["limits"] is None

    def test_a_limit_must_be_a_positive_number(self):
        with pytest.raises(DataError, match="positive"):
            AcceptanceLimits(max_drift_ppm=0.0)


def wave(n=20, period=1.0, start=0.4):
    return start + period * np.arange(n)


class TestAProbesOwnMap:
    # The probe's clock runs 40 ppm fast of NI and started 3 ms later.
    SCALE, OFFSET = 1.00004, 0.003

    def to_probe(self, ni_times):
        return (np.asarray(ni_times) - self.OFFSET) * self.SCALE

    def test_edges_are_paired_one_to_one_and_the_map_recovered(self):
        ni = wave()
        found = streams.map_from_edges("imec0", self.to_probe(ni), ni)
        assert found.n_matched == 20
        assert found.drift_ppm == pytest.approx(-40.0, abs=0.1)
        spikes = np.array([2.25, 7.5, 15.125])
        assert found.to_reference(self.to_probe(spikes)) == pytest.approx(spikes, abs=1e-9)
        assert found.from_reference(spikes) == pytest.approx(self.to_probe(spikes), abs=1e-9)

    def test_a_clock_that_changes_rate_is_followed_piecewise(self):
        ni = wave(40)
        # The probe's clock speeds up half way: no single line fits it.
        probe = np.where(ni < 20, ni, 20 + (ni - 20) * 1.0002) - 0.003
        found = streams.map_from_edges("imec0", probe, ni)
        middle_of_a_period = 20 + (30.5 - 20) * 1.0002 - 0.003
        assert found.to_reference(middle_of_a_period) == pytest.approx(30.5, abs=1e-9)
        assert found.to_reference(0.897) == pytest.approx(0.9, abs=1e-9)
        # The straight line through all the pairs is off by most of a ms there.
        assert abs(found.offset_s + found.scale * 0.897 - 0.9) > 5e-4

    def test_a_stream_that_started_late_pairs_only_what_it_saw(self):
        ni = wave()
        found = streams.map_from_edges("imec0", self.to_probe(ni)[5:], ni)
        assert (found.n_matched, found.n_from, found.n_to) == (15, 15, 20)
        assert found.to_reference(self.to_probe(9.5)) == pytest.approx(9.5, abs=1e-9)

    def test_edges_of_a_different_wave_are_refused(self):
        with pytest.raises(DataError, match="do not record the same wave"):
            streams.map_from_edges("imec0", wave(start=0.9), wave(start=0.4))

    def test_drift_past_the_limit_refuses_the_probe(self):
        ni = wave()
        with pytest.raises(DataError, match="imec0 to nidq is refused: clock drift"):
            streams.map_from_edges(
                "imec0", self.to_probe(ni), ni, limits=AcceptanceLimits(max_drift_ppm=10.0)
            )

    def test_spikes_reach_session_time_through_both_maps(self):
        ni = wave()
        clock = streams.Clock(recording="sha1:AB (25000.0 Hz)", name="run_g0_t0.nidq.bin")
        found = streams.map_from_edges("imec0", self.to_probe(ni), ni, clock=clock)
        behavior, pulses = jittered()
        fit = fit_alignment("STIM_ON", behavior, pulses, recording=clock.recording)
        spike_in_probe = self.to_probe(pulses[10])
        assert found.stream_to_session(fit, spike_in_probe) == pytest.approx(behavior[10], abs=1e-6)
        assert found.session_to_stream(fit, behavior[10]) == pytest.approx(spike_in_probe, abs=1e-6)

    def test_each_probe_of_a_recording_gets_a_map_from_the_binaries(self, tmp_path):
        ni = wave(8)
        run_dir = tmp_path / "run_g0"
        write_nidq(run_dir, {7: list(ni)}, pulse_width_s=0.5, extra_meta=SYNC_META)
        write_imec(run_dir, list(self.to_probe(ni)), probe=0)
        write_imec(run_dir, list(ni - 0.001), probe=1)
        found = streams.align_streams(run_dir)
        assert sorted(found) == ["imec0", "imec1"]
        assert all(one.method == "edges" and one.n_matched == 8 for one in found.values())
        # To the sample: one NI sample is 40 us, one probe sample 33 us.
        assert found["imec0"].to_reference(self.to_probe(4.5)) == pytest.approx(4.5, abs=1e-4)
        assert found["imec1"].to_reference(4.499) == pytest.approx(4.5, abs=1e-4)

    def test_streams_of_different_gates_are_not_aligned_to_each_other(self, tmp_path):
        ni = wave(8)
        run_dir = tmp_path / "run"
        write_nidq(run_dir, {7: list(ni)}, pulse_width_s=0.5, extra_meta=SYNC_META)
        write_imec(run_dir, list(ni), probe=0, name="sim_g1_t0")
        with pytest.raises(DataError, match="g0 t0.*g1 t0|g1 t0.*g0 t0"):
            streams.align_streams(run_dir)

    def test_streams_of_different_triggers_are_refused(self, tmp_path):
        ni = wave(8)
        run_dir = tmp_path / "run"
        write_nidq(run_dir, {7: list(ni)}, pulse_width_s=0.5, extra_meta=SYNC_META)
        write_imec(run_dir, list(ni), probe=0, name="sim_g0_t3")
        with pytest.raises(DataError, match="not from one run, gate and trigger"):
            streams.align_streams(run_dir)

    def test_a_clean_fit_still_says_what_it_cannot_detect(self):
        ni = wave()
        # The probe's file is a whole period off: the fit is as good as ever.
        found = streams.map_from_edges("imec0", ni - 1.0, ni, period_s=1.0)
        assert found.residual_rms_ms == pytest.approx(0.0, abs=1e-6)
        saved = found.to_dict()
        assert "whole number of sync periods (1 s)" in saved["not_detectable"]
        assert saved["sync_period_s"] == 1.0

    def test_a_recording_with_no_probe_says_so(self, tmp_path):
        write_nidq(tmp_path / "run_g0", {7: list(wave(8))}, extra_meta=SYNC_META)
        with pytest.raises(DataError, match="no probe to align"):
            streams.align_streams(tmp_path / "run_g0")

    def test_the_map_is_saved_with_the_pairs_it_is_made_of(self, tmp_path):
        ni = wave()
        (tmp_path / "manifest.yaml").write_text(yaml.safe_dump({"artifacts": []}))
        found = streams.map_from_edges("imec0", self.to_probe(ni), ni)
        path = found.save(tmp_path)
        assert path.name == "alignment_spikeglx_imec0.yaml"
        saved = yaml.safe_load(path.read_text())
        assert saved["method"] == "edges" and saved["n_matched"] == 20
        assert saved["limits"] is None
        pairs = pd.read_csv(tmp_path / saved["edges_file"])
        assert list(pairs.columns) == ["imec0_s", "nidq_s"]
        assert pairs["nidq_s"].to_numpy() == pytest.approx(ni)


VERIFIED = streams.Clock(recording="sha1:AB (25000.0 Hz)", name="run_g0_t0.nidq.bin")
PROBE = streams.Clock(recording="sha1:CD (30000.0 Hz)", name="run_g0_t0.imec0.ap.bin")


class TestImportingCatGTAndTPrime:
    SCALE, OFFSET = 1.00004, 0.003

    NI_META = [
        "niSampRate=25000",
        "nSavedChans=3",
        "typeThis=nidq",
        "acqMnMaXaDw=0,0,2,1",
        "snsMnMaXaDw=0,0,2,1",
        "snsSaveChanSubset=all",
        "syncSourceIdx=1",
        "syncSourcePeriod=1",
        "syncNiChanType=0",
        "syncNiChan=7",
    ]

    def catgt(self, tmp_path, ni, probe, meta=True, gate=0):
        out = tmp_path / "catgt_run_g0"
        (out / "run_g0_imec0").mkdir(parents=True)
        np.savetxt(out / "run_g0_tcat.nidq.xd_2_7_500.txt", ni, fmt="%.6f")
        # Other extractions on the NI stream: the stimulus line, and a line
        # that also happens to pulse for half a second. Neither is the wave.
        np.savetxt(out / "run_g0_tcat.nidq.xd_2_0_0.txt", ni[:3] + 0.2, fmt="%.6f")
        np.savetxt(out / "run_g0_tcat.nidq.xd_2_3_500.txt", ni[:5] + 0.4, fmt="%.6f")
        if meta:
            (out / "run_g0_tcat.nidq.meta").write_text("\n".join(self.NI_META) + "\n")
        (out / "run_g0_imec0" / "run_g0_tcat.imec0.ap.meta").write_text(
            "imSampRate=30000\nnSavedChans=385\ntypeThis=imec\nsnsApLfSy=384,0,1\n"
        )
        np.savetxt(
            out / "run_g0_imec0" / f"run_g{gate}_tcat.imec0.ap.xd_384_6_500.txt",
            probe,
            fmt="%.6f",
        )
        return out

    def test_catgts_edge_files_give_the_same_map(self, tmp_path):
        ni = wave()
        probe = (ni - self.OFFSET) * self.SCALE
        found = streams.align_streams(catgt_dir=self.catgt(tmp_path, ni, probe))
        assert list(found) == ["imec0"]
        assert found["imec0"].method == "catgt"
        assert found["imec0"].n_matched == 20
        assert found["imec0"].drift_ppm == pytest.approx(-40.0, abs=0.5)
        assert found["imec0"].to_reference((7.5 - self.OFFSET) * self.SCALE) == pytest.approx(
            7.5, abs=2e-6
        )
        assert "word 2 bit 7, as the NI meta says" in found["imec0"].evidence
        assert "word 384 bit 6: the SY word, as the imec0 meta says" in found["imec0"].evidence
        # Nothing ties CatGT's NI edges to a raw NI binary here: the map
        # stands alone.
        assert not found["imec0"].reference_verified

    def test_a_pulse_width_alone_does_not_pick_the_ni_file(self, tmp_path):
        # No meta says where the NI wave is, and two files hold 500 ms pulses.
        out = self.catgt(tmp_path, wave(), wave(), meta=False)
        with pytest.raises(DataError, match="nothing says which is the sync wave"):
            streams.align_streams(catgt_dir=out)

    def test_the_caller_can_name_the_file(self, tmp_path):
        ni = wave()
        out = self.catgt(tmp_path, ni, ni - 0.003, meta=False)
        found = streams.align_streams(
            catgt_dir=out, catgt_files={"nidq": out / "run_g0_tcat.nidq.xd_2_7_500.txt"}
        )
        assert found["imec0"].n_matched == 20
        assert "chosen by the caller" in found["imec0"].evidence

    def test_bit_6_of_another_word_is_not_taken_for_sy(self, tmp_path):
        ni = wave()
        out = self.catgt(tmp_path, ni, ni - 0.003)
        # Bit 6 of a word that is not the probe's SY (384, by its meta).
        (out / "run_g0_imec0" / "run_g0_tcat.imec0.ap.xd_384_6_500.txt").rename(
            out / "run_g0_imec0" / "run_g0_tcat.imec0.ap.xd_200_6_500.txt"
        )
        with pytest.raises(DataError, match="0 CatGT extraction.s. for imec0 .*SY word"):
            streams.align_streams(catgt_dir=out)

    def test_without_the_probes_meta_nothing_says_which_word_is_sy(self, tmp_path):
        ni = wave()
        out = self.catgt(tmp_path, ni, ni - 0.003)
        (out / "run_g0_imec0" / "run_g0_tcat.imec0.ap.meta").unlink()
        with pytest.raises(DataError, match="nothing says which word of that stream is SY"):
            streams.align_streams(catgt_dir=out)
        # CatGT's own fyi file is evidence enough.
        (out / "run_g0_fyi.txt").write_text(
            "sync_imec0=D:/out/catgt_run_g0/run_g0_imec0/run_g0_tcat.imec0.ap.xd_384_6_500.txt\n"
        )
        found = streams.align_streams(catgt_dir=out)
        assert "named in CatGT's fyi file" in found["imec0"].evidence

    def test_edge_files_of_different_gates_are_refused(self, tmp_path):
        out = self.catgt(tmp_path, wave(), wave(), gate=1)
        with pytest.raises(DataError, match="not from one run, gate and trigger"):
            streams.align_streams(catgt_dir=out)

    def test_pulses_that_are_not_half_the_sync_period_are_refused(self, tmp_path):
        out = self.catgt(tmp_path, wave(), wave())
        meta = out / "run_g0_tcat.nidq.meta"
        meta.write_text(meta.read_text().replace("syncSourcePeriod=1", "syncSourcePeriod=2"))
        with pytest.raises(DataError, match="these are not the sync wave"):
            streams.align_streams(catgt_dir=out)

    def test_a_catgt_directory_with_no_edge_files_says_so(self, tmp_path):
        (tmp_path / "empty").mkdir()
        with pytest.raises(DataError, match="no CatGT edge file"):
            streams.catgt_sync_edges(tmp_path / "empty")

    def test_tprimes_conversion_is_a_map(self, tmp_path):
        ni = wave()
        probe = (ni - self.OFFSET) * self.SCALE
        np.savetxt(tmp_path / "in.txt", probe, fmt="%.9f")
        np.savetxt(tmp_path / "out.txt", ni, fmt="%.9f")
        imported = streams.map_from_tprime("imec0", tmp_path / "in.txt", tmp_path / "out.txt")
        assert imported.method == "tprime"
        assert imported.to_reference((7.5 - self.OFFSET) * self.SCALE) == pytest.approx(
            7.5, abs=1e-8
        )
        # Standalone: the output does not say which clock TPrime converted to.
        assert not imported.reference_verified
        ours = streams.map_from_edges("imec0", probe, ni, clock=VERIFIED, input_clock=PROBE)
        with pytest.raises(DataError, match="tprime map of imec0 is not compared"):
            streams.disagreement_ms(ours, imported)
        same_clocks = streams.map_from_edges(
            "imec0", probe, ni, paired=True, clock=VERIFIED, input_clock=PROBE
        )
        assert streams.disagreement_ms(ours, same_clocks) == pytest.approx(0.0, abs=1e-4)

    def test_a_verified_ni_reference_says_nothing_of_the_input_origin(self):
        ni = wave()
        ours = streams.map_from_edges("imec0", ni - 0.003, ni, clock=VERIFIED, input_clock=PROBE)
        # Same NI reference; nothing shows where this map's probe times start.
        other = streams.map_from_edges("imec0", ni - 0.003, ni, paired=True, clock=VERIFIED)
        with pytest.raises(DataError, match="its input clock is unverified"):
            streams.disagreement_ms(ours, other)
        elsewhere = streams.Clock(recording="sha1:EF (30000.0 Hz)", name=PROBE.name)
        moved = streams.map_from_edges(
            "imec0", ni - 0.003, ni, paired=True, clock=VERIFIED, input_clock=elsewhere
        )
        with pytest.raises(DataError, match="different input clocks"):
            streams.disagreement_ms(ours, moved)

    def test_maps_of_different_streams_are_not_compared(self):
        ni = wave()
        first = streams.map_from_edges("imec0", ni - 0.003, ni, clock=VERIFIED, input_clock=PROBE)
        second = streams.map_from_edges("imec1", ni - 0.003, ni, clock=VERIFIED, input_clock=PROBE)
        with pytest.raises(DataError, match="two different streams .imec0, imec1."):
            streams.disagreement_ms(first, second)

    def test_a_tprime_output_shifted_by_a_period_shows_as_disagreement(self, tmp_path):
        ni = wave()
        ours = streams.map_from_edges("imec0", ni - 0.003, ni, clock=VERIFIED, input_clock=PROBE)
        shifted = streams.map_from_edges(
            "imec0", ni - 0.003, ni + 1.0, paired=True, clock=VERIFIED, input_clock=PROBE
        )
        assert streams.disagreement_ms(ours, shifted) == pytest.approx(1000.0, abs=1e-3)

    def test_a_tprime_pair_of_different_lengths_is_refused(self, tmp_path):
        np.savetxt(tmp_path / "in.txt", wave(10))
        np.savetxt(tmp_path / "out.txt", wave(9))
        with pytest.raises(DataError, match="one output per input"):
            streams.map_from_tprime("imec0", tmp_path / "in.txt", tmp_path / "out.txt")


def identity_fit() -> AlignmentFit:
    return AlignmentFit(
        event="STIM_ON",
        offset_s=0.0,
        scale=1.0,
        t0_behavior_s=0.0,
        n_behavior=3,
        n_pulses=3,
        n_matched=3,
        residual_rms_ms=0.0,
        residual_max_ms=0.0,
    )


class TestPhotodiodeMatchingIsOneToOne:
    def test_one_edge_is_not_given_to_two_events(self):
        # Two armed events a frame apart light the patch once. The second
        # used to be measured against the first one's edge: 14 ms for a
        # display that takes 30.
        report = measure_latency([1.000, 1.016, 2.000], [1.030, 2.030], identity_fit())
        assert report.n_matched == 2
        assert report.min_latency_ms == pytest.approx(30.0)
        assert report.max_latency_ms == pytest.approx(30.0)

    def test_separate_events_measure_as_before(self):
        report = measure_latency([1.0, 2.0, 3.0], [1.012, 2.012, 3.012], identity_fit())
        assert report.n_matched == 3
        assert report.median_latency_ms == pytest.approx(12.0)

    def test_diode_against_ttl_is_signed_and_needs_no_clock_fit(self, tmp_path):
        ttl = [1.0, 2.0, 3.0, 4.0]
        # The diode leads the TTL by 3 ms: a software pulse sent after the flip.
        write_nidq(
            tmp_path / "run_g0",
            {1: ttl},
            analog_edges=[time - 0.003 for time in ttl],
            analog_high_s=0.01,
        )
        run = run_with({}, photodiode=["STIM_ON", "REWARD"])
        pairings = diode_against_ttl(run, tmp_path / "run_g0", {"STIM_ON": 1})
        assert list(pairings) == ["STIM_ON"]  # REWARD has no TTL in the recording
        summary = pairings["STIM_ON"].to_dict()
        assert summary["median_ms"] == pytest.approx(-3.0, abs=0.05)
        assert (summary["n_matched"], summary["unmatched_ttl"]) == (4, 0)


class TestTheReferenceClock:
    """A probe map is chained with a session fit only when both are shown
    to be on one NI recording's clock. CatGT and TPrime output is not
    assumed to keep the raw file's time origin, even for the same run."""

    RAW_WAVE = [1.0, 2.0, 3.0, 4.0]

    def raw(self, tmp_path, run="runA"):
        """A raw NI binary whose sync wave is on digital bit 0."""
        return write_nidq(
            tmp_path / "raw",
            {0: self.RAW_WAVE},
            duration_s=6.0,
            pulse_width_s=0.5,
            saved_counts=True,
            name=f"{run}_g0_t0",
            extra_meta=[
                "syncSourceIdx=1",
                "syncSourcePeriod=1",
                "syncNiChanType=0",
                "syncNiChan=0",
            ],
        )

    def catgt_files(self, tmp_path, run, ni_edges, probe_edges):
        out = tmp_path / "catgt"
        out.mkdir(exist_ok=True)
        ni_file = out / f"{run}_g0_tcat.nidq.xd_2_0_500.txt"
        probe_file = out / f"{run}_g0_tcat.imec0.ap.xd_384_6_500.txt"
        np.savetxt(ni_file, ni_edges, fmt="%.6f")
        np.savetxt(probe_file, probe_edges, fmt="%.6f")
        return {"nidq": ni_file, "imec0": probe_file}

    def session_fit(self, files):
        behavior, pulses = jittered()
        return fit_alignment(
            "STIM_ON",
            behavior,
            pulses,
            recording=spikeglx.recording_id(files["bin_path"], files["meta_path"]),
        )

    def test_catgt_edges_of_a_different_named_run_are_refused(self, tmp_path):
        self.raw(tmp_path, run="runA")
        edges = np.array(self.RAW_WAVE)
        chosen = self.catgt_files(tmp_path, "runB", edges, edges - 0.010)
        with pytest.raises(DataError, match="run 'runB' g0.*run 'runA' g0"):
            streams.align_streams(tmp_path / "raw", catgt_files=chosen)

    def test_the_same_run_with_a_moved_ni_origin_stands_alone(self, tmp_path):
        files = self.raw(tmp_path, run="runA")
        # CatGT's output starts a quarter second into the raw file.
        edges = np.array(self.RAW_WAVE) - 0.25
        chosen = self.catgt_files(tmp_path, "runA", edges, edges - 0.010)
        found = streams.align_streams(tmp_path / "raw", catgt_files=chosen)["imec0"]
        assert found.n_matched == 4  # the map itself is kept
        assert not found.reference_verified
        assert "a different time origin" in found.reference_note
        assert found.to_dict()["reference_clock"]["verified"] is False
        with pytest.raises(DataError, match="reference clock is unverified"):
            found.stream_to_session(self.session_fit(files), [2.0])
        with pytest.raises(DataError, match="reference clock is unverified"):
            found.session_to_stream(self.session_fit(files), [1001.0])

    def test_an_origin_moved_by_a_whole_period_is_caught_by_the_count(self, tmp_path):
        self.raw(tmp_path, run="runA")
        # Every edge sits on a raw edge, and there is one fewer.
        edges = np.array(self.RAW_WAVE[1:]) - 1.0
        chosen = self.catgt_files(tmp_path, "runA", edges, edges - 0.010)
        found = streams.align_streams(tmp_path / "raw", catgt_files=chosen)["imec0"]
        assert not found.reference_verified
        assert "3 sync edges" in found.reference_note

    def test_catgt_edges_that_are_the_raw_binarys_are_verified_and_chain(self, tmp_path):
        files = self.raw(tmp_path, run="runA")
        edges = np.array(self.RAW_WAVE)
        chosen = self.catgt_files(tmp_path, "runA", edges, edges - 0.010)
        found = streams.align_streams(tmp_path / "raw", catgt_files=chosen)["imec0"]
        assert found.reference_verified
        assert found.reference_recording == spikeglx.recording_id(
            files["bin_path"], files["meta_path"]
        )
        fit = self.session_fit(files)
        # A spike 10 ms before NI time 2.5 s on the probe's clock.
        assert found.stream_to_session(fit, [2.49]) == pytest.approx(
            fit.to_behavior([2.5]), abs=1e-9
        )

    def test_a_fit_against_another_recording_is_not_chained(self, tmp_path):
        self.raw(tmp_path, run="runA")
        edges = np.array(self.RAW_WAVE)
        chosen = self.catgt_files(tmp_path, "runA", edges, edges - 0.010)
        found = streams.align_streams(tmp_path / "raw", catgt_files=chosen)["imec0"]
        behavior, pulses = jittered()
        other = fit_alignment("STIM_ON", behavior, pulses, recording="sha1:00 (25000.0 Hz)")
        with pytest.raises(DataError, match="two different clocks"):
            found.stream_to_session(other, [2.0])
        with pytest.raises(DataError, match="does not say which recording"):
            found.stream_to_session(fit_alignment("STIM_ON", behavior, pulses), [2.0])

    def test_catgt_without_a_raw_recording_is_a_map_of_its_own(self, tmp_path):
        edges = np.array(self.RAW_WAVE)
        chosen = self.catgt_files(tmp_path, "runA", edges, edges - 0.010)
        found = streams.align_streams(catgt_files=chosen)["imec0"]
        assert found.to_reference([2.49]) == pytest.approx([2.5])
        assert not found.reference_verified
        assert "no single raw binary" in found.reference_note

    def tprime(self, tmp_path, run="runA", shift=0.0):
        edges = np.array(self.RAW_WAVE)
        out = tmp_path / "tprime"
        out.mkdir(exist_ok=True)
        paths = {
            "in": out / f"{run}_g0_tcat.imec0.ap.xd_384_6_500.txt",
            "out": out / "imec0_sync_in_ni_time.txt",
            "to": out / f"{run}_g0_tcat.nidq.xd_2_0_500.txt",
        }
        np.savetxt(paths["in"], edges - 0.010, fmt="%.6f")
        np.savetxt(paths["out"], edges + shift, fmt="%.6f")
        np.savetxt(paths["to"], edges + shift, fmt="%.6f")
        return paths

    def test_a_tprime_conversion_claims_no_clock_by_itself(self, tmp_path):
        files = self.raw(tmp_path)
        paths = self.tprime(tmp_path)
        found = streams.map_from_tprime(
            "imec0", paths["in"], paths["out"], neural_run_dir=tmp_path / "raw"
        )
        assert not found.reference_verified
        assert "-tostream was not named" in found.reference_note
        with pytest.raises(DataError, match="reference clock is unverified"):
            found.stream_to_session(self.session_fit(files), [2.0])

    def test_a_tprime_conversion_to_the_raw_ni_clock_is_verified(self, tmp_path):
        files = self.raw(tmp_path)
        paths = self.tprime(tmp_path)
        found = streams.map_from_tprime(
            "imec0",
            paths["in"],
            paths["out"],
            tostream_path=paths["to"],
            neural_run_dir=tmp_path / "raw",
        )
        assert found.reference_verified
        fit = self.session_fit(files)
        assert found.stream_to_session(fit, [2.49]) == pytest.approx(
            fit.to_behavior([2.5]), abs=1e-9
        )

    def test_a_tprime_reference_with_a_moved_origin_stands_alone(self, tmp_path):
        self.raw(tmp_path)
        paths = self.tprime(tmp_path, shift=-0.25)
        found = streams.map_from_tprime(
            "imec0",
            paths["in"],
            paths["out"],
            tostream_path=paths["to"],
            neural_run_dir=tmp_path / "raw",
        )
        assert not found.reference_verified
        assert "a different time origin" in found.reference_note

    def test_a_tprime_reference_from_another_named_run_is_refused(self, tmp_path):
        self.raw(tmp_path, run="runA")
        paths = self.tprime(tmp_path, run="runB")
        with pytest.raises(DataError, match="different recordings are not combined"):
            streams.map_from_tprime(
                "imec0",
                paths["in"],
                paths["out"],
                tostream_path=paths["to"],
                neural_run_dir=tmp_path / "raw",
            )

    def test_maps_read_from_the_binaries_are_on_the_ni_binarys_clock(self, tmp_path):
        ni = wave(8)
        run_dir = tmp_path / "run_g0"
        files = write_nidq(run_dir, {7: list(ni)}, pulse_width_s=0.5, extra_meta=SYNC_META)
        write_imec(run_dir, list(ni - 0.001))
        found = streams.align_streams(run_dir)["imec0"]
        assert found.reference_verified
        assert found.reference_recording == spikeglx.recording_id(
            files["bin_path"], files["meta_path"]
        )


class TestARecordingsIdentity:
    """A recording is identified by its content or by the exact local file,
    never by what it is called and how long it is."""

    META = ["syncSourceIdx=1", "syncSourcePeriod=1", "syncNiChanType=0", "syncNiChan=0"]
    SHA = "fileSHA1=B209BBB956A9F6371625C118D651DBE9AED4051D"
    SIZE = f"fileSizeBytes={5 * 25000 * 3 * 2}"

    def recording(self, directory, pulses, extra=()):
        return write_nidq(
            directory,
            {0: pulses},
            duration_s=5.0,
            pulse_width_s=0.5,
            saved_counts=True,
            extra_meta=[*self.META, *extra],
        )

    def test_two_binaries_with_one_name_and_length_are_two_recordings(self, tmp_path):
        first = self.recording(tmp_path / "a", [1.0, 2.0, 3.0])
        second = self.recording(tmp_path / "b", [1.2, 2.2, 3.2])
        assert first["bin_path"].name == second["bin_path"].name
        assert first["bin_path"].stat().st_size == second["bin_path"].stat().st_size
        one = spikeglx.recording_identity(**first)
        two = spikeglx.recording_identity(**second)
        assert one.name == two.name
        assert one.key != two.key

    def test_a_map_on_one_is_not_chained_with_a_fit_on_the_other(self, tmp_path):
        first = self.recording(tmp_path / "a", [1.0, 2.0, 3.0])
        self.recording(tmp_path / "b", [1.2, 2.2, 3.2])
        write_imec(tmp_path / "b", [1.19, 2.19, 3.19], duration_s=5.0)
        found = streams.align_streams(tmp_path / "b")["imec0"]
        behavior, pulses = jittered()
        identity = spikeglx.recording_identity(**first)
        fit = fit_alignment(
            "STIM_ON", behavior, pulses, recording=identity.key, recording_name=identity.name
        )
        with pytest.raises(DataError, match="two different clocks, whatever the files are called"):
            found.stream_to_session(fit, [2.0])

    def test_the_same_file_is_the_same_recording(self, tmp_path):
        files = self.recording(tmp_path / "a", [1.0, 2.0, 3.0])
        write_imec(tmp_path / "a", [0.99, 1.99, 2.99], duration_s=5.0)
        found = streams.align_streams(tmp_path / "a")["imec0"]
        identity = spikeglx.recording_identity(**files)
        assert found.reference_recording == identity.key
        assert identity.kind == "local-file"
        behavior, pulses = jittered()
        fit = fit_alignment("STIM_ON", behavior, pulses, recording=identity.key)
        assert found.stream_to_session(fit, [1.99]) == pytest.approx(
            fit.to_behavior([2.0]), abs=1e-9
        )

    def test_a_stale_sidecar_does_not_make_two_binaries_one(self, tmp_path):
        # The first recording's meta, with its checksum and size, copied
        # beside a different binary of the same size.
        first = self.recording(tmp_path / "a", [1.0, 2.0, 3.0], extra=[self.SHA, self.SIZE])
        second = self.recording(tmp_path / "b", [1.2, 2.2, 3.2])
        second["meta_path"].write_text(first["meta_path"].read_text())
        one = spikeglx.recording_identity(**first)
        two = spikeglx.recording_identity(**second)
        assert one.stated_sha1 == two.stated_sha1 == self.SHA.split("=")[1]
        assert one.key != two.key
        assert one.stated_sha1 not in one.key
        # And the guard that uses the key tells them apart.
        write_imec(tmp_path / "b", [1.19, 2.19, 3.19], duration_s=5.0)
        found = streams.align_streams(tmp_path / "b")["imec0"]
        behavior, pulses = jittered()
        fit = fit_alignment("STIM_ON", behavior, pulses, recording=one.key)
        with pytest.raises(DataError, match="two different clocks"):
            found.stream_to_session(fit, [2.0])

    def test_a_copy_is_a_different_key_even_with_the_same_checksum(self, tmp_path):
        sha = [self.SHA, self.SIZE]
        first = self.recording(tmp_path / "a", [1.0, 2.0, 3.0], extra=sha)
        copy = self.recording(tmp_path / "b", [1.0, 2.0, 3.0], extra=sha)
        one = spikeglx.recording_identity(**first)
        assert one.kind == "local-file"
        assert one.key != spikeglx.recording_identity(**copy).key
        # Asked again of the same file, it is the same.
        assert one.key == spikeglx.recording_identity(**first).key

    def test_a_meta_for_a_file_of_another_size_identifies_nothing(self, tmp_path):
        files = self.recording(
            tmp_path / "a", [1.0, 2.0, 3.0], extra=[self.SHA, "fileSizeBytes=12"]
        )
        with pytest.raises(DataError, match="this meta describes a different recording"):
            spikeglx.recording_identity(**files)

    def test_the_sample_clock_is_part_of_the_identity(self, tmp_path):
        files = self.recording(tmp_path / "a", [1.0], extra=["firstSample=0"])
        before = spikeglx.recording_identity(**files).key
        meta = files["meta_path"]
        meta.write_text(meta.read_text().replace("firstSample=0", "firstSample=779283"))
        assert spikeglx.recording_identity(**files).key != before

    def test_no_local_path_is_in_the_identity_or_the_saved_map(self, tmp_path):
        files = self.recording(tmp_path / "a", [1.0, 2.0, 3.0])
        write_imec(tmp_path / "a", [0.99, 1.99, 2.99], duration_s=5.0)
        identity = spikeglx.recording_identity(**files)
        assert str(tmp_path) not in identity.key and tmp_path.name not in identity.key
        found = streams.align_streams(tmp_path / "a")["imec0"]
        (tmp_path / "manifest.yaml").write_text(yaml.safe_dump({"artifacts": []}))
        saved = found.save(tmp_path).read_text()
        assert str(tmp_path) not in saved
        stored = yaml.safe_load(saved)
        assert stored["reference_clock"]["recording_name"] == files["bin_path"].name
        assert stored["input_clock"]["verified"] is True
