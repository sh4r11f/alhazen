# SpikeGLX Recording Verification & Offline Event Recovery

After a session recorded alongside SpikeGLX, alhazen can verify that every
mapped task event appears at the right sample in the right recording, map NI
samples to imec AP samples using observed sync-wave edges rather than nominal
sample-rate ratios, and report timing quality against explicit acceptance
limits.

## Offline Verification (`alhazen verify-recording`)

Run verification on a completed alhazen session directory and its SpikeGLX run
directory:

```bash
alhazen verify-recording <run_dir> <spikeglx_run_dir> --limits limits.yaml
```

This writes `report.json` and `report.md` into `<run_dir>` (or `--out-dir`).

### What It Checks

1. **Recording identity**: When `<run_dir>/recording_pointer.yaml` carries a
   verified SpikeGLX `run_name`, `gate`, and `trigger` (or `run_glob`), the NI
   binary's filename identity must match. Any mismatch fails immediately with
   `RecordingIdentityMismatchError`. NI and probe files in `<spikeglx_run_dir>`
   must also belong to the same run, gate, and trigger.
2. **Digital-word edge decoding**: `alhazen.analysis.io.spikeglx.scan_digital_word`
   scans all 16 bits of the NI digital word in chunks (never loading the full
   binary into memory), dropping pulses narrower than `--min-width` samples
   (default `2`) as chatter while preserving levels still high at file end.
3. **Exact event recovery**: Every mapped event in the session's `*_events.csv`
   (pulses, levels with inline `t_rise_host_s`/`t_fall_host_s`, or separate
   `level_on`/`level_off` rows) is matched one-to-one against the observed NI
   edges on its recorded bit. Missing required edges, extra edges on a mapped
   bit, ambiguous matches, and order mismatches are explicit errors (`FAIL`),
   never silent warnings.
4. **NI-to-imec mapping without nominal rate ratios**: When probe AP streams
   are present, `alhazen.analysis.streams.align_streams` pairs the observed
   1 Hz sync square-wave edges between NI and each probe and maps NI event
   samples to imec AP samples via `StreamMap.reference_samples_to_stream_samples`.
5. **Timing quality**: Reports host-to-NI residual RMS/max (ms), drift (ppm),
   and host-to-recording latency distribution (median, 95th percentile, max,
   and worst trial).

### Explicit Acceptance Limits

Acceptance limits must be supplied explicitly via `--limits FILE` (YAML or
JSON) or CLI flags (`--max-residual-rms-ms`, `--max-residual-max-ms`,
`--max-drift-ppm`, `--max-latency-p95-ms`, `--max-latency-max-ms`,
`--max-stream-residual-rms-ms`, `--max-stream-residual-max-ms`,
`--max-stream-drift-ppm`).

When no limits are given, the report records **`no limits set`** and never
prints `PASS`.

Example `limits.yaml`:

```yaml
max_residual_rms_ms: 1.0
max_residual_max_ms: 2.5
max_drift_ppm: 500.0
max_latency_p95_ms: 1.5
max_latency_max_ms: 3.0
max_stream_residual_rms_ms: 0.5
max_stream_drift_ppm: 500.0
```

## Sync Bench Verification (`--bench`)

To verify a bench test recording against `sync_bench_expected.json`
(`alhazen.sync-bench/1`):

```bash
alhazen verify-recording --bench sync_bench_expected.json <spikeglx_run_dir> --limits limits.yaml
```

The verifier confirms that:

- every expected `pulse`, `level_on`, and `level_off` event appears once on
  exactly its mapped NI bit(s),
- simultaneous multi-line events align within the simultaneous-skew tolerance,
- no unexpected edges appear on mapped bits or on unmapped bits (excluding the
  NI digital sync-wave bit declared in the `.meta`), and
- observed pulse widths and host-to-NI clock fit statistics are reported.

## Live Recording Status Checks (`recording.verify: require`)

When `devices.recording.verify` is set to `require`:

- Before trial 1, alhazen queries the SpikeGLX command server (`isRunning`,
  `isSaving`, `getRunName`, `getLastGT`, `getDataDir`) and refuses to start if
  the recorder is not saving the expected run.
- During the session, `RecordingMonitor` polls on a background thread, flags
  mid-session gate or run-name changes against the session baseline, drops and
  reopens lost command-server connections, and tracks in-place file growth (or
  stalls) on the mounted share.
- alhazen **never** starts or stops SpikeGLX acquisition.

## Hardware Rig Test Checklist

All automated tests run on synthetic SpikeGLX files and mocked command servers.
Before relying on this workflow on a physical rig, confirm:

1. **NI digital-word wiring**: Run a sync bench test on the rig and confirm
   `alhazen verify-recording --bench` finds every pulse/level on the exact
   expected NI bit with zero unexpected bits and pulse widths within expected
   hardware jitter.
2. **Real clock drift**: Record a multi-minute run with both NI and imec AP
   streams enabled, verify `alhazen verify-recording` recovers every task event
   and maps NI samples to imec samples with sub-millisecond sync residuals.
3. **Live command-server checks**: With `recording.verify: require`, verify
   that starting without saving or under a mismatched run name refuses start,
   and that stopping saving or changing gate mid-session is surfaced in the
   session summary without ever starting or stopping SpikeGLX.
