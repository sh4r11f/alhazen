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

## Which item: recovery by order

An event line carries an event's name, so every `STIM_ON` is the same pulse
in the recording. For a task that shows several items per trial,
`--presentations` assigns each recorded onset and offset edge to a row of the
session's presentation table and writes the recording samples of every
presentation:

```bash
alhazen verify-recording <run_dir> <spikeglx_run_dir> --presentations \
    [--photodiode-channel 0] [--onset-event STIM_ON] [--offset-event STIM_OFF] \
    [--presentation-tolerance-ms 4] [--anchor-tolerance-ms 20] \
    [--presentations-table FILE]
```

```python
from alhazen.analysis.verify_recording import recover_presentations

recovery = recover_presentations(run_dir, spikeglx_run_dir)
table = recovery.frame()            # one row per presentation of a reconciled trial
for trial in recovery.failed:       # and why each other trial was withheld
    print(trial.trial_index, [fault.rule for fault in trial.faults])
```

**Input.** `<base>_presentations.csv` in the run folder (or
`--presentations-table`): one row per presentation that reached the screen,
with at least `trial_index`, `attempt`, `presentation`, `item`, `code`,
`onset_s` and `offset_s` (session clock at the flips; an empty `offset_s`
for an item still up when the trial ended).

**Which edges.** The onset is the rise of the onset event's recorded line.
The offset is the rise of the offset event's line, or, when the onset event
is a level that the offset event clears (`sync.event_levels`), the fall of
that level. If the offset is not recorded, offsets are not checked and the
offset columns are empty; the report says so.

**Trials are anchored.** Each trial is the stretch of recording from its
trial marker to the next: the recorded `TRIAL_START` edge nearest to where
the host-to-NI fit puts the session's `TRIAL_START`, or that predicted time
itself when the marker's line is not recorded. Edges are counted and
assigned inside their own trial only, so a fault in one trial cannot shift
the rows of another.

**It fails closed, per trial.** No row is written for a trial with any of
these, and each is listed in the report with its trial and attempt:

| rule | the trial is withheld when |
|---|---|
| `onset_count` | the number of onset edges in the trial differs from its rows: a missing, an extra, or two merged pulses |
| `offset_count` | the number of offset edges differs from its rows that have an offset |
| `anchor_interval` | the first onset is not where the session clock puts it after the trial's anchor, within `--anchor-tolerance-ms` (default 20 ms) |
| `inter_onset_interval` | an onset-to-onset interval differs from the session clock's by more than `--presentation-tolerance-ms` (default 4 ms) |
| `duration` | an onset-to-offset time differs from the session clock's by more than the same tolerance |
| `code_word` | the strobed word decodes to another code than the table's, or its strobe is missing |
| `no_trial_marker` | the marker's line is recorded and the trial's marker edge is not there |
| `unlisted_edges` | onset or offset edges lie in a trial for which the table has no row |
| `no_trial_window`, `table` | the table's rows cannot be placed in one trial of the events table |

**Every recorded edge is accounted for, over the whole recording.** The
trials' windows run from the first trial marker to the session's last event
(plus the alignment tolerance). An onset edge, or a pulse of the offset
event's line, recorded before the first window or after the last is counted
(`stray_onset_samples`, `stray_offset_samples`) and assigned to nothing. No
trial is to blame for it, so the trials that reconciled keep their rows, and
the verdict is `FAIL`. An offset pulse in a trial with no row in the table is
`unlisted_edges` for that trial alone.

**Falls of a level.** When the offset is the fall of the onset event's
level, a fall has a rise, so it is judged with its presentation:

- a row *with* an `offset_s` needs its fall inside its own trial's window.
  A level that never falls, or falls only after the window ends, is
  `offset_count`;
- a row with an *empty* `offset_s` (the item was left up) must not fall
  inside its trial's window when the offset event is the only one that
  clears the level: that fall is an extra offset edge, `offset_count`. When
  `clear_on` names another event too (`TRIAL_END`, say), the fall is taken
  for that event's, the row is kept with empty offset columns, and the
  report notes it;
- a fall recorded after the trial's window (the level lowered during the
  next trial, or when the session closes) is never an offset: the row keeps
  empty offset columns. If the level is still up at the next trial's first
  onset there is no rise to record, and that trial fails `onset_count`.

Any of these makes the verdict `FAIL`. Session-clock intervals are converted with
the fitted clock scale before they are compared, so drift between host and
recorder is not counted as disagreement.

The interval tolerance is about the output path's jitter (both edges of an
interval go through the same path), and should stay well under one frame:
an edge assigned to the wrong flip is off by at least a frame. The anchor
tolerance is looser because a trial marker is not written on a flip.

**Output.** `<base>_presentation_samples.csv` beside the report, one row
per presentation of a reconciled trial:

| columns | meaning |
|---|---|
| `trial_index`, `attempt`, `presentation`, `item`, `code`, `role`, `onset_s`, `offset_s` | from the presentation table |
| `nidq_onset_sample`, `nidq_onset_s`, `nidq_offset_sample`, `nidq_offset_s` | the edges in the NI stream: sample index from the file's start, and seconds |
| `imecN_onset_sample`, `imecN_onset_s`, `imecN_offset_sample`, `imecN_offset_s` | the same instants in each probe's AP stream, through the observed sync-wave edges |
| `photodiode_onset_sample`, `photodiode_onset_s`, `photodiode_minus_onset_ms` | with `--photodiode-channel` |
| `word` | the decoded code word, on a rig that writes one |

`report.json` gains a `presentations` key (options, per-trial account,
counts, photodiode and code-word summaries) and `report.md` a section. Without
`--presentations` neither is written and the report is as before.

**Photodiode.** `--photodiode-channel N` names the NI analog channel the
photodiode is recorded on. Its rising edges are found at half the trace's
range. Each presentation gets the photodiode edge nearest to its onset edge
within `--photodiode-max-abs-ms` (default 50 ms), and the difference,
photodiode minus onset edge. The report gives the median, MAD and range,
and how many onsets had no photodiode edge. An onset with none keeps its
row with those three columns empty. The photodiode is the measure of visual
onset; the event edge says which presentation it was.

**Code word.** On a rig with [`sync.code_word`](nidaq-event-lines.md#which-item-a-strobed-code-word-opt-in),
the word is read at each onset edge: a code line counts as set when it rises
within 2 NI samples of the onset edge, and the strobe, when there is one,
must rise there too. The report counts agreements and disagreements with the
table's `code`; a disagreement withholds the trial. If a code line or the
strobe has no recorded bit in `sync.lines`, the word is not decoded and the
report says why.

**What recovery by order cannot see.** It checks counts and intervals. Two
presentations of the same duration swapped within a trial, with every pulse
present, leave the same edges; only a code word tells them apart. A table
that is itself wrong is not detected either.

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
4. **Recovery by order on a real session**: Nothing in
   [recovery by order](#which-item-recovery-by-order) has run on a rig; it is
   tested on synthetic recordings with scripted faults. Record a short
   session of a task with several items per trial and run
   `alhazen verify-recording --presentations`. Pass: every trial reconciles
   and the item sequence of the sample table equals the presentation table's.
5. **Tolerances**: From that session, note the largest disagreement of an
   inter-onset interval and of a first onset from its trial marker with the
   session clock. Pass: both are well inside the tolerances (4 ms and 20 ms
   by default) and the interval disagreement is well under one frame. Set
   the tolerances for the rig from what was measured.
6. **A real fault is caught**: Unplug the onset line for one trial (or
   record with it disconnected). Pass: that trial is reported and withheld,
   and the trials before and after it keep their rows.
7. **Level offsets**: On a rig that holds `STIM_ON` as a level cleared by
   `STIM_OFF`, confirm the fall is the offset: recorded level widths equal
   the table's durations within tolerance.
8. **Photodiode**: With the photodiode recorded, run with
   `--photodiode-channel`. Pass: every onset has a photodiode edge, and the
   difference is a stable offset (note its median and spread). Check that
   half the trace's range is a usable threshold for the rig's diode and
   patch, and that the patch changes on the same flips as the onset event.
9. **Code word against the table**: On a rig with `sync.code_word`, pass:
   every word agrees. Note the skew between code lines and the onset edge;
   the decoder allows 2 NI samples.
10. **Trial marker not recorded**: On a rig whose `TRIAL_START` has no
    line, confirm trials are still placed correctly by the clock fit, and
    that the inter-trial gap is longer than the fit's residual.
