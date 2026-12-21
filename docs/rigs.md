# Rigs

*What a rig file is, the rigs alhazen ships for every experiment to share,
how `--rig` finds one by name, and how an experiment builds its own rig on a
shared one.*

## 1. What a rig is

A **rig** is one YAML file describing one machine: its monitor (size, distance,
refresh rate), its display backend, its devices (eye tracker, reward line,
sync lines), whether the live monitor opens, and where its data goes. It says
nothing about what you are about to do on the machine — that is the
[mode](modes.md)'s business — so every mode takes every rig as it stands. The
one thing a rig does say is whether real data may be collected on it at all:
run mode refuses a development rig (§5).

A rig file is named `rig-<name>.yaml` (or `.yml`), and **the rig is called
`<name>`**: `rig-lab.yaml` is the rig `lab`.

Several experiments run on the same few machines. Each used to keep its own
copy of every one of them, and the copies drifted apart. So alhazen ships the
machines they share, and an experiment keeps only what is its own:

```mermaid
flowchart LR
    subgraph alhazen["alhazen (installed)"]
        SL["rig-lab.yaml"]
        SV["rig-vpixx.yaml"]
        SM["rig-mac.yaml · rig-laptop.yaml · rig-lab-rehearsal.yaml"]
    end
    subgraph exp["an experiment's configs/"]
        EL["rig-lab.yaml<br/>extends: lab<br/>+ its own event lines"]
        EO["rig-booth.yaml<br/>a machine only it uses"]
    end
    SL -. "extended by" .-> EL
```

## 2. The shared rigs

They live in alhazen's installation (`alhazen/rigs/`), were taken from the
reference experiment's (amodal-averaging's) own files, and keep those files'
comments on why each setting is what it is.

| Name | Machine | For | Real data |
|---|---|---|---|
| `lab` | EyeLink 1000 on its own Host PC, a solenoid and four TTL lines on an NI DAQ, a photodiode corner | real sessions whose events a neural recording is aligned to; a monkey can be run here | collected |
| `lab-rehearsal` | none: `lab` with every device stood down to a simulated one | rehearsing the lab's checkout (`alhazen check-rig --rig lab-rehearsal --pulse`) and whole sessions away from the rig | refused |
| `vpixx` | the VPixx booth: VIEWPixx panel, TRACKPixx3 in the chassis, a syringe pump gated from the DATAPixx3 ([DATAPixx3 reward](datapixx-reward.md)), no sync | real sessions with human volunteers, who never open the reward line; a monkey can be run here | collected |
| `laptop` | the development laptop (Windows 11, its own 2560×1440 panel at 165 Hz, never the ultrawide beside it), no devices | writing and trying an experiment | refused |
| `mac` | a MacBook Pro 14", no devices | the same, on a Mac; replace its monitor numbers with yours (§4) | refused |

The last column is each file's `real_data:` line: run mode, the one mode that
records real data, refuses the three development rigs before anything is
written, and an experiment can still collect on one of those machines on
purpose (§5).

A shared rig names **no events**. The sync lines and the photodiode mark
events that a *task* declares, and a session refuses a rig naming an event its
task never declares (a pulse for an event that never fires is a TTL silently
missing from the recording). So as shipped, `lab`'s four sync lines pulse
nothing and its photodiode patch never flashes; an experiment adds its own
event names by extending it (§4). The EDF file name and a calibration limit
tighter than alhazen's 1.0° default are left to each experiment for the same
reason.

## 3. Naming a rig

Everything that takes `--rig` — `alhazen run`, an experiment's `run.py`,
`validate`, `check-rig`, `calibrate`, `monitor` — takes a **name** or a
**path**:

```bash
python run.py --task my-task --mode test --rig lab --sub dev --ses 1   # a name
alhazen check-rig --rig configs/rig-lab.yaml --pulse                  # a path still works
```

`lab`, `rig-lab` and `rig-lab.yaml` all mean the rig named `lab`. A path to a
file that exists always means exactly that file, as it did before names.
Otherwise the name is looked up in this order:

```mermaid
flowchart TD
    S["--rig SPEC"] --> F{"an existing file?"}
    F -->|yes| FILE["that file"]
    F -->|no| P{"alhazen/NAME ?"}
    P -->|yes| SH1["alhazen's shared rig-NAME.yaml"]
    P -->|no| Q{"EXPERIMENT/NAME ?"}
    Q -->|"yes, this experiment's name"| QE["the experiment's own rig-NAME.yaml<br/>(never a shared one)"]
    Q -->|"yes, another name"| ERR4["error naming this experiment's name"]
    Q -->|no| N{"a name?<br/>lab · rig-lab · rig-lab.yaml"}
    N -->|"no (a path)"| ERR1["error: config file not found"]
    N -->|yes| E{"the experiment's<br/>configs/**/rig-NAME.yaml"}
    E -->|one| EXP["the experiment's rig"]
    E -->|two or more| ERR2["error naming both files"]
    E -->|none| SH{"alhazen's shared<br/>rig-NAME.yaml?"}
    SH -->|yes| SH2["the shared rig"]
    SH -->|no| ERR3["error listing every rig, and whose each is"]
```

- **The experiment's own rig comes first.** An experiment rig *shadows*
  (hides) a shared rig of the same name: `--rig lab` is the experiment's lab.
  `--rig alhazen/lab` always means the shared one.
- **A name can say whose rig it is.** `alhazen/<name>` is a shared rig, and
  `<experiment>/<name>` is one of the experiment's own — `<experiment>` being
  its short name, the `[project] name` in its `pyproject.toml` (the folder's
  name when it has none): `--rig amodal-averaging/lab`. That spelling is the
  experiment's own rig and never falls back to a shared one. An experiment
  name that is not the one searched is refused, naming the right one; so is
  the spelling when no experiment folder is found to check it against. The
  experiment workspace and `alhazen rigs` show every rig this way; a bare
  name keeps working exactly as before.
- **Subfolders count.** `configs/rooms/rig-booth.yaml` is `booth`, as the
  workspace has always found rigs.
- **Two of the experiment's files with one name are an error**, naming both —
  whichever were picked, the other would be silently ignored. Rename one, or
  give the path of the one you mean.
- **Which experiment.** With a task — `alhazen run --task`, or an experiment's
  own `run.py` — it is the experiment the task's code belongs to: the folder
  holding its `pyproject.toml`, wherever the command is typed. With no task
  (`validate`, `check-rig`, `calibrate`, `monitor`, `alhazen rigs`, and
  `alhazen run --mode measure`) it is the current folder, as a relative path
  would be. A task installed from a wheel has no folder of its own; the
  current folder stands in.

`run_experiment(default_rig=...)` takes a name too: `default_rig="laptop"`
starts on the experiment's own laptop, else the shared one. It is what the
run.py `alhazen new` writes passes.

## 4. Extending a shared rig

An experiment rig may begin with `extends: <name>`, naming a shared rig, and
then say only what it does differently. The reference experiment's lab rig,
which used to be a whole file of its own, becomes:

```yaml
# configs/rig-lab.yaml — the shared lab, with this experiment's events and
# its tighter calibration limit.
extends: lab
display:
  photodiode:
    events: [STIM_ON]          # the patch flashes on stimulus onset
devices:
  eyetracker:
    edf_host_filename: amodal.EDF
    accuracy_max_deg: 0.5      # landing position is the dependent measure
  sync:
    event_lines:
      STIM_ON: Dev1/port0/line0
      GO_CUE: Dev1/port0/line1
      SACCADE_ONSET: Dev1/port0/line2
      LANDED: Dev1/port0/line3
```

Everything it does not mention — the monitor, the frame QA policy, the
reward line, the photodiode's corner — is the shared lab's.

```mermaid
flowchart LR
    SHARED["alhazen's rig-lab.yaml<br/>the whole machine"] --> MERGE["merge"]
    OWN["configs/rig-lab.yaml<br/>extends: lab<br/>+ what differs"] --> MERGE
    MERGE --> CHECK["validated as one rig<br/>monitor named rig-lab"]
```

How the two files merge:

| In the experiment's file | Effect |
|---|---|
| a section (a mapping), e.g. `devices: {eyetracker: {...}}` | merged key by key into the shared rig's section, down to the leaves |
| any other value: a number, a string, a list | replaces the shared rig's value; a list is replaced whole, not appended to |
| `null`, e.g. `devices: {reward: null}` | removes what the shared rig has there |
| an empty section, e.g. `devices: {}` | **refused**: in a whole file it means "none of these", but merged it would keep everything the shared rig has — the opposite, silently. Write the nulls instead |

The rules around it, each refused with the file named when broken:

- **Only a shared rig can be extended** — `lab` or `alhazen/lab`, never
  another of the experiment's rigs — so what a rig builds on is one file, the
  same wherever alhazen is installed.
- **A shared rig extends nothing**, so there is never a chain to follow.
- **The merged rig is validated** as a whole, and an error in it names both
  files. A typo in the experiment's file is still a typo.
- **The monitor is named after the experiment's file**
  (`configs/rig-booth.yaml` extending `lab` registers with PsychoPy as
  `rig-booth`), unless either file sets `monitor.name`.

Another monitor on the same kind of machine is an override too: a Mac other
than the shared one is `extends: mac` with a `monitor:` section of its own.

## 5. Real data only on a rig meant for it

Every experiment's `run.py` starts on the rig `laptop` when a command names no
`--rig`. Run mode drives a rig exactly as written, and the shared laptop has
no eye tracker, so a forgotten `--rig` used to open a fullscreen window, file
a run under the real `data/v<version>/`, register the subject, and get no
gaze — a gaze-contingent task then ends every trial `NO_FIXATION`, which is
re-served, until somebody quits. An experiment whose params hook carries state
across sessions (an adaptive search) also loaded that subject's real state and
saved it again. All of it was junk, filed where the analysis looks for
subjects.

So a rig says whether real data may be collected on it, in one line:

```yaml
real_data: false   # a development rig: run mode refuses it
```

A **development rig** is a rig whose settings say `real_data: false`: a
machine for writing, trying and rehearsing an experiment, not for collecting
its data. alhazen's shared rigs each say which they are:

| Rig | `real_data` | Why |
|---|---|---|
| `lab` | `true` | the lab rig: real tracker, reward and sync lines |
| `vpixx` | `true` | the VPixx booth: real panel, tracker and reward pump |
| `laptop` | `false` | the development laptop: no tracker, a GPU shared with everything else (it drops frames as a matter of course), and a desk at no measured distance |
| `mac` | `false` | the same on a Mac, and its monitor numbers are an example MacBook's, not any measured panel's |
| `lab-rehearsal` | `false` | no machine at all: the lab with every device simulated and no window, so a run here would file a scripted participant's arithmetic as a subject. The lab it rehearses collects |

**The default is `true`.** A rig that does not say may collect, so every
experiment rig written before this — a booth only one experiment uses, a lab
rig written as a whole file — runs exactly as it did. **A rig that extends a
shared one inherits its answer**, like everything else it does not mention
(§4): `extends: laptop` is a development rig, `extends: lab` collects, and a
`real_data:` line in the experiment's file overrides either. The scaffold
(`alhazen new`) writes `real_data: false` into the Mac rig it generates and
`real_data: true` into its lab rig.

### What is refused, and when

Only run mode records real data (`Mode.writes_real_data`), so only run mode is
refused. Measure, demo, movie, simulate and test take a development rig as
they always have: test and simulate are what a development rig is for, and
their data goes to the rehearsal root.

The refusal comes as soon as the rig is read, before anything else a session
does:

```mermaid
flowchart TD
    A["--rig (or run.py's default) resolved, loaded and validated"] --> G{"run mode on a rig<br/>that says real_data: false?"}
    G -->|"yes"| R["CANNOT RUN — exit 2<br/><i>nothing asked, run, written or connected</i>"]
    G -->|"no"| P["params loaded"]
    P --> S["subject, session and initials<br/>(flags, else asked)"]
    S --> H["params hook<br/><i>may load a subject's state</i>"]
    H --> B["build_session: database and registry checks,<br/>run folder, window, devices"]
    B --> RUN["SessionRunner.run(): snapshot,<br/>participants.tsv, trials"]
```

So a refused session leaves nothing: no prompt to answer, no params hook run,
no run folder, no `participants.tsv` row, no database row, no subject state,
no window, no tracker connection. `build_mode_session` makes the same check
(a `ConfigError`) for code that starts a run-mode session itself, and the
experiment workspace makes it before a launch (§10).

The refusal names the rig, says it is a development rig, and says what to
type instead — the experiment's rigs that do collect, found the way
`alhazen rigs` finds them:

```text
CANNOT RUN: run mode records real data, and alhazen/laptop (alhazen's shared rig) is a development rig: its settings say `real_data: false`. Nothing was started and nothing was written.
  No --rig was given, so run.py started on its default rig.
  To record a subject, name the machine it sits at: --rig lab or --rig vpixx (the rigs here that collect real data).
  To try the session on this machine, use --mode test or --mode simulate; their data goes to the rehearsal root.
  To record real data on this machine on purpose, give the experiment its own configs/rig-laptop.yaml saying `extends: laptop` and `real_data: true` (docs/rigs.md §5).
```

### A rig that names a stand-in

`real_data` is what a rig says about itself. What its devices are is a second
question, answered from the rig file's backends and not from that line: a rig
that says `real_data: true` (or says nothing, which means the same) and names
a fake backend for any device would otherwise file a session on that fake
under the real data root, with nothing in `session.json` saying so.

So run and training mode — the modes that drive a real subject on the rig as
written — also refuse a rig in which **any device is a stand-in**, unless the
launch itself chose to simulate (`--simulate`), which makes it a rehearsal
filed under the rehearsal root. Which values count:

| Device | Rig key | Stand-in (refused) | Real | Absent (not a stand-in) |
|---|---|---|---|---|
| display | `display.backend` | `simulated` | `psychopy` | — |
| eye tracker | `devices.eyetracker.backend` | `mouse_sim`, `scripted` | `eyelink`, `viewpixx` | no `eyetracker` entry |
| reward | `devices.reward.backend` | `simulated` | `nidaq`, `datapixx` | no `reward` entry |
| sync | `devices.sync.backend` | `simulated` | `nidaq`, `datapixx` | no `sync` entry, or `none` |
| recording | `devices.recording.backend` | `simulated` | `spikeglx` | no `recording` entry |
| spikes | `devices.spikes.backend` | `simulated` | `spikeglx`, `sorted_stream` | no `spikes` entry |

A device a rig simply does not have is **absent**, not a stand-in: a human
booth with no reward line, a rig with no recorder, `sync.backend: none`. Only
a fake implementation is refused. A fake backend is refused whether or not
this session would open the device (a `simulated` reward line under a human
task included): take the entry out of the rig, which is what "this rig has
none" is written as.

The same rule covers devices that are not named in the rig file at all.
`build_session` takes a tracker, reward dispenser, sync output, spike source
or response device as an object in the rig's place; in run or training mode
such an object is a stand-in unless its class says `is_stand_in = False`
(alhazen's hardware classes do). And once the devices are constructed, the
builder asks again of what it actually built: a device that says
`is_stand_in = True`, or a display whose `kind` is `simulated`, is refused
whatever the rig file named, and the run folder it had made is removed (see
below).

```text
CANNOT RUN: run mode records real data, and this device is a stand-in in the rig file configs/rig-booth.yaml: eyetracker (devices.eyetracker.backend: mouse_sim). A session on a stand-in would be filed as measured data. Nothing was started and nothing was written.
  To rehearse on it, use --mode test, or add --simulate (naming what to stand in for) to keep this mode: the data then goes to the rehearsal root and session.json records what was simulated.
  To record real data, fix the rig: name the real backend for the device, or remove a device this rig does not have (docs/rigs.md §5).
```

The check is made where the development-rig check is made — the command line
as soon as the rig is read, `build_mode_session`, and `build_session` before
the run folder exists — by one function (`alhazen.devices.stand_ins`), which
is also what writes the session's record (§7). There is no override: the
explicit way to run on a stand-in is `--simulate` or test mode, and both are
recorded.

### Collecting on a development machine, on purpose

A real pilot on the laptop — a keyboard-only task, say — is still possible,
and is said where it is recorded: the experiment's own rig file.

```yaml
# configs/rig-laptop.yaml — the keyboard pilot of October 2026 runs on the
# development laptop on purpose: real data, no tracker.
extends: laptop
real_data: true
```

`--rig laptop`, and run.py's default, find the experiment's own laptop before
the shared one (§3), so nothing else changes. Because the exception is a
file, it is version-controlled, says why in its own comment, and is part of
every run it records: the run folder's `rig-source.yaml` is the file as
written, its `rig.yaml` the complete rig, and the snapshot's `config.rig`
carries `real_data: true`. There is deliberately no command-line flag for it: a flag
leaves nothing in the repository, has to be typed again at every session, and
is exactly the kind of thing a person in a hurry types to make an error go
away.

### Nothing is written before a refusal

The same promise holds for every check that can refuse a real session at its
start, not only this one. Most of them run before the run folder exists; a
few can only run once the window is open or a device is connected, after the
folder was made. Those leave nothing either: the build **removes what it
created**. `SessionPaths.create` notes the folders it made — the run folder,
its `figures`, and each level above that did not exist yet (`ses-…`,
`sub-…`, `v…`, even the data root) — and a build that fails removes them
again, deepest first, as does a session that is refused at its start before
its snapshot is written. Only folders it made itself, and only while they
hold nothing it did not make: a level that holds another run is left, and
alhazen never deletes a file. The data root is then exactly as it was, and
the run number is not spent (`next_run` counts folders).

Moving the folder's creation after those checks instead was weighed and
rejected: the runner's own check at the start (below) comes after the build
however late the folder is made, and "release what you acquired" is already
how the build treats the window and every device.

The one file a build used to write, the recording pointer
(`recording_pointer.yaml`), is now written right after the snapshot, so the
build itself writes no file at all.

To have a session ask SpikeGLX whether it is saving, and to which run:

```yaml
devices:
  recording:
    backend: spikeglx
    data_dir: /mnt/acq/SGL_DATA
    verify: require          # off (default) | record | require
    host: 10.0.0.5           # SpikeGLX's command server (default 127.0.0.1:4142)
    expected_run: monkeyA_day3   # optional: the run name sessions must be saved under
```

`record` writes what SpikeGLX says and refuses nothing; `require` also
refuses to start a session that is not verified to be saving. Neither ends
a session that is under way: a recorder that stops saving mid-session is a
`RECORDING_STATUS` event, a warning in the log and a count in
`session.json`. It needs the SpikeGLX-CPP-SDK's Python bindings on this
machine; without them the status is `unavailable`, which `require` refuses.

With `verify` set, `run_glob` is checked as well: the folder SpikeGLX is
saving into, `<run>_g<gate>`, must match it. The default `*_g0` expects
gate 0; a rig that records other gates sets `run_glob: "*_g*"`.

| Refusal | Where | Before | Now |
|---|---|---|---|
| run mode on a development rig | the command line, before params | (new) | nothing written |
| run or training mode on a rig that names a stand-in | the command line, before params | (new) | nothing written |
| run or training mode handed a stand-in object | `build_session`, before the run folder | (new) | nothing written |
| run or training mode whose constructed device is a stand-in | `build_session`, after the run folder | (new) | removed |
| a flag the mode refuses, a missing `--task`/`--sub`, an invalid rig or params file | the command line | nothing written | nothing written |
| no version to file under, a database from a newer alhazen, other initials for the subject, mid-trial reward with no dispenser, a simulated clock on a real display | `build_session`, before the run folder | nothing written | nothing written |
| the window refused (a framebuffer that is not the rig's size, Windows display scaling), a refresh rate that disagrees, a rig naming an event the task does not declare, a tracker or spike source that will not connect, a scheduler that refuses, `validate_after_break` with no tracker | `build_session`, after the run folder | an empty run folder, its number spent (with the pointer in it on a rig with a recorder, which then refused the number outright) | removed |
| another session registered the subject with other initials since the build; the snapshot cannot be written | `SessionRunner.run()`, before the snapshot | an empty run folder | removed |

An older database moved aside by `check_schema` is a migration, not a
refusal's leftover: it is kept, renamed, whatever happens next.

The PsychoPy backend also attempts to close a window if a post-creation check
refuses it, including when opened by demos or calibration tools rather than
`build_session`. A cleanup failure is logged without replacing the opening
error.

## 6. Listing them: `alhazen rigs`

```text
$ alhazen rigs
rigs for C:\projects\amodal-averaging (experiment amodal-averaging) — give --rig a NAME, with or without its owner, or the path to a rig file

  NAME                   SOURCE      FILE                    NOTE
  amodal-averaging/lab   experiment  configs/rig-lab.yaml    extends alhazen/lab
  alhazen/lab            alhazen     rig-lab.yaml            shadowed by the experiment's lab (reach this one with --rig alhazen/lab)
  alhazen/lab-rehearsal  alhazen     rig-lab-rehearsal.yaml
  alhazen/laptop         alhazen     rig-laptop.yaml
  alhazen/mac            alhazen     rig-mac.yaml
  alhazen/vpixx          alhazen     rig-vpixx.yaml

alhazen's shared rigs (alhazen 2.0.0) are in ...\site-packages\alhazen\rigs
```

Each rig is listed by its qualified name, owner first, which `--rig` takes
as it is (`--rig amodal-averaging/lab`); the bare name (`--rig lab`) means
the same rig. When the experiment's `pyproject.toml` cannot be read, the
folder's name stands in and a note on stderr says why.

`--project PATH` lists another experiment's. It exits 1 when a rig there would
be refused by name — a file that cannot be read, or two files sharing a name —
so a pre-session script can stop on it.

## 7. What a session records

The config snapshot's `sources` records the rig's **file** under `rig`, as it
always has, and beside it the rig's `rig_name` and its `rig_source`
(`experiment` or `alhazen`). The snapshot's `config.rig` is the merged rig, so
a session that ran on an extending rig is fully described without either file.

`session.json` records what each device of the session was, under `devices`:

```json
"devices": {
  "display":    {"backend": "psychopy",  "role": "real",     "source": "rig", "implementation": "PsychoPyDisplay"},
  "eyetracker": {"backend": "mouse_sim", "role": "stand-in", "source": "rig", "implementation": "MouseSimTracker"},
  "reward":     {"backend": null,        "role": "absent",   "source": null,  "implementation": null}
}
```

Code that calls `build_session` itself (an experiment's test harness, a
script) has no `--simulate` to give. It declares the same decision with
`build_session(..., rehearsal=True)`: the session is not refused in any mode,
its data goes to the rehearsal root (`<data_root>-rehearsal`) and not the
rig's, and `simulated` lists its stand-ins. A session built with no `mode`
(`mode=None`, recorded as `"mode": null`) is never refused, because the rule
only knows `run` and `training` as modes that drive a subject; it is filed
where the caller's rig says, and its stand-ins are recorded in `devices` and
`simulated` like any other's.

`role` is `real`, `stand-in`, `absent`, or `unused` (configured, but never
opened by this session: a human session's reward line). `source` is `rig`,
`launch` (a stand-in the launch put in the rig's place: `--simulate`, simulate
mode, `--headless`, `--mouse`), `builder` (the subject's keyboard) or `handed in` (an object passed to
`build_session`, whose `backend` is its class name). The top-level
`simulated` is set from it: every device whose role is `stand-in` is listed
there, together with what `--simulate` chose, so a test- or simulate-mode
session on a rig that names a fake says so even when no flag did. `simulated`
is `null` only when no device was a stand-in. A session recorded before this
has `devices: null` (or no such key) and a `simulated` that reflects flags
only.

## 8. Calibrations and measurements of a shared rig

`alhazen calibrate gamma` keeps its fit beside the rig's file, because the
rig reads it back as part of itself. A shared rig's file is inside alhazen's
installation, which a reinstall replaces, so for one of those the fit is kept
where the experiment's own file of that name would be —
`configs/rig-lab_gamma.yaml` — and found there again by the shared rig, and
by an experiment rig of that name if one is added later. Run from a folder
with no `configs/`, it refuses before fitting anything.

The stored gamma is applied when the window opens, however the session is
launched (run, simulate, demo, from the dashboard), and `session.json`
records it under `display.gamma`: whether one was applied, the file's name
and SHA-256, and the exponents. A rig with no gamma file runs as before
(`applied: false`). The file holds `gamma`, or `gamma_r`, `gamma_g` and
`gamma_b` for one exponent per gun (a CSV with a `gun` column gives those).
Measure mode is the exception: it opens on the identity ramp.

### Degrees: linear or tangent

Degrees and pixels convert with one pixels-per-degree for the whole screen
(`px_per_cm * distance_cm * tan(1°)`): the linear model, and the default.
It is exact at the screen centre and overstates the angle away from it, by
about 1% at 10° and 4% at 20°. A rig can ask for the exact flat-screen model
instead:

```yaml
monitor:
  visual_angle: tangent     # default: linear
```

Then a position's x and y are each the true angle from the screen centre
along that axis, positions read back with the matching arctangent, and a
gaze error is the true angle between the two lines of sight. `Screen` has
one conversion for each kind of quantity, and under `tangent` they differ:

| API | For | Linear | Tangent |
|---|---|---|---|
| `deg2px` / `px2deg` | one coordinate: a point's distance from the centre along an axis | `deg * px_per_deg` | `d * tan(deg)` |
| `size2px` / `px2size` | a full width or diameter, centred, endpoint to endpoint | `deg * px_per_deg` | `2 * d * tan(deg / 2)` |
| `separation_deg(a, b)` | the angle between two points, such as a gaze error | distance in px over `px_per_deg` | angle between the lines of sight |

Use `size2px` for a width: a 20° bar drawn `deg2px(20)` wide has its ends at
`±d*tan(20°)/2`, which are 20.63° apart; `size2px(20)` puts them at
`±d*tan(10°)`, 20° apart. The fixation point's diameter, the calibration
picture's longer side and the ruler bar use `size2px`. Under `linear` the
two are the same number, so nothing a linear rig draws has moved.

Not rescaled under either model: a size is the pixels it has centred on the
screen centre, and a shape drawn elsewhere keeps those pixels and subtends
less. Radius-like settings (a fixation window's radius, a stability limit)
go through `deg2px`: the distance from the centre of a point that many
degrees out. A task that sizes its own stimuli with `deg2px` keeps doing
so; nothing downstream is rewritten.

Measure mode's gaze accuracy, bias, precision and gain follow the model
too (angles at the eye under `tangent`). Three things stay on the linear
centre scale under either model and say so: `analysis.saccades.
eyelink_onsets` takes the caller's `px_per_deg`; the TRACKPixx3 calibration's
raw-vector stability spread has no screen position to convert; and the
simulated subject's gaze noise is added in px at `px_per_deg`.

The model assumes a flat screen viewed along its normal from `distance_cm`,
with the eye in line with the screen centre.

The option is part of the monitor block, so it is in the run's
`config_snapshot.yaml` and analysis reads each run back with the model that
placed it; `session.json` `display.visual_angle` names it too. A snapshot
without the key is a linear run. Runs under the two models are not in the
same units away from the centre, so do not pool their positions in degrees
without converting: `alhazen.analysis.visual_angle` turns a linear run's
degrees into true visual angle (`linear_to_visual_angle`, `eccentricity`,
`separation`) and refuses a run that is already tangent (`require_linear`).

### High bit depth on a VIEWPixx (optional)

An ordinary window sends each gun 8 bits. A VIEWPixx takes 16-bit values
through two of its video modes, and a rig can ask for one:

```yaml
display:
  high_bit_depth:
    mode: M16                 # or C48
    # device: VIEWPixx        # the libdpx name, and the pypixxlib.viewpixx class
    # shader: "my_rig.vpixx_shader:setup"       # instead of VPixx's own set-up
    # shader_teardown: "my_rig.vpixx_shader:teardown"
    # gamma: refuse           # or identity
```

Without the block nothing changes: the window, its ramp and its output are
the ones every session has had.

| Mode | What the device forms | Cost |
|---|---|---|
| `M16` | red and green bytes joined into one 16-bit value for all three guns | greyscale only |
| `C48` | bytes of an even/odd pixel pair joined into 16 bits per gun | half the horizontal resolution |

**The route is VPixx's documented one.** As in VPixx's M16 and C48 PsychoPy
examples, the window is opened with `useFBO=True, depthBits=16`, the mode is
set with `DPxSetVidMode` and sent with `DPxWriteRegCache`, and the shader is
set up with `pypixxlib.shaders.setUpShaderAndWindow(device, window)`, where
`device` is pypixxlib's own `VIEWPixx()`. A rig may name its own adapter
instead (`shader: "module:function"`, called as `function(window, mode)`).
The window's colour space is not changed: the examples' `colorSpace="rgb1"`
is how they write colours, and a task chooses its own.

What the launch does, in order:

1. Checks that the installed PsychoPy's `Window` takes `useFBO` and
   `depthBits`, opens it, and checks that PsychoPy reports the offscreen
   framebuffer exists (it turns `useFBO` off by itself when it cannot build
   one).
2. Sets the identity gamma ramp. A correction applied through the graphics
   card's ramp scrambles the bytes that spell the 16-bit value.
3. On the session's one VPixx link, under its lock: selects the display,
   reads the mode it is in (which must name a mode, or nothing is changed),
   arms the rollback, writes the new mode, reads it back, and selects the
   DATAPixx3 again.
4. Under the same lock, with the display selected: calls the shader set-up,
   checks libdpx for a fault, and selects the DATAPixx3 again.

There is no second connection. With VPixx's own set-up, pypixxlib's
`VIEWPixx()` constructor calls `DPxOpen` and selects the display; it runs
under the lock and the session joins the link as a holder of what it opened,
as it does for the TRACKPixx3. The video mode is therefore set up before the
tracker, reward gate and sync lines open, and is refused if the link's own
`DPxOpen` has already opened the device for one of them.

**It never falls back.** A PsychoPy without the arguments, a framebuffer
PsychoPy gave up on, a missing pypixxlib or shader module, a display that
does not answer, a mode that cannot be read before or after the write, a
write that leaves a fault, a set-up call that raises or leaves a fault, a
DATAPixx3 that cannot be selected again while another device uses it, or a
simulated display each stop the launch with what failed.

**Teardown.** When the window closes, on a clean end or a failed launch, the
mode the display was found in is written back and read back, the link is
released, and the window is closed whatever happened. A restoration that
fails is raised: a display left in M16 shows every ordinary window wrongly.
The mode put back is the one found, also when that was not `C24` (a warning
says so).

**Gamma.** A rig with a gamma file and this option is refused by default.
`gamma: identity` runs on the identity ramp with the file recorded
(`display.gamma.withheld`) and not applied; linearising is then the task's
job. `alhazen measure`, `alhazen calibrate` and the demo do not use the
mode: they open the ordinary window.

**What is recorded** (`session.json`, `display.bit_depth`), each on its own:

| Key | Meaning |
|---|---|
| `requested` | the mode the rig asked for, or `null` |
| `video_mode` | `confirmed`: the device's mode register read back as the mode; with the mode found before, and whether the DATAPixx3 was selected again |
| `shader` | `called`: which set-up function ran and that it returned with no libdpx fault. Its `not_established` list says what that does not show |
| `window` | what PsychoPy reported about the offscreen framebuffer |
| `encoded_bits` | 16 for a confirmed mode, by VPixx's definition of the value the device forms; `null` when no mode was requested |
| `effective_bits` | always `null`: the precision of the light is unknown until the photometer checks below |

None of these comes from the GL framebuffer's depth
(`display.gl.bits_per_channel`). In the PsychoPy this was read against,
`depthBits` sizes the depth buffer and the offscreen framebuffer is float
whatever it is set to; neither says what reaches the panel.

**Not established from public sources**, and recorded as such rather than
assumed: pypixxlib's `shaders.py` is not published with VPixx's
documentation, so what `setUpShaderAndWindow` does to the window and the
device, whether the frame it draws has the mode's byte layout, and how it
would be undone are not known to alhazen; nor is whether a repeated
`DPxOpen` is harmless (VPixx's own example calls it after the constructor).
pypixxlib documents `DPxOpen` as opening "VPixx devices" and `DPxClose` as
closing "the currently selected" one, and not whether one close releases
every device. So when `VIEWPixx()` fails part-way on a link nothing else
holds, `DPxClose` is called once and the error says that this is all that
was done; `DPxIsReady`, which answers for the selected device only, is not
used to decide whether there is anything to close.

**Declaring contrasts.** Nothing inspects what a stimulus draws. A task that
depends on low contrasts says which:

```python
class MyTask(Task):
    def shown_contrasts(self):
        # (Michelson contrast, mean as a fraction of the display's range)
        return [(self.params.contrast, 0.5)]
```

When the session is built each pair is checked and written to
`display.bit_depth.contrasts`, and one that cannot be encoded as asked is
warned about (the launch goes on). A task that declares nothing, the
default, is not checked. `display.precision.check_contrast(contrast, mean)`
is the same check for a task to call itself.

The check is arithmetic on codes for **a symmetric modulation about a fixed
mean**: the endpoints `mean * (1 - contrast)` and `mean * (1 + contrast)`,
as fractions of the range, are each rounded to the nearest of the `2**bits`
codes (16 for a confirmed mode, otherwise 8, labelled as assumed), and the
encoded contrast is `(high - low) / (high + low)` of those codes. A request
fails when both endpoints land on one code or the encoded contrast is more
than 5% of the request away. The warning quotes the smallest symmetric step
about that mean, `1 / ((2**bits - 1) * mean)`: 0.78% at mid-grey for 8 bits,
0.0031% for 16. It takes luminance as proportional to the code. It is not a
bound on the luminance error of a stimulus and says nothing about gamma,
dithering, the shader or the panel.

**Rig-only release gate (photometer; not run by any test).** Before data
that depends on a contrast below 1% is collected in this mode:

1. Warm the display up for at least 30 minutes, in the room lighting of the
   experiment, with the photometer fixed at the screen centre.
2. Launch a session through the normal path with `display.high_bit_depth`
   set, and check `session.json`: `video_mode.state` is `confirmed`,
   `encoded_bits` is 16, and `shader.host_reselected` is `true`.
3. Show uniform fields at the mean luminance and at the mean plus 1, 2, 4,
   8, 16, 64 and 256 16-bit codes, several readings each, in random order.
4. Check that luminance rises with every step within the photometer's
   noise, by the amount a linear reading of the codes predicts, and that
   256 codes equal one 8-bit code measured in the ordinary mode. If one
   code is below the photometer's noise, note the smallest increment that
   was resolved: that, not 16, is the precision established.
5. Show gratings or fields at each contrast the experiment uses below 1%
   (for example 0.1%, 0.2%, 0.5%) and compare the measured peak-to-trough
   difference with the request and with the `encoded_contrast` recorded.
6. Repeat step 3 at the lowest and highest mean luminance the experiment
   uses, and with the task's linearisation on if it has one.
7. Close the session and check an ordinary window looks right again (the
   display is back in its previous video mode), and that the tracker and
   reward still answer.

### The display on record

Before the first trial `session.json` gets a `display` block: what the
window was, so a run's stimuli can be read against it later.

| Key | What it holds |
|---|---|
| `refresh` | The measured rate, where it came from, and the spread of the flip intervals (`sd_s`, `min_s`, `max_s`, missed refreshes). The times are the clock read when `flip()` returned, never a panel onset. `display_timing` keeps the full measurement where it always was. |
| `gamma` | The correction applied, its file name and SHA-256 (above). |
| `fullscreen`, `requested_fullscreen` | Whether the window is fullscreen, and whether it was asked to be. |
| `framebuffer`, `configured` | The drawing surface in device pixels, and the size the rig file gives. |
| `gl` | The OpenGL renderer, vendor and version that drew it. |
| `bits_per_channel` | The framebuffer's red, green and blue depth as the GL context reports it. Null when it does not say. |
| `compositor` | `state` (`on`, `off`, `unknown`) and `how` it was found out. |
| `variable_refresh` | The same, from the rig's `display.variable_refresh`; `unknown` when the rig does not say. |
| `vpixx` | When a session device holds a VPixx link. `panel`: the panel's video mode and scanning backlight, both `unknown` with the reason, because the panel is not queried. `interface`: the DATAPixx3's own `video_mode` and `scanning_backlight_register`, which describe the interface and do not establish what the panel is doing. |

A value that cannot be read is null or `unknown`, with the reason, and is
never filled in with a guess. The simulated display has no window, and says
so (`window: false`). A display that cannot describe itself has `window:
null` and the reason under `not_read`; the session still starts.

All of it is recorded and nothing is refused, unless the rig names states it
will not run in:

```yaml
display:
  variable_refresh: "off"     # as set in the graphics driver; no query reports it
  refuse: [windowed, compositor, variable_refresh]
```

A state named in `refuse` must be known to be off, or the session stops
before trial 1 saying which one it was. `compositor` cannot pass on macOS,
which always composites, and `variable_refresh` passes only when the rig
declares it `"off"`. Only the simulated display, which is known to have no
window, is exempt; a display whose state could not be read is refused.

`session.json` also gets `hardware` (the part number, firmware revision, ID
and serial of each VPixx device a session device holds; the serial is the
`S/N` field of the device's production record, and no other field of that
record is kept; what could not be read is listed under `not_read`) and
`environment` (the Python version, the platform, and the hash of
`packages.lock`). The run folder's `packages.lock` lists every distribution
installed in the interpreter that ran the session, one `name==version` a
line. It is an inventory of what was installed, not proof of which versions
were imported: code can also come from an editable checkout, `PYTHONPATH` or
the experiment folder. If the inventory cannot be taken the session starts
without the file and `environment.packages.not_read` says why. When the
experiment folder has a `uv.lock`, its hash is recorded too.

Measure mode's reports are data, not configuration: a reading of the machine
as it was that day. From the command line they go under the rig's data root,
`<data_root>/measurements/rig-<name>_<stamp>.json`, shared rig or not, beside
the calibration ledger and out of the repository with the rest of the data
(or into `--measure-out DIR`). In the experiment workspace every report is
also kept with the rig config it measured, and a config can be measured on
the Rigs page with no experiment ([measure-rig.md](measure-rig.md#where-the-measurements-are-kept)).

## 9. Moving an experiment onto the shared rigs

1. Delete a rig file that is identical to the shared one (`rig-laptop.yaml`,
   `rig-mac.yaml` in several experiments): `--rig laptop` then finds the
   shared rig.
2. Replace a rig that differs from a shared one in a few places with
   `extends:` and those places (§4). `alhazen validate --rig lab` shows the
   result loads, and `alhazen rigs` shows what extends what.
3. Keep whole files for machines only this experiment uses.

## 10. In the dashboard: this machine's rig configs

The [experiment workspace](workspace.md) runs on one machine, and every
session it launches runs on **one of that machine's rig configs**: named,
complete rig files such as `eyelink`, `keyboard` or `monkey-daq`, one of them
the **default**. Which machine a session runs on is decided by where the
dashboard is running; which of its configs, by the chooser on the Run page.
The configs belong to the machine, not to any experiment: every registered
experiment's sessions choose among the same ones. They are kept in the
workspace's own state folder, never in an experiment's repository, and can be
edited on the dashboard's **Rigs** page and on your
Experiment Platform (the separate alhazen-platform package),
which keep them in sync:

```text
<state>/machine-rig/
  configs.json                 the index: each config's id and name, the default,
                               this machine's id, and the sync state
  rig-<first>.yaml             the first config, where alhazen 3.5.0 kept its
  rig-<first>_gamma.yaml,      single machine rig (with its gamma, reward
  rig-<first>.reward.yaml,     calibration, machine.json and history/)
  machine.json, history/
  configs/<name>/
    rig-<name>.yaml            every other config: no extends, no event names
    rig-<name>_gamma.yaml      a measured gamma (alhazen calibrate gamma), when there is one
    rig-<name>.reward.yaml     the reward calibration (Measure rig, Juice per pulse)
    config.json                where it came from, and every save
    history/                   every earlier version of the file
    measurements/              what Measure rig measured on it (measure-rig.md)
  trash/<name>.<time>/         a deleted config, moved here, never destroyed
```

`<state>` is the dashboard's state folder (`~/.alhazen/dashboard`, or
`--state-dir`). Each file is named like any rig (§1), so PsychoPy registers
its monitor as `rig-<name>` and the gamma and reward calibration are found
beside it exactly as they are beside an experiment's file (§8). A state
folder is one **machine**: it gets a random id (`mc_…`) the first time
alhazen 3.6 opens it, which is how the platform tells your machines apart.
Two state folders on one computer (yours, and the one Mana runs its copies
from) are two machines, each with its own configs.

```mermaid
flowchart LR
    T["an Alhazen preset, or a copy of<br/>a config on this machine"] -- "Add a config: a starting point" --> M["<state>/machine-rig/configs/eyelink/rig-eyelink.yaml<br/>one of this machine's configs"]
    P["the platform's Machines page"] <-- "synced (library connection)" --> M
    M -- "chosen on the Run page" --> S["the session's rig<br/>(changed for this session only)"]
    S -- "written into the run folder,<br/>launched as --rig <file>" --> R["session.json rig.origin:<br/>config, sha256, changes, event lines"]
    S -. "Save to eyelink" .-> M
```

### Adding and editing configs

The dashboard's **Rigs** page (under **Settings**, at
`#/settings/rigs`) has this machine's rig configs, with no experiment open: every
config with its default mark, whether it can run (a config that fails the
checks a launch makes is listed with the reason and cannot be chosen), its
sync state and its last save. **Add a config** asks for a name and what it
starts from: a shared Alhazen preset (`lab`, `lab-rehearsal`, `laptop`,
`mac` or `vpixx`) or a copy of another config on the machine. No experiment
needs to be registered. The config is independent of its starting point;
event names are chosen per session (below). **Edit**
shows its settings by section (or as YAML), checks them as a launch would,
and saves only if the file has not changed since it was opened, keeping the
previous one in `history/` (changing a device's backend in the settings takes
out the settings the new backend does not use, since a rig that sets one is
refused; they are listed as removed and come back with the old backend); **Rename** renames its file and the gamma and
reward files beside it (not while the Rigs page measures it or a session runs on it; a
rename from the platform then waits for the next sync after it is free); **Make default**; **Delete** (asked first; the
default cannot be deleted, nor one being measured) moves it to `trash/`;
**History** lists its saves and shows any earlier version; **Measure** shows
what was measured on it (the latest result per measurement, when, what it
bears on, whether the config changed since, and the history, from this page
or an experiment's Run page) and measures it now with no experiment
([measure-rig.md](measure-rig.md#where-the-measurements-are-kept)). A
config's data folder, when it is relative, is
inside the folder of whichever experiment runs on it. An experiment's
**General** page holds its notes and people only, with one line pointing to
Rigs; the Run page's **Edit this config** opens the config it runs on there,
its editor open, and the Run page's notes about a config that does not load
send you there too.

Where the system tells the screen's drawing size, a fullscreen config whose
Width and Height are not that size says so before the launch, in the
sentence the run itself would refuse with: on the Display lamp, on the
launch row (Start run is held) and in the editor, where **Use W x H** puts
the screen's numbers in. That is macOS, Linux under X11 with one monitor,
and Windows with one monitor at 100% scale. With several monitors on
Windows (or under X11) nothing is checked before the launch, because which
monitor a Screen index names is decided by the window toolkit when the
window opens, not by the order the system lists them in; on Windows the
editor says so. A Windows screen at another scale is not checked either:
whether a window then draws on the panel's pixels depends on the process
that opens it. The run's own check stands in every case.

The same from a terminal, before anyone opens the page:

```bash
alhazen rig init --name lab --from lab                      # alhazen's shared lab
alhazen rig init --name eyelink --from configs/rig-booth.yaml --project ~/projects/amodal-averaging --default
alhazen rig list
alhazen rig show --config eyelink
```

All take `--state-dir`. The first config a machine gets is its default.

**From alhazen 3.5.0.** A 3.5.0 workspace kept one machine rig at the top of
`machine-rig/`. 3.6 makes it the first config, named as it was, and the
default, where it is: nothing is moved or rewritten (its bytes, `history/`,
gamma and reward calibration and `machine.json` stay), and the Rigs page
says so once. A 3.5.0 dashboard on the same state folder afterwards keeps
working: it ignores `configs/` and `configs.json`, sees and runs exactly that
first config whichever is the default, and what it saves to it is picked up
by 3.6 as a change made on this machine. If the first config is deleted in
3.6 and a 3.5.0 dashboard then sets a machine rig up again, 3.6 adopts that
file as a new config. Nothing else an existing workspace holds is moved or
rewritten: `projects.json`, the runs, their records and the people registry
stay as they are, and the history still names each earlier run's rig as it
was launched. An experiment's own rig files stay in its repository and keep
working for `run.py` and `alhazen run` (§3, §4); the workspace can still
read their event lines (below) but does not offer them as presets. Each
experiment's data folders are still found from its own rigs as well as from
each config's `data_root`, so data recorded before (or from the command line)
stays on the Data and Sessions pages.

### On the platform, and keeping the two in sync

When the dashboard is connected to a library ([Your library](workspace.md#your-library)), its
configs also appear on that platform: under **Machines** on a self-hosted
platform (`alhazen platform serve` / `local`), under **My machines** in
Mana. On a self-hosted platform the configs sit under the machine of the token
the dashboard is connected with, whatever the names; every state folder on this
computer that uses that token lands on the same machine. There each config can
be read and edited with the same sections and a YAML view, added (from a copy, or from the starting points this machine
offers), renamed, made the default or deleted, and the measured gamma and
juice per pulse are shown (read only: they are measured on the machine).

The machine's own files are what runs, and they keep working offline. The
platform keeps a copy per machine, and the two are kept in step over the
library connection: when the dashboard reads the library, every few minutes
while it runs, after every change made on it, and on **Sync now**.

- A change made on the dashboard is sent; one made on the platform is taken
  by the machine at its next sync, **after the checks a launch makes**. One
  that fails them is refused: the platform shows it as refused with the
  reason, and the machine keeps running its own version.
- Every change names the version it replaces, so nothing is overwritten that
  the other side has not seen. When both sides changed a config since they
  last agreed, neither is overwritten: both pages show both versions, and the
  person keeps one, on either side.
- A deletion asked on the platform of a config that was changed on the
  machine since is not applied: the machine's version stays.
- A platform without rig configs (alhazen before 3.6), one that cannot be
  reached, or no library at all leaves everything on the machine; the
  Rigs page says which.

The protocol is in
[docs/design/machine-rig-configs.md](design/machine-rig-configs.md).

### What a session can change

The Run page's **Rig** section offers this machine's configs, and only
those: a chooser with the default chosen (or the config the page was opened
for, `?rig=<name>`, which `alhazen dashboard --rig-config <name>` and Mana's
Run use). Changing the config starts the section again from that config.
It shows the rig as the session will run it. Under **Rig settings for this session** every
setting is listed under the Monitor, Display, Eye tracker, Reward, Sync, Live
monitor and Data headings, with the control its value takes, as the task
parameters are; a setting changed for this session is marked and has a reset
button giving the config's value, and **Reset all** puts everything back.
These changes are this session's only. **Save to <config>** (asked first,
listing each change) makes them that config's for every later session of
every experiment; the file is then written from its settings, so its
comments go, and the previous file is kept in `history/`.

Two things a session may not change, each refused before anything is
written:

- **`real_data`** is the machine's (§5). A development machine is a
  development rig for every session on it; set `real_data: true` in the
  machine's rig, with a comment saying why, if subjects are recorded there.
- **Measure rig** measures the chosen config as it is saved and keeps what it
  measures beside it, so it runs the config's file itself, read only, and
  refuses a launch that carries changes.

### Event lines

Which of a task's events go out on which sync line, and which flash the
photodiode, are each experiment's, not the machine's (§2): a machine rig
naming an event one task never declares would refuse every other
experiment's sessions. So the machine's rig names no events — they are left
out at set-up, and the editor refuses them — and the Run page's **Event
lines** table assigns them per session. It lists the task's own events first,
each with its line and a photodiode tick, the events every task has folded
underneath, and says plainly how many events go out on a line and that every
other one pulses nothing. Lines are typed, with the device's own offered (an
NI DAQ's `Dev1/port0/lineN`, a DATAPixx3's `DATAPIXX3/doutN`). The two other
settings each experiment adds on a tracker — the EDF file name and a
calibration limit — sit under it.

#### Analog event pulses (optional)

`devices.analog_events` plays short voltage pulses on an NI-DAQ analog
output at named events, as backup trial markers for a recorder. It is off
unless `enabled: true`, and it names events, so it belongs in an
experiment's rig file like the event lines. Fields, limits, how it shares
the device with an analog reward, and the bench checklist are in
[Analog event pulses](analog-events.md). Not run on hardware.

#### A word latched on the video sync (optional)

An event line is pulsed by software after `flip()` returns, one event after
another, so its edge trails the frame by a varying amount. A rig with a
DATAPixx3 can instead name a **visual trigger** in its sync block:

```yaml
devices:
  sync:
    backend: datapixx
    visual_trigger:
      event_bits: {FIX_ON: 0, STIM_ON: 1}   # event -> DOUT bit, 0-23
      trial_bits: [4, 5, 6, 7]              # trial index mod 16, low bit first
```

Before each flip that carries one of these events the engine writes one
word (the bits of every event on that flip, plus the trial index on
`trial_bits`) with `DPxWriteRegCacheAfterVideoSync`, so the device applies it
on the vertical sync rather than when software gets round to it; the next
flip clears it the same way. A reserved `VISUAL_TRIGGER` event records the
word. Its time is the session clock read after the flip returned, as for
every flip event, and is not the hardware onset: that is the edge in the
neural recording. `lead_ms` is how long before that read the word was
written, and `suspect` is set when that is more than a frame and a half.

- An event is on `event_bits` or on `event_lines`, not both, and the two
  never share a DOUT bit.
- Only events queued on a flip (`ctx.emit_on_flip`) can be named. Reserved
  events, which alhazen emits itself and not always on a flip
  (`TRIAL_START`, `TRIAL_END`, `REWARD`), are refused when the session is
  built.
- Nothing about a mark ends a running session. A named event that reaches
  the record with no word of its own (emitted off a flip) gets a
  `VISUAL_TRIGGER_MISSING` event (`event`, `trial`, `why`) and a warning in
  the log, and the trial carries on. `session.json` has the totals at the
  end: `visual_trigger: {words, missing}`.
- The blank flip that ends a trial raises no word. An event still queued
  when a trial is cut short before its flip was never shown and is not
  emitted (as before), so it is neither marked nor counted missing.
- Pixel mode is not offered: every flip alhazen does not draw would put out
  a word of its own.
- NI-DAQ lines stay software pulses.
- Not yet run on a DATAPixx3: `monitor.photon` (docs/measure-rig.md) is the
  check that the word leads the light by what the panel explains.

**Which recorder input an output is wired to** is `recorded_bits`, read only
by offline alignment (`alhazen report --neural`); nothing in a session uses
it:

```yaml
devices:
  sync:
    backend: datapixx
    event_lines: {STIM_ON: DATAPIXX3/dout17}
    recorded_bits: {STIM_ON: 1}   # dout17 goes to the recorder's digital input 1
```

Without it an output's own number is taken (`line3` and `dout3` are bit 3),
and a DOUT above 15 is refused with a request for this entry.
`alhazen report --sync-bit STIM_ON=1` says the same for one report, for a
run recorded before the entry existed.

The photodiode patch is drawn black on the blank that ends a trial, so it
is black through the gap between trials. An armed event with no flip of its
own (`TRIAL_START`, a mid-trial `REWARD`) flashes the first flip after it in
its trial, and a `PHOTODIODE_FLASH` event names which events that flip
marks.

Nobody has to edit YAML for this, and nothing pulses or goes missing
silently. A session starts from, in this order:

1. **the last session of the same experiment and task on this config** —
   its event lines, photodiode events, EDF name and calibration limit, as it
   ran with them;
2. else **the experiment's own rig named like the config**
   (`configs/rig-lab.yaml` for the config `lab`), which is where an
   experiment kept them before;
3. else **nothing**: no event goes out on a line, and the table says so.

An event the task does not declare is left out of what is carried, and said.
A launch whose rig names an event the task does not declare is still refused,
now by the workspace before anything is written (the session refuses it too).
The task's events come from its parameter schema (`x-alhazen-events`, read in
the project's interpreter); an alhazen from before that lists only the lines
already assigned, and the session checks the names itself.

### What a session records

A session on one of this machine's configs runs **its own copy**, written into the
workspace's run folder as `rig-<name>.yaml` (with the machine's gamma and
reward calibration beside it) and launched as `--rig <that file>`. An
unchanged rig is the machine's file byte for byte; a changed one is its
settings under a header listing each change. `rig.yaml` beside it is the same
bytes, for the Sessions page. The session copies the file into its data run
folder as it copies any rig (`rig-source.yaml`, `rig.yaml`), and records
where it came from in `session.json`:

```json
"rig": {
  "name": "lab", "source": "experiment", "file": ".../runs/<id>/rig-lab.yaml",
  "origin": {
    "kind": "machine", "machine": "lab", "config": "c3f9a01b2d4",
    "file": "<state>/machine-rig/configs/lab/rig-lab.yaml",
    "sha256": "4bda…",
    "changes": [{"path": "monitor.distance_cm", "machine": 57.0, "session": 60}],
    "events": {"source": {"kind": "last-session", "label": "…"},
               "event_lines": {"FIX_ON": "Dev1/port0/line0"}, "photodiode_events": ["FIX_ON"]},
    "workspace_run": "<id>"
  }
}
```

`rig.origin` is passed with `--rig-origin <run folder>/rig-origin.json` to an
alhazen that takes it (the `rig-origin` capability); an older one runs the
same file and records `origin` as nothing, while the workspace's `run.json`
and `launch.json` say the same either way (`rig: "machine"`, `rig_name`,
`rig_source: "machine"`, `rig_config` (the config's id, since 3.6),
`rig_changes`, `rig_carried`, `rig_events_source`, `machine_rig: {file, sha256}`). The Sessions page shows a session's rig, its
changes and its event lines.

### Rigs named by a client

A launch request that names a rig (`rig`: an experiment's file or
`alhazen/<name>`) still launches it as before (merged, refused on a
development rig in run mode, copied as `rig.yaml`), for a script that drives
the workspace's API. The page never sends one.

### Decisions (2026-10-21, alhazen 3.8.0)

| Decision | Why |
|---|---|
| The configs have their own page, **Rigs**, beside Experiments in the sidebar, not a panel on each experiment's General page | They are the machine's and shared by every experiment; shown inside an experiment, they read as if they belonged to it. |
| Placement only: storage, validation, sync, calibrations and the Run page's per-session choice are unchanged | The 3.6 design was already machine-wide (`<state>/machine-rig/configs.json`); only where the page shows it was wrong. |

### Decisions (2026-10-21, alhazen 3.6)

| Decision | Why |
|---|---|
| Several named configs per machine, one the default; the Run page offers only those | A machine often has more than one set-up (an EyeLink, a keyboard-only one, a monkey's DAQ); picking among alhazen's or an experiment's rigs at each session offered rigs of other machines. |
| Only shared Alhazen presets and machine copies as starting points | Registering an experiment should not change which hardware presets a machine offers. |
| 3.5.0's machine rig stays where it was, as the first config | Nothing is moved or rewritten, and a 3.5.0 dashboard on the same folder keeps running exactly that config instead of silently finding none. |
| A config has a stable id and a name; renaming renames its files | Sync and run records follow the id; the name is the rig's file name, PsychoPy's monitor name and the session copy's name, so they must agree. |
| The machine's files run, and work offline; the platform keeps a synced copy | A session must never depend on a server being up; the platform is where the person edits from elsewhere. |
| The machine validates every platform edit before taking it, and refuses with the reason | Only the machine's alhazen can check a rig as a launch would; a refused edit never replaces what runs. |
| Compare-and-set on revisions; conflicts keep both versions | Neither side overwrites a change it has not seen; the person decides. |
| Sync over the library connection (machine token or a local platform's token) | One connection per machine, already set up for the library; no new credential. |
| A state folder is a machine (random id), never a host name | Stable across renames and networks, and nothing identifying enters a repository. |
| Calibrations (gamma, juice per pulse) stay on the machine, shown read only on the platform | They are measurements of that hardware, made there. |

### Decisions (2026-10-19)

| Decision | Why |
|---|---|
| One rig per workspace, determined by the machine; no rig menu | The machine a session runs on is where the dashboard runs; a menu offered rigs of other machines, and the rig a session got depended on which experiment's folder held which file. |
| One flat file, no `extends` | The machine is the same for every experiment run on it; a merged pair of files said less plainly what it was, and a change to a shared rig changed it silently. |
| Kept in the workspace's state folder, not a repository | It describes this machine, which a repository shared by several machines cannot; research repositories carry no machine-identifying values. |
| Per-session changes, recorded with the session; saving them to the machine is a separate, confirmed action | A session's changes are its own (a different viewing distance that day); making them every later session's is a decision about the machine. |
| Event names never in the machine's rig; carried per experiment and task | They are each task's; a machine rig naming one would refuse every other experiment's sessions. Carrying them means nobody edits YAML per session, and the table shows what pulses. |
| `real_data` not changeable per session | Whether real data may be collected is a property of the rig (§5), decided where it is version-controlled and commented. |
| Measure rig runs the machine's file | What it measures (gamma, juice per pulse) belongs beside the machine's file, and describes the machine as saved. |
| Named rigs still accepted by the API | Scripts that drive the workspace keep working; `run.py`, `alhazen run` and every experiment repository are unchanged. |
