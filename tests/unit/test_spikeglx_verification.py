"""Tests for synthetic SpikeGLX writer, edge decoding oracle agreement,
offline event recovery, CLI verify-recording, sync bench verifier, and
require-mode SpikeGLX command-server checks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import yaml

from alhazen.analysis import streams
from alhazen.analysis.io import spikeglx
from alhazen.analysis.verify_recording import (
    AmbiguousMatchError,
    ExtraEdgeError,
    MissingEdgeError,
    RecordingIdentityMismatchError,
    VerificationLimits,
    load_limits,
    read_sync_bench_expected,
    recover_events,
    verify_sync_bench,
)
from alhazen.cli.main import main as cli_main
from alhazen.config.models import RecordingConfig, SessionInfo
from alhazen.data.manifest import write_manifest
from alhazen.devices.recording import (
    SAVING,
    UNAVAILABLE,
    RecordingMonitor,
    SpikeGLXRecording,
)
from alhazen.devices.sync_bench_schema import SyncBenchEvent, SyncBenchExpected
from alhazen.errors import DataError, SessionError
from alhazen.testing.spikeglx import (
    ClockModel,
    DigitalEvent,
    write_synthetic_spikeglx_run,
)

# ------------------------------------------------------------------ test oracle
# Reference offline decoder logic (test-only oracle; never imported by src/).


def _oracle_scan_digital_word(
    bin_path: Path, dw_index: int, nchan: int, min_width: int = 2
) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    nframes = bin_path.stat().st_size // (nchan * 2)
    mm = np.memmap(bin_path, dtype=np.int16, mode="r", shape=(nframes, nchan))
    rise_parts: list[list[np.ndarray]] = [[] for _ in range(16)]
    fall_parts: list[list[np.ndarray]] = [[] for _ in range(16)]
    prev = np.zeros(16, dtype=np.int8)
    chunk = 4_000_000
    for start in range(0, nframes, chunk):
        word = np.asarray(mm[start : start + chunk, dw_index]).astype(np.uint16)
        if word.size == 0:
            continue
        for bit in range(16):
            state = ((word >> bit) & 1).astype(np.int8)
            delta = np.diff(np.concatenate(([prev[bit]], state)))
            rise_parts[bit].append(np.flatnonzero(delta > 0) + start)
            fall_parts[bit].append(np.flatnonzero(delta < 0) + start)
            prev[bit] = state[-1]
    out: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for bit in range(16):
        rises = np.concatenate(rise_parts[bit]) if rise_parts[bit] else np.empty(0, int)
        falls = np.concatenate(fall_parts[bit]) if fall_parts[bit] else np.empty(0, int)
        if rises.size == 0:
            continue
        idx = np.searchsorted(falls, rises, side="right")
        valid = idx < falls.size
        widths = np.full(rises.size, -1, dtype=np.int64)
        widths[valid] = falls[idx[valid]] - rises[valid]
        keep = (widths >= min_width) | (widths < 0)
        if keep.any():
            out[bit] = (rises[keep], widths[keep])
    return out


# -------------------------------------------------------------- fixture helper


def _make_session_run(
    run_dir: Path,
    *,
    events_rows: list[dict[str, Any]],
    event_lines: dict[str, str],
    recorded_bits: dict[str, int] | None = None,
    pointer_verification: dict[str, Any] | None = None,
    pointer_run_glob: str | None = None,
) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    base = "sub-s01_ses-001_run-01_task-demo"
    pd.DataFrame([{"trial": 0, "outcome": "COMPLETED"}]).to_csv(
        run_dir / f"{base}_trials.csv", index=False
    )
    pd.DataFrame(events_rows).to_csv(run_dir / f"{base}_events.csv", index=False)
    pd.DataFrame(columns=["trial", "frame", "t"]).to_csv(
        run_dir / f"{base}_frames.csv", index=False
    )
    sync_cfg: dict[str, Any] = {"backend": "nidaq", "event_lines": event_lines}
    if recorded_bits is not None:
        sync_cfg["recorded_bits"] = recorded_bits
    snapshot = {"config": {"rig": {"devices": {"sync": sync_cfg}}}}
    (run_dir / "config_snapshot.yaml").write_text(yaml.safe_dump(snapshot), encoding="utf-8")
    if pointer_verification is not None or pointer_run_glob is not None:
        pointer: dict[str, Any] = {"schema_version": 1, "system": "spikeglx"}
        if pointer_run_glob is not None:
            pointer["run_glob"] = pointer_run_glob
        if pointer_verification is not None:
            pointer["verification"] = pointer_verification
        (run_dir / "recording_pointer.yaml").write_text(yaml.safe_dump(pointer), encoding="utf-8")
    write_manifest(run_dir, run_dir / "manifest.yaml")
    return run_dir


# ------------------------------------------- 1 & 2: writer + oracle agreement


class TestSyntheticWriterAndOracleAgreement:
    def test_edge_decoding_agrees_with_oracle_on_glitches_adjacent_simultaneous_and_eof(
        self, tmp_path
    ):
        rate = 1000.0
        events = [
            # Bit 0: 1-sample glitch (dropped at min_width=2), then two adjacent 3-sample pulses
            DigitalEvent(bit=0, start_s=0.100, duration_samples=1),
            DigitalEvent(bit=0, start_s=0.200, duration_samples=3),
            DigitalEvent(bit=0, start_s=0.204, duration_samples=3),
            # Bit 1 & Bit 2: simultaneous rises on the exact same sample
            DigitalEvent(bit=1, start_s=0.500, duration_s=0.005),
            DigitalEvent(bit=2, start_s=0.500, duration_s=0.010),
            # Bit 3: level spanning file end (unterminated)
            DigitalEvent(bit=3, start_s=1.500, duration_s=None),
            # Bit 14: high bit (tests uint16/int16 sign safety)
            DigitalEvent(bit=14, start_s=0.800, duration_s=0.005),
            # Bit 15: MSB (negative int16 values)
            DigitalEvent(bit=15, start_s=1.000, duration_s=0.005),
        ]
        synth = write_synthetic_spikeglx_run(
            tmp_path / "sglx_g0",
            duration_s=2.0,
            ni_rate_hz=rate,
            events=events,
            ni_sync_kind="none",
        )
        # Scan with small chunk size so transitions cross chunk boundaries.
        scanned = spikeglx.scan_digital_word(
            synth.ni_bin, synth.ni_meta, min_width_samples=2, chunk_samples=150
        )
        meta = spikeglx.parse_meta(synth.ni_meta)
        nchan = int(meta["nSavedChans"])
        dw_col = spikeglx.digital_word_column(meta, synth.ni_meta)
        oracle = _oracle_scan_digital_word(synth.ni_bin, dw_col, nchan, min_width=2)

        assert set(scanned) == set(oracle) == {0, 1, 2, 3, 14, 15}
        for bit, (oracle_rises, oracle_widths) in oracle.items():
            assert np.array_equal(scanned[bit].rises, oracle_rises)
            assert np.array_equal(scanned[bit].widths, oracle_widths)

        # Glitch on bit 0 at sample 100 was dropped; both adjacent pulses survived.
        assert scanned[0].rises.tolist() == [200, 204]
        assert scanned[0].falls.tolist() == [203, 207]
        # Simultaneous bits 1 and 2 rose on the same sample 500.
        assert scanned[1].rises.tolist() == [500]
        assert scanned[2].rises.tolist() == [500]
        # Bit 3 is an unterminated level spanning file end.
        assert scanned[3].has_unterminated
        assert scanned[3].rises.tolist() == [1500]
        assert scanned[3].falls.tolist() == []
        assert scanned[3].widths.tolist() == [-1]

        # digital_word_edges with min_width_samples=2 also drops the 1-sample glitch.
        filtered_times = spikeglx.digital_word_edges(
            synth.ni_bin, synth.ni_meta, bit_index=0, min_width_samples=2
        )
        assert np.allclose(filtered_times, [0.200, 0.204], atol=1e-6)

    def test_ni_to_imec_mapping_with_drift_beats_nominal_rate_ratio(self, tmp_path):
        # 200 ppm drift over 60 s = 12 ms (~360 imec samples) error if using nominal ratio.
        clock = ClockModel(
            host_to_ni_offset_s=1.25,
            host_to_ni_drift_ppm=50.0,
            ni_to_imec_offset_s=0.015,
            ni_to_imec_drift_ppm=200.0,
        )
        ni_event_times = [5.0, 15.0, 30.0, 45.0, 55.0]
        synth = write_synthetic_spikeglx_run(
            tmp_path / "drift_g0",
            duration_s=60.0,
            ni_rate_hz=2500.0,
            imec_rate_hz=3000.0,
            clock=clock,
            include_imec=True,
            ni_sync_kind="digital",
            ni_sync_chan=15,
            events=[DigitalEvent(bit=1, start_s=t, duration_s=0.005) for t in ni_event_times],
        )
        smaps = streams.align_streams(synth.run_dir)
        smap = smaps["imec0"]
        assert smap.drift_ppm == pytest.approx(-200.0, abs=5.0)

        ni_samples = np.asarray(synth.planted_ni_rises[1], dtype=np.int64)
        mapped = smap.reference_samples_to_stream_samples(
            ni_samples, reference_rate_hz=2500.0, stream_rate_hz=3000.0
        )
        expected = np.rint(
            np.asarray([clock.ni_to_imec(s / 2500.0) for s in ni_samples]) * 3000.0
        ).astype(np.int64)
        # Sync-based mapping holds within 1 sample across the entire 60 s drifted run.
        assert np.max(np.abs(mapped - expected)) <= 1
        # Nominal rate ratio without drift correction would be off by dozens of samples.
        nominal = np.rint(ni_samples * (3000.0 / 2500.0)).astype(np.int64)
        assert np.max(np.abs(nominal - expected)) > 30


# -------------------------------------------------------- 3: event recovery


class TestEventRecovery:
    def _build_clean_pair(self, tmp_path: Path, *, include_imec: bool = True):
        clock = ClockModel(
            host_to_ni_offset_s=2.0,
            host_to_ni_drift_ppm=80.0,
            ni_to_imec_offset_s=0.02,
            ni_to_imec_drift_ppm=150.0,
        )
        # Non-uniform inter-trial intervals so alignment is unambiguous.
        trial_starts_host = [1.0, 2.3, 4.1, 5.5, 7.6]
        stim_on_host = [t + 0.3 for t in trial_starts_host]
        events_rows: list[dict[str, Any]] = []
        host_events: list[DigitalEvent] = []
        for trial, (t_start, t_stim) in enumerate(
            zip(trial_starts_host, stim_on_host, strict=True)
        ):
            t_end = t_start + 0.8
            # Level event with explicit host rise & fall times (as session B writes).
            events_rows.append(
                {
                    "trial": trial,
                    "t": t_start,
                    "event": "TRIAL_START",
                    "t_rise_host_s": t_start,
                    "t_fall_host_s": t_end,
                    "sync_kind": "level",
                }
            )
            host_events.append(DigitalEvent(bit=0, start_s=t_start, duration_s=t_end - t_start))
            # Short 5 ms pulse event.
            events_rows.append(
                {
                    "trial": trial,
                    "t": t_stim,
                    "event": "STIM_ON",
                    "payload_json": json.dumps({"t_rise_host_s": t_stim, "sync_kind": "pulse"}),
                }
            )
            host_events.append(DigitalEvent(bit=2, start_s=t_stim, duration_s=0.005))

        synth = write_synthetic_spikeglx_run(
            tmp_path / "sglx_g0",
            duration_s=12.0,
            run_name="exp01",
            gate=0,
            trigger=0,
            ni_rate_hz=2500.0,
            imec_rate_hz=3000.0,
            clock=clock,
            include_imec=include_imec,
            ni_sync_kind="digital",
            ni_sync_chan=15,
            host_events=host_events,
        )
        run_dir = _make_session_run(
            tmp_path / "session",
            events_rows=events_rows,
            event_lines={"TRIAL_START": "Dev1/port0/line0", "STIM_ON": "Dev1/port0/line2"},
            recorded_bits={"TRIAL_START": 0, "STIM_ON": 2},
            pointer_verification={
                "run_name": "exp01",
                "gate": 0,
                "trigger": 0,
                "verified": True,
            },
        )
        return run_dir, synth, clock

    def test_clean_recovery_of_levels_pulses_and_imec_samples(self, tmp_path):
        run_dir, synth, clock = self._build_clean_pair(tmp_path, include_imec=True)
        from alhazen.analysis.io.session import load_run

        result = recover_events(load_run(run_dir), synth.run_dir)
        assert len(result.recovered) == 10
        assert result.counts_per_event["TRIAL_START"]["matched"] == 5
        assert result.counts_per_event["STIM_ON"]["matched"] == 5
        assert result.fit.drift_ppm == pytest.approx(80.0, abs=35.0)
        assert result.latency is not None
        assert result.latency.max_ms < 1.0

        # Exact NI samples and drift-corrected imec0 samples.
        trial_evs = [e for e in result.recovered if e.event == "TRIAL_START"]
        assert [e.ni_rise_sample for e in trial_evs] == synth.planted_ni_rises[0]
        assert [e.ni_fall_sample for e in trial_evs] == synth.planted_ni_falls[0]
        for ev in trial_evs:
            expected_im = round(clock.ni_to_imec(ev.ni_rise_sample / 2500.0) * 3000.0)
            assert abs(ev.imec_rise_samples["imec0"] - expected_im) <= 1

    def test_missing_edge_raises_missing_edge_error(self, tmp_path):
        run_dir, synth, _ = self._build_clean_pair(tmp_path, include_imec=False)
        # Drop the last STIM_ON pulse by rewriting NI without it.
        from alhazen.analysis.io.session import load_run

        run = load_run(run_dir)
        # Overwrite NI binary with one fewer STIM_ON pulse.
        kept_host = [
            DigitalEvent(bit=0, start_s=t, duration_s=0.8) for t in [1.0, 2.3, 4.1, 5.5, 7.6]
        ] + [DigitalEvent(bit=2, start_s=t + 0.3, duration_s=0.005) for t in [1.0, 2.3, 4.1, 5.5]]
        sglx2 = write_synthetic_spikeglx_run(
            tmp_path / "sglx_missing",
            duration_s=12.0,
            run_name="exp01",
            gate=0,
            trigger=0,
            ni_rate_hz=2500.0,
            clock=synth.clock,
            host_events=kept_host,
        )
        with pytest.raises(MissingEdgeError, match="STIM_ON"):
            recover_events(run, sglx2.run_dir)

    def test_extra_edge_on_mapped_bit_raises_extra_edge_error(self, tmp_path):
        run_dir, synth, _ = self._build_clean_pair(tmp_path, include_imec=False)
        from alhazen.analysis.io.session import load_run

        run = load_run(run_dir)
        extra_host = (
            [DigitalEvent(bit=0, start_s=t, duration_s=0.8) for t in [1.0, 2.3, 4.1, 5.5, 7.6]]
            + [
                DigitalEvent(bit=2, start_s=t + 0.3, duration_s=0.005)
                for t in [1.0, 2.3, 4.1, 5.5, 7.6]
            ]
            + [DigitalEvent(bit=2, start_s=9.0, duration_s=0.005)]
        )
        sglx2 = write_synthetic_spikeglx_run(
            tmp_path / "sglx_extra",
            duration_s=12.0,
            run_name="exp01",
            gate=0,
            trigger=0,
            ni_rate_hz=2500.0,
            clock=synth.clock,
            host_events=extra_host,
        )
        with pytest.raises(ExtraEdgeError, match="extra edge"):
            recover_events(run, sglx2.run_dir)

    def test_ambiguous_matching_raises_ambiguous_match_error(self, tmp_path):
        run_dir, synth, _ = self._build_clean_pair(tmp_path, include_imec=False)
        from alhazen.analysis.io.session import load_run

        run = load_run(run_dir)
        # Plant two STIM_ON pulses 20 ms apart (both within 100 ms tolerance of trial 0).
        ambig_host = (
            [DigitalEvent(bit=0, start_s=t, duration_s=0.8) for t in [1.0, 2.3, 4.1, 5.5, 7.6]]
            + [
                DigitalEvent(bit=2, start_s=t + 0.3, duration_s=0.005)
                for t in [1.0, 2.3, 4.1, 5.5, 7.6]
            ]
            + [DigitalEvent(bit=2, start_s=1.32, duration_s=0.005)]
        )
        sglx2 = write_synthetic_spikeglx_run(
            tmp_path / "sglx_ambig",
            duration_s=12.0,
            run_name="exp01",
            gate=0,
            trigger=0,
            ni_rate_hz=2500.0,
            clock=synth.clock,
            host_events=ambig_host,
        )
        with pytest.raises(AmbiguousMatchError, match="ambiguous"):
            recover_events(run, sglx2.run_dir)

    @pytest.mark.parametrize(
        ("run_name", "gate", "trigger", "expected_msg"),
        [
            ("other_run", 0, 0, "run 'other_run' != expected 'exp01'"),
            ("exp01", 1, 0, "gate g1 != expected g0"),
            ("exp01", 0, 2, "trigger t2 != expected t0"),
        ],
    )
    def test_recording_identity_mismatch_refuses(
        self, tmp_path, run_name, gate, trigger, expected_msg
    ):
        run_dir, synth, _ = self._build_clean_pair(tmp_path, include_imec=False)
        from alhazen.analysis.io.session import load_run

        wrong = write_synthetic_spikeglx_run(
            tmp_path / f"wrong_{run_name}_{gate}_{trigger}",
            duration_s=12.0,
            run_name=run_name,
            gate=gate,
            trigger=trigger,
            ni_rate_hz=2500.0,
            clock=synth.clock,
            host_events=[
                DigitalEvent(bit=0, start_s=t, duration_s=0.8) for t in [1.0, 2.3, 4.1, 5.5, 7.6]
            ],
        )
        with pytest.raises(RecordingIdentityMismatchError, match=expected_msg):
            recover_events(load_run(run_dir), wrong.run_dir)


# -------------------------------------------------------- 4: CLI + report


class TestVerifyRecordingCLI:
    def _fixture(self, tmp_path: Path):
        helper = TestEventRecovery()
        return helper._build_clean_pair(tmp_path, include_imec=True)

    def test_cli_without_limits_says_no_limits_set_and_never_prints_pass(self, tmp_path, capsys):
        run_dir, synth, _ = self._fixture(tmp_path)
        rc = cli_main(["verify-recording", str(run_dir), str(synth.run_dir)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "no limits set" in out.lower()
        assert "PASS" not in out

        report_json = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        report_md = (run_dir / "report.md").read_text(encoding="utf-8")
        assert report_json["verdict"] == "no limits set"
        assert report_json["limits"] is None
        assert "no limits set" in report_md.lower()
        assert "PASS" not in report_md
        assert report_json["latency_ms"]["worst_trial"] is not None

    def test_cli_with_limits_file_prints_pass(self, tmp_path, capsys):
        run_dir, synth, _ = self._fixture(tmp_path)
        limits_file = tmp_path / "limits.yaml"
        limits_file.write_text(
            yaml.safe_dump(
                {
                    "max_residual_rms_ms": 2.0,
                    "max_residual_max_ms": 5.0,
                    "max_drift_ppm": 500.0,
                    "max_latency_p95_ms": 2.0,
                    "max_latency_max_ms": 5.0,
                    "max_stream_residual_rms_ms": 2.0,
                    "max_stream_drift_ppm": 500.0,
                }
            ),
            encoding="utf-8",
        )
        rc = cli_main(
            ["verify-recording", str(run_dir), str(synth.run_dir), "--limits", str(limits_file)]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "PASS" in out
        report_json = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert report_json["verdict"] == "PASS"
        assert report_json["limit_violations"] == []

    def test_cli_with_tight_limit_fails_and_exits_nonzero(self, tmp_path, capsys):
        run_dir, synth, _ = self._fixture(tmp_path)
        rc = cli_main(
            [
                "verify-recording",
                str(run_dir),
                str(synth.run_dir),
                "--max-drift-ppm",
                "10.0",  # planted drift is 80 ppm
            ]
        )
        assert rc == 1
        out = capsys.readouterr().out
        assert "FAIL" in out
        report_json = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert report_json["verdict"] == "FAIL"
        assert any("drift" in v for v in report_json["limit_violations"])

    def test_load_limits_rejects_unknown_keys(self, tmp_path):
        bad = tmp_path / "bad_limits.yaml"
        bad.write_text("max_banana: 5\n", encoding="utf-8")
        with pytest.raises(DataError, match="unknown limit key"):
            load_limits(bad)

    def test_session_mode_fails_closed_when_requested_stream_metric_is_missing(
        self, tmp_path, capsys
    ):
        helper = TestEventRecovery()
        run_dir, synth, _ = helper._build_clean_pair(tmp_path, include_imec=False)
        rc = cli_main(
            [
                "verify-recording",
                str(run_dir),
                str(synth.run_dir),
                "--max-stream-drift-ppm",
                "500.0",
            ]
        )
        assert rc == 1
        out = capsys.readouterr().out
        assert "FAIL" in out
        assert "PASS" not in out
        report_json = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert report_json["verdict"] == "FAIL"
        assert any("no probe stream sync maps" in v for v in report_json["limit_violations"])

    def test_check_metrics_fails_closed_on_missing_or_nonfinite_values(self):
        limits = VerificationLimits(
            max_residual_rms_ms=1.0,
            max_drift_ppm=100.0,
            max_latency_p95_ms=2.0,
        )
        violations = limits.check_metrics(
            residual_rms_ms=float("nan"),
            drift_ppm=float("inf"),
            latency_p95_ms=None,
        )
        assert len(violations) == 3
        assert any("non-finite" in v and "residual rms" in v for v in violations)
        assert any("non-finite" in v and "drift" in v for v in violations)
        assert any("unavailable" in v and "latency p95" in v for v in violations)

    def test_report_marks_recording_identity_unverified_when_no_pointer_exists(self, tmp_path):
        helper = TestEventRecovery()
        run_dir, synth, _ = helper._build_clean_pair(tmp_path, include_imec=False)
        (run_dir / "recording_pointer.yaml").unlink()
        write_manifest(run_dir, run_dir / "manifest.yaml")
        from alhazen.analysis.verify_recording import verify_recording

        report = verify_recording(
            run_dir,
            synth.run_dir,
            limits=VerificationLimits(max_residual_rms_ms=2.0),
        )
        assert report.verdict == "PASS"
        assert report.identity_status == "unverified"
        assert report.to_dict()["recording_identity"] == "unverified"
        md = report.render_markdown()
        assert "unverified (no usable recording_pointer.yaml)" in md


# ---------------------------------------------------- 5: sync bench verifier


class TestSyncBenchVerifier:
    def _write_bench_fixture(
        self, tmp_path: Path, *, extra_unmapped_bit: bool = False, drop_last: bool = False
    ) -> tuple[Path, Path]:
        tmp_path.mkdir(parents=True, exist_ok=True)
        clock = ClockModel(host_to_ni_offset_s=0.5, host_to_ni_drift_ppm=40.0)
        expected_doc = SyncBenchExpected(
            created_utc="2026-12-14T22:00:00Z",
            pulse_ms=5.0,
            lines={"trial_start": 0, "stim_on": 1, "reward_ttl": 2, "unwired": None},
            events=[
                SyncBenchEvent(
                    i=0,
                    kind="level_on",
                    lines=["trial_start"],
                    t_rise_host_s=1.0,
                    t_fall_host_s=None,
                ),
                SyncBenchEvent(
                    i=1,
                    kind="pulse",
                    lines=["stim_on", "reward_ttl"],
                    t_rise_host_s=1.4,
                    t_fall_host_s=1.405,
                ),
                SyncBenchEvent(
                    i=2,
                    kind="level_off",
                    lines=["trial_start"],
                    t_rise_host_s=None,
                    t_fall_host_s=2.0,
                ),
                SyncBenchEvent(
                    i=3,
                    kind="pulse",
                    lines=["stim_on"],
                    t_rise_host_s=2.5,
                    t_fall_host_s=2.505,
                ),
                SyncBenchEvent(
                    i=4,
                    kind="pulse",
                    lines=["unwired"],
                    t_rise_host_s=2.8,
                    t_fall_host_s=2.805,
                ),
            ],
        )
        expected_path = tmp_path / "sync_bench_expected.json"
        expected_doc.write(expected_path)

        host_events = [
            DigitalEvent(bit=0, start_s=1.0, duration_s=1.0),
            DigitalEvent(bit=1, start_s=1.4, duration_s=0.005),
            DigitalEvent(bit=2, start_s=1.4, duration_s=0.005),
        ]
        if not drop_last:
            host_events.append(DigitalEvent(bit=1, start_s=2.5, duration_s=0.005))
        if extra_unmapped_bit:
            host_events.append(DigitalEvent(bit=7, start_s=1.8, duration_s=0.005))

        synth = write_synthetic_spikeglx_run(
            tmp_path / "bench_g0",
            duration_s=5.0,
            ni_rate_hz=2500.0,
            clock=clock,
            ni_sync_kind="digital",
            ni_sync_chan=15,
            host_events=host_events,
        )
        return expected_path, synth.run_dir

    def test_clean_sync_bench_verifies_and_respects_no_limits_rule(self, tmp_path, capsys):
        expected_path, sglx_dir = self._write_bench_fixture(tmp_path)
        report_no_limits = verify_sync_bench(expected_path, sglx_dir)
        assert report_no_limits.ok
        assert report_no_limits.display_verdict == "no limits set"
        assert "PASS" not in report_no_limits.render_markdown()
        assert report_no_limits.simultaneous_skew_samples_max == 0
        assert report_no_limits.pulse_width_ms is not None
        assert report_no_limits.pulse_width_ms["median_ms"] == pytest.approx(5.0, abs=0.5)
        assert report_no_limits.fit is not None

        limits = VerificationLimits(max_residual_rms_ms=2.0, max_drift_ppm=500.0)
        report_pass = verify_sync_bench(expected_path, sglx_dir, limits=limits)
        assert report_pass.verdict == "PASS"

        # CLI --bench mode writes report.json and report.md.
        out_dir = tmp_path / "bench_out"
        rc = cli_main(
            [
                "verify-recording",
                "--bench",
                str(expected_path),
                str(sglx_dir),
                "--max-residual-rms-ms",
                "2.0",
                "--out-dir",
                str(out_dir),
            ]
        )
        assert rc == 0
        assert (out_dir / "report.json").exists()
        assert (out_dir / "report.md").exists()
        assert "PASS" in capsys.readouterr().out

    def test_sync_bench_flags_unexpected_unmapped_bit_and_missing_event(self, tmp_path):
        expected_path, sglx_dir = self._write_bench_fixture(tmp_path, extra_unmapped_bit=True)
        report = verify_sync_bench(expected_path, sglx_dir)
        assert report.verdict == "FAIL"
        assert any(m.kind == "extra_edge" and m.bit == 7 for m in report.mismatches)

        exp2, sglx2 = self._write_bench_fixture(tmp_path / "sub", drop_last=True)
        report2 = verify_sync_bench(exp2, sglx2)
        assert report2.verdict == "FAIL"
        assert any(m.kind == "missing_edge" and m.event == "stim_on" for m in report2.mismatches)

    def test_sync_bench_rejects_wrong_schema(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"schema": "wrong/99"}), encoding="utf-8")
        with pytest.raises(DataError, match="alhazen.sync-bench/1"):
            read_sync_bench_expected(bad)

    def test_sync_bench_fails_closed_on_unsupported_latency_limit(self, tmp_path, capsys):
        expected_path, sglx_dir = self._write_bench_fixture(tmp_path)
        report = verify_sync_bench(
            expected_path,
            sglx_dir,
            limits=VerificationLimits(max_latency_max_ms=0.0001),
        )
        assert report.verdict == "FAIL"
        assert not report.ok
        assert any("not supported" in v for v in report.limit_violations)
        assert "PASS" not in report.render_markdown()

        rc = cli_main(
            [
                "verify-recording",
                "--bench",
                str(expected_path),
                str(sglx_dir),
                "--max-latency-max-ms",
                "0.0001",
                "--out-dir",
                str(tmp_path / "out_unsupported"),
            ]
        )
        assert rc == 1
        assert "PASS" not in capsys.readouterr().out

    def test_sync_bench_fails_closed_when_host_times_null_and_fit_limit_set(self, tmp_path, capsys):
        expected_path, sglx_dir = self._write_bench_fixture(tmp_path)
        doc = SyncBenchExpected.read(expected_path)
        null_doc = SyncBenchExpected(
            created_utc=doc.created_utc,
            pulse_ms=doc.pulse_ms,
            lines=doc.lines,
            events=[
                SyncBenchEvent(
                    i=ev.i,
                    kind=ev.kind,
                    lines=ev.lines,
                    t_rise_host_s=None,
                    t_fall_host_s=None,
                )
                for ev in doc.events
            ],
        )
        null_path = tmp_path / "sync_bench_null_times.json"
        null_doc.write(null_path)

        # Without limits: still NO_LIMITS ("no limits set"), never PASS.
        report_no_limits = verify_sync_bench(null_path, sglx_dir)
        assert report_no_limits.fit is None
        assert report_no_limits.verdict == "NO_LIMITS"
        assert "PASS" not in report_no_limits.render_markdown()

        # With a residual limit requested: fit is absent -> must FAIL closed.
        report_fail = verify_sync_bench(
            null_path,
            sglx_dir,
            limits=VerificationLimits(max_residual_max_ms=0.0001),
        )
        assert report_fail.fit is None
        assert report_fail.verdict == "FAIL"
        assert not report_fail.ok
        assert any("unavailable" in v for v in report_fail.limit_violations)
        assert "PASS" not in report_fail.render_markdown()

        rc = cli_main(
            [
                "verify-recording",
                "--bench",
                str(null_path),
                str(sglx_dir),
                "--max-residual-max-ms",
                "0.0001",
                "--out-dir",
                str(tmp_path / "out_null"),
            ]
        )
        assert rc == 1
        assert "PASS" not in capsys.readouterr().out


# -------------------------------- 6: require-mode recording verification checks


class _CommandServerStub:
    """Clean read-only SpikeGLX command-server stub that fails on any acquisition control."""

    def __init__(
        self,
        *,
        running: bool = True,
        saving: bool = True,
        name: str = "rig_run",
        gate: int = 0,
        trigger: int = 0,
        directory: str = "/sglx/data",
    ) -> None:
        self.running = running
        self.saving = saving
        self.name = name
        self.gate = gate
        self.trigger = trigger
        self.directory = directory
        self.dead = False
        self.closed = False
        self.calls: list[str] = []

    def _guard(self, op: str) -> None:
        self.calls.append(op)
        if self.dead:
            raise ConnectionError("command server lost")

    def is_running(self) -> bool:
        self._guard("is_running")
        return self.running

    def is_saving(self) -> bool:
        self._guard("is_saving")
        return self.saving

    def run_name(self) -> str:
        self._guard("run_name")
        return self.name

    def last_gt(self) -> tuple[int, int]:
        self._guard("last_gt")
        return (self.gate, self.trigger)

    def data_dir(self) -> str:
        self._guard("data_dir")
        return self.directory

    def close(self) -> None:
        self.calls.append("close")
        self.closed = True

    def __getattr__(self, item: str) -> Any:
        # Any start/stop/set_* acquisition control method must never be touched.
        raise AssertionError(f"forbidden command-server call: {item}")


class TestRequireModeRecordingChecks:
    def _info(self) -> SessionInfo:
        return SessionInfo(subject="s01", session=1, run=1, task_name="demo", seed=1)

    def test_wrong_run_name_refuses_session_start_in_require_mode(self, tmp_path):
        share = tmp_path / "share"
        share.mkdir()
        server = _CommandServerStub(name="yesterday_run")
        cfg = RecordingConfig(
            backend="spikeglx",
            data_dir=share,
            verify="require",
            expected_run="today_run",
            poll_s=60.0,
        )
        rec = SpikeGLXRecording(cfg, connect=lambda: server)
        with pytest.raises(SessionError, match="yesterday_run"):
            rec.annotate_session(self._info(), tmp_path)
        assert set(server.calls) <= {
            "is_running",
            "is_saving",
            "run_name",
            "last_gt",
            "data_dir",
            "close",
        }

    def test_gate_and_trigger_changes_mid_session(self, tmp_path):
        share = tmp_path / "share"
        share.mkdir()
        server = _CommandServerStub(name="today_run", gate=0, trigger=0)
        cfg = RecordingConfig(
            backend="spikeglx",
            data_dir=share,
            run_glob="*",
            verify="require",
            expected_run="today_run",
            poll_s=60.0,
        )
        rec = SpikeGLXRecording(cfg, connect=lambda: server)
        rec.annotate_session(self._info(), tmp_path)
        try:
            assert rec._monitor is not None
            # Trigger advances mid-session: still verified, but reported as a status change.
            server.trigger = 1
            st_trig = rec._monitor.poll_once()
            assert st_trig.verified is True
            assert st_trig.file_base == "today_run_g0_t1"
            changed = rec.status_change()
            assert changed is not None and changed.trigger == 1

            # Gate changes mid-session: NOT verified against session baseline.
            server.gate = 1
            st_gate = rec._monitor.poll_once()
            assert st_gate.verified is False
            assert st_gate.state == SAVING
            assert "today_run_g0" in (st_gate.reason or "")
            changed_gate = rec.status_change()
            assert changed_gate is not None and changed_gate.verified is False
        finally:
            rec.close()

    def test_server_lost_and_reconnect_restores_or_refuses_by_baseline(self, tmp_path):
        share = tmp_path / "share"
        share.mkdir()
        servers: list[_CommandServerStub] = []

        def connect() -> _CommandServerStub:
            srv = _CommandServerStub(name="today_run", gate=0, trigger=0)
            servers.append(srv)
            return srv

        cfg = RecordingConfig(
            backend="spikeglx",
            data_dir=share,
            verify="require",
            expected_run="today_run",
            poll_s=60.0,
        )
        rec = SpikeGLXRecording(cfg, connect=connect)
        baseline = rec.verify_now()
        assert baseline.verified

        monitor = RecordingMonitor(
            connect, poll_s=60.0, expected_run="today_run", baseline=baseline, share=share
        )
        assert monitor.poll_once().verified
        active = servers[-1]

        # Server drops: status becomes UNAVAILABLE and dead connection is closed.
        active.dead = True
        lost = monitor.poll_once()
        assert lost.state == UNAVAILABLE and not lost.verified
        assert active.closed

        # Next poll opens a fresh connection and recovers verified=True.
        recovered = monitor.poll_once()
        assert recovered.verified
        assert len(servers) >= 3

        # If server drops and reconnects onto a different gate, baseline rejects it.
        servers[-1].dead = True
        assert monitor.poll_once().state == UNAVAILABLE
        monitor._connect = lambda: _CommandServerStub(name="today_run", gate=2, trigger=0)
        wrong_gate = monitor.poll_once()
        assert not wrong_gate.verified
        assert "today_run_g0" in (wrong_gate.reason or "")

    def test_file_growth_stall_is_detected_without_starting_or_stopping_acquisition(self, tmp_path):
        share = tmp_path / "share"
        run_folder = share / "today_run_g0"
        run_folder.mkdir(parents=True)
        bin_file = run_folder / "today_run_g0_t0.nidq.bin"
        bin_file.write_bytes(b"\x01\x02\x03\x04")

        server = _CommandServerStub(name="today_run", gate=0, trigger=0)
        cfg = RecordingConfig(
            backend="spikeglx",
            data_dir=share,
            verify="require",
            expected_run="today_run",
            poll_s=60.0,
        )
        rec = SpikeGLXRecording(cfg, connect=lambda: server)
        baseline = rec.verify_now()
        assert baseline.verified

        monitor = RecordingMonitor(
            lambda: server, poll_s=60.0, expected_run="today_run", baseline=baseline, share=share
        )
        # First poll establishes file continuity.
        st1 = monitor.poll_once()
        assert st1.verified and st1.files is not None

        # Append bytes -> growing=True.
        with bin_file.open("ab") as fh:
            fh.write(b"\x05\x06\x07\x08")
        st2 = monitor.poll_once()
        assert st2.files is not None and st2.files["growing"] is True

        # No new bytes -> file growth stall detected (growing=False).
        st3 = monitor.poll_once()
        assert st3.files is not None
        assert st3.files["growing"] is False
        assert st3.files["grown"] == []
        assert st3.files["compared"] == 1

        # Confirm only read-only status queries were ever issued (never start/stop).
        assert set(server.calls) <= {
            "is_running",
            "is_saving",
            "run_name",
            "last_gt",
            "data_dir",
            "close",
        }
