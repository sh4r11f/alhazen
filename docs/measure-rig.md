# Measure rig: what each measurement can claim

`--mode measure` checks what a rig claims about itself. Choose the
measurements (`--measure KEY`, repeatable, or the checkboxes the experiment
workspace shows for Measure rig); they run one after another in a fixed order
and write **one** report under the rig's data root:
`<data_root>/measurements/rig-<name>_<YYYYmmddTHHMMSS>.json`, never over an
earlier one. A measurement is data — a reading of the machine as it was that
day — so it is kept with the data, beside the calibration ledger, and out of
the repository with it (until 2.17 it went beside the rig file, in
`configs/measurements/`).

```text
python run.py --task <any task> --mode measure --rig lab \
    --measure monitor.refresh --measure monitor.geometry \
    --measure-input monitor.geometry.distance_cm=57.2
alhazen run --mode measure --list-measurements        # the catalog, as JSON
```

Without `--measure`, measure mode runs its original fixed list (display,
geometry, keys, tracker, ruler) exactly as before, with `--skip` and `--presses`.
`--measure-out DIR` writes the report into `DIR` instead of
`<data_root>/measurements/` (the dashboard's Rigs page uses it; below).

## Where the measurements are kept

A measurement describes the machine, so the experiment workspace keeps every
one with the rig config it measured: each of the machine's rig configs
([rigs.md §10](rigs.md#10-in-the-dashboard-this-machines-rig-configs)) has
its own store,

```text
<config folder>/measurements/index.json     one entry per run
<config folder>/measurements/<id>.json      the report, byte for byte
<config folder>/measurements/<id>/          what the run wrote beside it (the luminance CSV)
<config folder>/measurements/replaced/      a gamma file an Apply replaced, to roll back
```

where `<config folder>` is `machine-rig/configs/<name>/` in the dashboard's
state folder (`machine-rig/` itself for the first config), so a config's
measurements move with it when it is renamed and go to the trash with it.
Each entry records where it was measured (the Rigs page, or an experiment's
Run page and run), the config's revision and file hash at the time, every
measurement's state and summary, what it bears on, and what was applied to
the config.

To measure a config in the dashboard, open **Settings → Rigs**:

- **On the Rigs page**, a config's **Measure** opens its measurements: the
  latest result per measurement (and a later attempt that gave none, such as
  an unavailable one), when it was taken, what it bears on, and a note when
  the config has changed since; the checklist and **Start**; and the history.
  This measures the config with **no experiment**: the dashboard's own
  alhazen runs `alhazen run --mode measure --rig <the config's file>
  --measure ... --measure-out <run folder> --measure-status ...` from the
  config's folder. Measure mode has always run without a task (it loads no
  experiment code); this is that harness, on the config's display and devices
  as a session would open them. The page offers alhazen's own measurements
  only; an experiment package's (`alhazen.measurements` entry points, such as
  `kde.bead`) are available through that experiment's `run.py --mode measure`
  in its own environment, not in the experiment's Run menu. One run at a time,
  never while a session runs, and a session cannot start while a config is
  being measured. Prompts and arming happen where the page's **Answer
  prompts** says ([below](#answering-on-the-dashboard)): at the rig's screen,
  as always, or on the page; the parameters filled in under **Parameters**
  are sent as `--measure-input`. A tracker measurement's live monitor is linked from the
  page (`--no-live-monitor-browser`). The run's own folder is
  `<state>/rig-measurements/<id>/` (record, console, status file, the report
  as written); its report is copied into the config's store when it ends, and
  a run the dashboard lost (it was closed during the run) is kept the next
  time it starts.

Reports previously collected from an experiment's Run page remain in the
config's measurement history with their experiment and run of origin.

What is applied to the config:

| | How | Recorded |
|---|---|---|
| Juice per pulse | `reward.volume` stores the calibration beside the config's file, as before | on the entry, with the config revision, when the run changed the file |
| Gamma | `monitor.luminance` fits but never applies; **Apply gamma** on a luminance entry fits the readings and writes `rig-<name>_gamma.yaml` beside the config's file, as `alhazen calibrate gamma --rig <file> --measurements <csv>` does; the gamma it replaces is kept in `replaced/` | on the entry, with the gamma and the config revision |
| Viewing distance, refresh rate | never written: the rig file is the person's to edit | — |

The platform shows the latest verdict per measurement with each config,
read only (the sync sends it with the config's calibration).

## Answering on the dashboard

A measurement that needs a person asks for it: the trains to deliver, a
reading off a beaker or a tape measure, a yes to arm the reward. By default
the question is drawn on the rig's screen and typed on its keyboard. That
suits a person sitting at the rig, and not a presentation monitor that faces
a chair, sits in a booth, or is not where the experimenter is. The Rigs
page offers two controls under the measurement checklist:

- **Answer prompts: At the rig / On this page.** On this page, the run's
  questions appear in its queue as **Answer needed**, with the number's unit
  and range or **Yes** / **No**; **Send** answers, **Stop this measurement**
  cancels it as ESC does at the rig. The rig's screen, when it is already
  open, says that the answer is awaited on the dashboard. Keys a measurement
  itself listens to stay at the rig: the calibration targets, the response
  keys, the SPACE that holds a luminance patch until it has been read.
- **Parameters.** The inputs the ticked measurements take before they act
  (Juice per pulse: trains, pulses per train, pulse width, gap) can be filled
  in before **Start**; each one filled is sent as `--measure-input` and not
  asked, each one left empty is asked during the run. A reading taken during
  the run (the beaker's volume) is never offered here: a measurement lists it
  as one of its `results`.

Arming the reward is still a person's explicit yes, given on the page instead
of with Y; a value given with `--measure-input` is still never taken as one.

On the command line this is `--measure-answers PATH` beside
`--measure-status`: each prompt is written into the status file
(`"answers": "dashboard"`, `"prompt": {id, key, kind, text, unit, low, high,
problem}`) and the run waits for `PATH` to hold
`{"id": <that id>, "value": ...}`, `{"id": ..., "answer": true|false}` or
`{"id": ..., "cancel": true}`. An answer naming another prompt is never
taken; a number that is not finite or is out of range is asked again with
the reason, under a new id (`alhazen.modes.measure_answers`).

## States

| State | Meaning |
|---|---|
| passed / failed | a measurement with a right answer, and whether the rig gave it |
| measured | a fact about the rig with no right answer (a latency distribution, a gamma fit) |
| unavailable | could not be measured on this rig, with the reason (no device, a stand-in, no driver, acquisition not running, recording unreadable) |
| cancelled | the operator stopped it at a prompt, declined to arm, or the run was stopped |
| blocked | its prerequisite in the same run produced no result |
| error | it raised; the message is the result |

Only passed and measured are results. The command exits 0 only when every
selected measurement produced one and none failed.

If opening or configuring a device fails, its registered cleanup runs
immediately, before a later job can retry that device. Devices successfully
opened for the run stay available to later jobs and are released at the end.

Saved gamma and reward calibrations are written to a temporary file and
atomically replace the old calibration only after a successful write, so
an interrupted save does not destroy the previous measurement.

## The measurements

| Key | What is measured | Units | What it cannot claim |
|---|---|---|---|
| `monitor.refresh` | flip-to-flip intervals on the real window: rate against the rig file, late frames (FrameMonitor's rule) | Hz, s | photon timing: that is `monitor.photon` |
| `monitor.photon` | flashes the photodiode patch (`flashes=`, default 60) with the rig's trigger: the latched word of `sync.visual_trigger`, else one software pulse after the flip. Run again with `recording=<SpikeGLX run folder> diode_channel=<NI analog channel> ttl_bit=<NI digital bit>` (`max_abs_ms=`, default 50) to get diode minus TTL: median, MAD, range, signed, edges paired one to one | ms | without a recording nothing is measured and it says so; the channel and bit are never guessed; nothing about the tracker's message or the session clock. Not yet run on a rig |
| `monitor.geometry` | eye-to-screen distance by tape; a 10° ruler bar's length by tape; px/deg declared vs measured | cm, px/deg | — the rig file is never changed; edit it if they disagree |
| `monitor.luminance` | photometer readings of grey levels (typed at the rig, or `readings=<csv>` level,luminance). At the rig each level fills the screen with nothing written on it and stays until SPACE; the reading is typed after. Gamma fit (`config.gamma.fit_gamma`) | cd/m² as entered | digital values are not luminance: without readings nothing is measured. **Never applied**: run `alhazen calibrate gamma --rig ... --measurements <the CSV it wrote>` to apply, keeping the old `_gamma.yaml` to roll back. The window is on the identity ramp for these readings, whatever gamma is stored. `through=correction` reads the same ramp through the stored gamma instead: a verification (exponent within 0.05 of 1 passes), which Apply gamma refuses. `guns=rgb` reads red, green and blue separately and fits one exponent per gun |
| `monitor.colour` | — | — | always unavailable: no colorimeter integration and no xyY model |
| `input.keys` | poll lag (software only) and flip-to-key time (panel + person + input path), kept apart | s | a single "key latency": end-to-end device latency needs loopback hardware |
| `input.mouse` | pointer travel per cm the mouse moves on the desk, slow and fast passes over a known distance. The distance is measured with a real ruler laid beside the mouse; nothing is drawn on the screen for it | px/cm | sensor DPI (needs raw counts); a fast/slow ratio ≠ 1 shows OS acceleration |
| `reward.connection` | read only: NI-DAQmx driver version, device present, its analog-output channel present | — | whether the valve opens or how much flows |
| `reward.volume` | the trains the operator chose (count, pulses per train, width, gap; the rig's line and voltage) after explicit arming (Y at the rig, or Yes on the dashboard with [Answer prompts](#answering-on-the-dashboard) on this page; never from `--measure-input`), then the volume read off the beaker; stored as the rig's reward calibration for that width (`rig-<name>.reward.yaml` beside the rig file, earlier measurements kept) | µL/pulse, µL/ms | volume from command duration, or for any width, line or voltage it was not measured at; a failed train stops the run, is reported failed, records nothing and is **never retried** |
| `neural.stream` | read only, bounded (default 2 s): SpikeGLX version, acquisition running, stream rate (reported vs observed), AP/LF/SY channel counts, RMS of up to 16 AP channels; or a sorted stream's announcements (check-rig's listen) | Hz, int16 ADC counts | µV (needs the probe gain), raw samples from a sorted stream; never starts/stops/reconfigures acquisition. Open Ephys is not supported: unavailable until `devices.spikes` names SpikeGLX |
| `tracker.calibration` | the tracker's own calibration procedure and verdict | — | anything for a stand-in (unavailable) |
| `tracker.accuracy` | fresh fixations on 5 targets after the calibration: bias, accuracy, precision (RMS sample-to-sample, as polled), dispersion (SD), gain (slope of gaze vs target) | degrees | device-rate precision (needs the native recording); runs only after `tracker.calibration` in the same run |

Experiment packages add measurements through the `alhazen.measurements`
entry-point group (kde-vergence adds `kde.bead`).

Measurements of the person or animal in the chair (`tracker.calibration`,
`tracker.accuracy`, `kde.bead`) need `--sub`; the subject is recorded only in
the measurement report. `input.keys` takes one if given. No participant record
is written.

## The live monitor during tracker measurements

A run that includes a measurement of the eye tracker opens the
[live monitor](live_monitor.md), as a session does, and shows the tracker on
it while it is measured:

| Panel | What it shows | When |
|---|---|---|
| Camera | the tracker's eye image with the eyes it found marked, the eye line, and the iris size control | live through the calibration, while each accuracy target waits for its key, and while any prompt is up. A tracker with no camera the session can read (the EyeLink) has no such panel |
| Calibration | each target and where the fitted model puts each eye on it, with the verdict | from the end of `tracker.calibration` |
| Validation | each target of `tracker.accuracy` and the mean gaze measured on it, with mean and worst error, precision and the verdict against the 1° limit | from the end of `tracker.accuracy` |

The message under the header names the measurement that is running, in the
console's words (`[1/2] Calibration`), followed by the tracker's own progress
(`calibrating: target 3 of 9`).

```mermaid
flowchart LR
    R["run_jobs<br/>(the queue)"] -- "which job is running" --> V
    C["tracker.calibration"] -- "calibrate()" --> V
    A["tracker.accuracy"] -- "idle() while a target waits<br/>the accuracy numbers" --> V
    O["a prompt's wait<br/>(WindowOperator)"] -- "idle()" --> V
    V["MeasureLiveView<br/>modes/measure_live.py"] --> M["EyeTrackerMonitor<br/>camera frames, iris size,<br/>Camera and Calibration panels"]
    V --> S["live monitor server<br/>its own process"]
    M --> T["the tracker"]
    S --> B["the page<br/>(a browser tab, or the workspace's Live monitor tab)"]
```

- **When it opens.** Only when a selected measurement uses the tracker and can
  run on this rig, and the rig has `live_monitor.enabled: true` (or the command
  says `--live-monitor`). `--no-live-monitor` measures without it, and
  `--no-live-monitor-browser` serves it without opening a browser tab. The
  command prints its address (`live monitor: http://127.0.0.1:...`); the
  experiment workspace reads that line and shows the page in its Live monitor
  tab.
- **Nothing measured changes.** The calibration is the tracker's own, called
  once; the numbers on the Validation panel are the report's. A session
  validates after a calibration when the rig says so; a measurement run does
  not, because `tracker.accuracy` is that measurement.
- **The run waits at the end.** The page is served by the run and closes with
  it, so once every measurement is done the rig's window asks whether to end
  the run. Press **Y** when the results have been read. Nothing of the page is
  saved: the numbers are in the report, and the image is a picture of the
  subject.
- **If the page cannot be served**, the run stops before any device opens and
  says so.
