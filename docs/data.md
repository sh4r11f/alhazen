# Data on disk

*Where a session's data goes, what each file in a run folder is for, how the
experiment's version decides the folder, what changed in alhazen 2.0 and
2.14, and how to share a pseudonymized copy.*

Every session that runs trials (`run`, `test`, `simulate`) writes one **run
folder**. The run folder is the record: the database and the live monitor are
mirrors of it, and nothing in it is ever overwritten — running the same
subject, session and task again makes the next run number.

## 1. The layout

A rig's `data_root` holds what belongs to the whole experiment at its top, and
one folder per **version of the experiment** below that. Every run sits inside
the version that recorded it:

```mermaid
graph TD
    ROOT["data_root/<br/><i>the rig's data_root</i>"]
    ROOT --> PT["participants.tsv<br/><i>every subject once, with its initials</i>"]
    ROOT --> DB["experiment.sqlite3<br/><i>a queryable mirror of every run of every version</i>"]
    ROOT --> TS["sub-&lt;ID&gt;/training_state.yaml<br/><i>a subject's place in its curriculum</i>"]
    ROOT --> V1["v0.4.0/"]
    ROOT --> V2["v0.5.0/<br/><i>one folder per experiment version</i>"]
    V2 --> SUB["sub-&lt;ID&gt;/"]
    SUB --> SES["ses-&lt;NNN&gt;/"]
    SES --> RUN["run-&lt;NN&gt;_task-&lt;name&gt;/<br/><i>one run</i>"]
    RUN --> SJ["session.json<br/><i>the identity card</i>"]
    RUN --> SNAP["config_snapshot.yaml<br/><i>everything that ran</i>"]
    RUN --> RIG["rig.yaml<br/><i>the complete rig, defaults included</i>"]
    RUN --> SRC["rig-source.yaml · params.yaml<br/><i>the files it started from, as written</i>"]
    RUN --> RIGM["rig-merged.yaml<br/><i>the two rig files merged, when the rig extends a shared one</i>"]
    RUN --> CSV["&lt;base&gt;_trials.csv · _events.csv · _frames.csv"]
    RUN --> LOG["session.log · figures/"]
    RUN --> MAN["manifest.yaml<br/><i>a hash of every file, written last</i>"]
```

The same tree as a listing, with the file name stem (`<base>`) spelled out:

```
data/
├── participants.tsv
├── experiment.sqlite3
├── sub-01/training_state.yaml          only for a subject trained under a curriculum
└── v0.5.0/
    └── sub-01/
        └── ses-001/
            └── run-01_task-saccade-bias/
                ├── session.json
                ├── config_snapshot.yaml
                ├── rig.yaml                    the complete rig
                ├── rig-source.yaml             the rig file as written (runs after 2.16)
                ├── rig-merged.yaml             only for a rig file that extends a shared rig
                ├── params.yaml
                ├── sub-01_ses-001_run-01_20260928_trials.csv
                ├── sub-01_ses-001_run-01_20260928_events.csv
                ├── sub-01_ses-001_run-01_20260928_frames.csv
                ├── sub-01_ses-001_run-01_20260928_journal.jsonl
                ├── session.log
                ├── figures/
                └── manifest.yaml
```

**What spans versions stays at the top.** A subject is the same person or
animal whatever version of the protocol they sit through, so the subject
registry (`participants.tsv`), the experiment database and each subject's
training state live at the unversioned root. Everything a single session
produced lives in its run folder, under its version.

**Rehearsals have a root of their own.** `test` and `simulate` write the same
tree under a sibling of the data root, `data-rehearsal/` for a `data_root` of
`data/` ([modes](modes.md#the-rehearsal-root)): its own `participants.tsv`,
its own database, its own `v<version>/` folders. Nothing a rehearsal writes is
ever under the real root.

**Run numbers count within a version.** The next run number is one past the
highest run folder already in `v<version>/sub-<ID>/ses-<NNN>/`
(`alhazen.modes.session.next_run`). A new version therefore starts at run 1,
and sub-01 ses-001 run-01 can exist once per version. The session number is
the experimenter's own, given on the command line; alhazen does not count it.

## 2. What each file is for

| File | Written | Holds | Read it when |
| --- | --- | --- | --- |
| `session.json` | before trial 1 | Which experiment and version, task, mode, subject, session, run, rig and params file, the command the session was started with, alhazen, and where the run's other files are (§3). | You want to know what a folder is without opening anything long. |
| `config_snapshot.yaml` | before trial 1 | The fully merged config the session ran — rig, params *as run*, seed, identity, the files each came from — its provenance (the experiment and version, both git trees, versions, the environment's digest) and the `command` it was started with. | You need to reproduce the session, or know a value exactly. |
| `rig.yaml` | before trial 1 | The complete rig the session was started with: the rig file merged over any shared rig it `extends`, every setting written out with the defaults alhazen filled in, and the monitor's registration name. A default the rig refuses written out, because it does nothing under the settings chosen, is left out. Loads as a rig file that gives the same rig. Up to 2.16 this was the rig file byte for byte (now `rig-source.yaml`). Absent when the rig was built in code. | You want every setting the machine had, in one file. |
| `rig-source.yaml` | before trial 1 | The rig file the session was started with, byte for byte. Absent when the rig was built in code, and from runs recorded by 2.16 or earlier (their `rig.yaml` is this file). | You want what a person wrote, comments and all. |
| `rig-merged.yaml` | before trial 1 | For a rig file that `extends` one of alhazen's shared rigs: that file merged over the shared one, only the settings the two files write. `rig.yaml` holds all of it and the defaults too; this is still written so that no file a script looks for disappears outside a major version. Absent for a rig that extends nothing. | Reading a run from 2.16 or earlier, whose `rig.yaml` is only the experiment's half. |
| `params.yaml` | before trial 1 | The params file the session was started with, byte for byte. Absent when the task ran on its params model's defaults. | Same, for the task's parameters. |
| `<base>_trials.csv` | teardown (atomically) | One row per trial that produced a measurement; every row carries `experiment_version`. | Analysing behavior. |
| `<base>_events.csv` | teardown (atomically) | Every event, stamped with the flip that showed it. | Timing, alignment. |
| `<base>_frames.csv` | teardown (atomically) | Every frame interval, and which were dropped. | Display quality. |
| `<base>_presentations.csv` | teardown (atomically) | One row per stimulus item that reached the screen, whatever the trial's outcome. Only for a task that declares presentation events (§9). | Repetition and familiarity analyses. |
| `<base>_journal.jsonl` | throughout: after every trial, and at every reward event | The same trial rows, events and frame intervals as the three tables above, one JSON object per line under a schema-version line, forced onto the disk between trials. On a session with an eye tracker it also holds every frame's gaze input (`gaze` lines: flip time, sample time, whether there was a sample, the position the phases were given and the drift correction in force), which no table exports; see [the eye-tracker page](eye-tracker.md#saccade-latency-from-the-recorded-samples). The tables stay the canonical export; the journal is what they are rebuilt from when a session never reaches its teardown (below). | A session crashed, was killed or lost power. |
| `<base>_data-quality.json` | teardown | Every eye-tracker validation of the session: accuracy in nominal and physical degrees, and precision and data loss per target, with the sample stream they came from. Only when a validation ran. See [the eye-tracker page](eye-tracker.md#validation-and-drift-correction). | Reporting data quality. |
| `<base>_paradigm.csv` | teardown | A scheduler's end-of-session state (an adaptive fit, per-cell counts), when it has one. | Adaptive designs. |
| `session.log` | throughout | The session's structure: start, the experiment and version, devices, every trial, the end. | Something looks wrong. |
| `figures/` | teardown | The live monitor's final state, when the monitor ran: `live_monitor_state.json`, and `live_monitor.html`, the page with that state baked in (before 2.0: `dashboard_state.json`, `dashboard.html`). | Looking back at the session as it was watched. |
| `recording_pointer.yaml` | right after the snapshot, before trial 1 (at build before 2.7) | Where the external recording of this run is, when the rig names a recorder. | Aligning to neural data. |
| `manifest.yaml` | last | A sha256 of every other file, and the experiment version (schema 2). | Checking nothing changed since (`alhazen report`, `verify_manifest`). |

**How big the journal's gaze lines are.** Each frame of a trial on a session
with an eye tracker adds one record of eleven values, written as JSON with the
clock times and positions at full precision. Measured on a synthetic trial
of 60 s (full-precision times, a device sample time and its read time, px positions, a blink every 400 frames, a
drift correction in force; `tests/unit/test_gaze_latency_records.py`):

| Refresh rate | Bytes per frame | MB per hour of trial frames |
| --- | --- | --- |
| 120 Hz | 137 | 59 |
| 240 Hz | 137 | 118 |

An hour here is an hour of frames drawn inside trials; the time between
trials adds nothing. The records are held in memory while a trial's frames
are drawn (one list append a frame, about 4 microseconds measured) and
written in one batch when the trial is over: a 60 s trial at 240 Hz, 14 400
frames and 1.5 MB, took 62 ms to write and force onto the disk on the
development machine. That time is spent between trials, with the trial's
other journal lines. A rig's disk may be slower; the frame loop does not
wait on it either way.

`session.json`, the snapshot, the rig files and the params copy are written
together, before trial 1, **all or none**: the snapshot goes last, and a
failure part-way removes what was already written. So a folder with a
snapshot always has the others the session had, and a folder whose record
could not be written is left as the build left it — not a run, and its
number can be used again.

### The subject registry and initials

`participants.tsv` lists every subject once — `participant_id` (`sub-01`),
the subject's `initials`, and any other columns a lab adds by hand. It sits
at the unversioned root, because a subject spans versions.

`run` and `test` take the subject's **initials** as well as the subject id:
`--initials HD` on the command line (prompted for when omitted, like `--sub`
and `--ses`, and refused when there is no terminal to prompt at), or the
Initials field in the [experiment workspace](workspace.md). They are 1 to 5
letters, recorded uppercase; `simulate`, `demo`, `movie` and `measure` take
them but do not need them. Initials are **recorded, never put in a name**: in
the registry, the snapshot (`config.info.initials`) and `session.json` — no
file or folder name carries them. They are a check on the subject number:

- the first session that gives a subject's initials records them;
- a later session with the same subject id and different initials is
  refused before a run folder, a database row or any file is written:
  `sub-01 is recorded as HD; this session says XY — check the subject
  number`. If the registry is what is wrong, correct its `initials` cell by
  hand;
- a subject registered before 2.0, whose row has no initials, has them
  filled in by the first session that gives them — not refused.

A rehearsal (`test`) checks against the rehearsal root's own registry.

### The copies are the files, not what ran

`rig.yaml` and `params.yaml` are what the session was *started from*, read
when the session was built. What *ran* can differ, and the snapshot is the
authority on what ran:

- `test` and `simulate` turn trial counts down (`reduced:` lines before trial
  1, and in `session.log`);
- a task's params hook (`Task.params_hook`) or a curriculum stage rewrites
  parameters;
- a mode stands devices down (`simulate`) or puts the mouse in for a
  missing tracker (`test`); the snapshot's rig is the one that ran, after
  that, where `rig.yaml` is the rig as its files describe it.

`rig.yaml` is the whole machine in one file. A rig file that builds on
another (`extends:`) is only part of the rig on its own, and any rig file
leaves unsaid every setting it takes alhazen's default for; `rig.yaml` writes
all of them out, readable without whichever alhazen shipped the shared half
or set the defaults. Load it as a rig file (`--rig path/to/rig.yaml`) and it
is the same machine, registered under the same monitor name. The one thing
it leaves out is a default that does nothing under the settings chosen (a
`max_dropped_per_trial` under a frame-QA policy other than `abort_run`): the
rig refuses such a setting written out, and `rig.yaml` has to load. The file
as written, with its comments, is `rig-source.yaml`.

**Runs recorded by 2.16 or earlier** have no `rig-source.yaml`, and their
`rig.yaml` is the rig file byte for byte. For one that extends a shared rig,
`rig-merged.yaml` is the whole rig without the defaults; a run's
`config_snapshot.yaml` (`config.rig`) has every value, in any version.

### A run that never reached its teardown

The three tables are written at teardown, so a session that dies without one
(a killed process, a segfault, a power cut) leaves none of them. It leaves
`<base>_journal.jsonl` instead, and a `session.json` whose `status` is still
`running`. Every trial that finished before the crash is in the journal: its
row, its events and its frame intervals are forced onto the disk before the
next trial starts, and each reward event (`REWARD`, `REWARD_DELIVERED`,
`REWARD_FAILED`, `REWARD_CANCELLED`, the manual ones included) is written as
it is recorded, so the fluid record includes the trial that was in progress.
So are `REWARD_FAULT_LATCHED` and `REWARD_FAULT_RESET`: that rewards were
stopped by a line fault, and that the operator reset it. A recovered
`reward.delivered` is a lower bound (`lower_bound: true`, with the `uncertain`
block beside the total) when a delivery in the journal was uncertain.
What is lost is that trial's row and its other events.

```bash
alhazen recover --run <run directory>
```

or `alhazen.session.recover.recover_run(run_dir)`, rebuilds the three tables
and `reward.delivered` from the journal, ignores a last line the crash cut
short, sets `status` to `recovered` and writes the manifest. A run whose
status is not `running` is refused unless `--force` is given. A run whose
`session.json` has a `journal_error` (the journal could not be written part-way
through, and the teardown wrote the tables from memory) is always refused
while its trials table exists: its tables hold more than its journal. The analysis
reader (`alhazen.analysis.io.session.load_run`) refuses a folder with a
journal and no trials table, and names this command.

A run of a task that declares presentation events also gets its
`<base>_presentations.csv` back, from the `presentations` lines of the
journal, and is then recorded in the exposure ledger if it was real data (§9).

`session.json` `status` is one of `running`, `complete` (the scheduler reached
its finish), `stopped` (an operator quit, or an interrupt: the dashboard's
Stop run or Ctrl+C; `status_reason` says which and where, for example
`stopped from the dashboard during or after trial 12`),
`cancelled` (before the first trial), `failed` and `recovered`, with `started`
and `ended` wall-clock stamps. Cards written before this have no `status`.
An interrupted run was `failed` until this change, with `KeyboardInterrupt`
as its reason; such cards are still read, and a reader that wants every
interrupted run looks for both. A crash is `failed`, and so is a stopped run
whose teardown did not finish.

## 3. `session.json`

A compact identity card, JSON so any language reads it with its standard
library. `schema_version` is the card's own format number (the on-disk
schema versions in [versioning](versioning.md) §3); a reader gates on it.

```json
{
  "schema_version": 1,
  "experiment": {
    "name": "saccade-bias",
    "version": "0.5.0",
    "version_source": "pyproject.toml",
    "git": "v0.5.0-3-gabc1234"
  },
  "task": "saccade-bias",
  "mode": "run",
  "subject": {"id": "01", "initials": "HD", "age": 27, "sex": "female"},
  "experimenter": {"id": "e_3f9a1c2b7d40", "name": "Sam Lee"},
  "session": 1,
  "run": 1,
  "seed": 2718281828,
  "date": "20260928",
  "created": "2026-09-28T14:03:11+00:00",
  "rig": {"name": null, "source": null, "file": "C:/lab/saccade-bias/configs/rig-lab.yaml"},
  "params_file": "C:/lab/saccade-bias/configs/task.yaml",
  "command": ["run.py", "--mode", "run", "--rig", "lab", "--sub", "01", "--ses", "1", "--initials", "HD"],
  "alhazen": {"version": "2.0.0", "git_describe": "not a source checkout"},
  "files": {
    "snapshot": "config_snapshot.yaml",
    "manifest": "manifest.yaml",
    "rig": "rig.yaml",
    "rig_source": "rig-source.yaml",
    "rig_merged": "rig-merged.yaml",
    "params": "params.yaml",
    "trials": "sub-01_ses-001_run-01_20260928_trials.csv",
    "events": "sub-01_ses-001_run-01_20260928_events.csv",
    "frames": "sub-01_ses-001_run-01_20260928_frames.csv",
    "log": "session.log"
  }
}
```

| Field | Meaning |
| --- | --- |
| `experiment.version_source` | Where the version was read: `pyproject.toml`, `installed metadata`, or `given to build_session` (§4). |
| `experiment.git` | `git describe --always --dirty` of the experiment's repository — the snapshot's `experiment_git_sha`. `-dirty` means the commit alone does not reproduce what ran. |
| `mode` | `run`, `test`, `simulate` or `training`; null for a session built with `build_session` directly. |
| `simulated` | The devices the session stood in for and who supplied gaze: `{"devices": ["tracker", "reward"], "gaze": "autopilot"}` (`gaze` is `autopilot`, `mouse`, or null when the tracker was the rig's own). Null when every device was the rig's own. Anything here means the run is a rehearsal, whatever `mode` says ([the six modes](modes.md)). Added in 2.15.0 without a schema bump; a card without the key is older. |
| `subject.initials` | The subject's initials, uppercase; null when the session was not given them (`simulate`, a session started from code). |
| `subject.age`, `subject.sex` | The subject's age in years (a number, at most one decimal) and sex (`female`, `male`, `other` or `prefer_not_to_say`), from `--age` and `--sex` — sent by the [experiment workspace](workspace.md) from a registered subject's record. `null` when not given: "not recorded". Also a line of `session.log`, and the `age`/`sex` columns of `participants.tsv` for a subject this session registers (an existing row is not rewritten, so its age is the age at its first session; `session.json` has each session's). Added after 2.11.0 without a schema bump; a card without the keys is older. |
| `experimenter` | Who ran the session: `--experimenter NAME` and, from the [experiment workspace](workspace.md), `--experimenter-id` (its people-registry record). `null` when nobody said — "not recorded", never a guess; recorded, never in a path. Also a line of `session.log`. Added after 2.10.0 without a schema bump; a card without the key is older. |
| `eyetracker` | What the eye tracker was set to: the rig's settings (`configured`), what the device reported before trial 1 (`reported`) and at teardown (`reported_at_end`, with what `changed`), each setting it cannot report and why, the TRACKPixx3 `species` against the task's `subject_kind`, and `warnings` ([eye tracker](eye-tracker.md), "Tracker settings on record"). Written after the card, before trial 1, and again at teardown. Absent in a run with no eye tracker; added without a schema bump, so a card without it may also be older. |
| `rig.name`, `rig.source` | For a rig chosen by name, the name and where it was found; null for a rig given as a path. |
| `rig.file`, `params_file` | Where the originals were, on the machine that ran the session; null when that layer came from no file. |
| `command` | The command line the session was started with, as a list: the program, then the arguments exactly as the parser received them. A `run.py` inside the experiment's folder is written relative to it (`run.py`); `alhazen run` is written as `alhazen`, `run`, …; a program outside the experiment is kept as it was started. The arguments are never rewritten, so a `--params` path is the one that was passed — for a launch from the [experiment workspace](workspace.md), the edited parameters it saved for that launch. Null for a session built in code (`build_session` directly). The snapshot's top-level `command` holds the same list. Added in 2.1.0; a card without it is older. |
| `presentations` | Only for a task that declares presentation events (§9): the `onset` and `offset` event names, the `image_set` name, `codes` (item id to the integer code the events carry), `checksums` (item id to file checksum, where the task gave one or its image set's manifest has it), `sets` (item id to set name, only for a session of several image sets) and `ledger` (the data root whose exposure ledger the session read, whether it could `read` and would `write` it, and the `reason` when not). Added after 3.22.0 without a schema bump; `files.presentations` names the table. A card without the key is a task that declares none, or older. |
| `files` | Paths relative to the run folder, with forward slashes, so the card still reads right after the folder is moved. A file that was not written (no rig or params file, or a rig that extends nothing and so has no `rig_merged`) is null. `rig_source` was added after 2.16, without a schema bump; an older card has no such key, and its `rig` is the file as written. |

## 4. The experiment's version

**Where it comes from.** The version in the `pyproject.toml` nearest above
the module that defines the task's class — the experiment's own repository
(`alhazen.config.experiment.find_experiment`). It is read from the file, not
from installed package metadata, because an editable install's metadata keeps
the version it was installed with: bump the file and forget to reinstall, and
the metadata would file new data under the old version. A task installed from
a wheel, with no source tree, falls back to its distribution's metadata.

A caller can say it instead: `build_session(experiment_version="0.5.0",
experiment_name="saccade-bias")` (and the same two arguments on
`build_mode_session`) — for a session wired from parts, with no task class to
read one from, or a test. It is recorded as `given to build_session`.

**No version, no session.** A project whose `pyproject.toml` declares no
`[project] version`, a version that cannot name a folder (letters, digits and
`. + _ -` only, as PEP 440 versions are), and a hand-wired session given no
version are all refused with a `ConfigError` that says what to write — before
a window opens or a file is written. A default would file data under a
version nobody declared.

**Where it is recorded.** The folder (`v<version>/`); the snapshot's
provenance (`experiment_name`, `experiment_version`,
`experiment_version_source`); `session.json`; the `experiment_version` column
of every trial row; the manifest; the database (`runs.experiment_version`, and
the front of every `run_id`); an `experiment:` line in `session.log`; and the
run named in a trained subject's transition history
(`v0.5.0/ses-001_run-01`). A file copied out of its folder still says which
protocol produced it.

**When to bump it.** Bump your experiment's version whenever its protocol
changes; data from different versions never mix. The protocol is anything
that changes what a subject sees, does or is paid: stimuli, timing, the trial
structure, the conditions and their counts, the task's logic, the reward
rules. A fix to a comment, the README or the analysis code is not a protocol
change. When in doubt, bump: a version folder with one session in it costs
nothing, and two protocols sharing a folder cost an analysis.

## 5. Reading runs back

Manifest writes and updates replace the file atomically: a failed save
leaves the previous recorded hashes intact rather than a partial manifest.

A reader handed a run folder is unchanged by 2.0: `load_run(run_dir)`,
`alhazen report --run <run folder>` and `verify_manifest` read a run from
before 2.0 and one from after it the same way.

To find the runs under a data root, use `alhazen.data.find_runs`. It reads
both layouts — the 2.0 one under `v<version>/`, and the one before it that
started at `sub-<ID>/` — and says which each run came from:

```python
from alhazen.data import find_runs

for run in find_runs("data"):
    # experiment_version is None for a run recorded before alhazen 2.0.
    print(run.experiment_version, run.subject, run.session, run.run, run.task, run.path)
```

The database finds a run by its numbers (`ExperimentDatabase.find_run`,
`frame_snapshot`). Since the same numbers can exist once per version, a
question that matches runs of more than one version is refused rather than
answered with either: pass `experiment_version=`.

## 6. Migrating to 2.0

**What moved.** New runs are written one level deeper, under
`<data_root>/v<version>/`. Nothing is moved: runs recorded before 2.0 stay
where they are, directly under the data root, and are still read (§5).
`participants.tsv`, `experiment.sqlite3` and training state did not move.

**Initials.** `run` and `test` now need the subject's initials (§2): add
`--initials AB` to scripted commands, or they are prompted for. A
`participants.tsv` from before 2.0 gains an `initials` column the first time a
session gives initials; its existing rows are filled in as their subjects
come back.

**Before the first 2.0 session:**

1. **Give the experiment a version.** Its `pyproject.toml` needs
   `[project] version = "..."`. A project scaffolded with `alhazen new` has
   `0.1.0` already.
2. **Nothing to do for the database.** `experiment.sqlite3` is now schema 3
   (a run's version is part of its identity). The first 2.0 session finds a
   schema 2 file, renames it beside itself to `experiment.schema2.sqlite3`
   (kept, never deleted; a counter is added if that name is taken), says so
   on the console, and starts a new database. It is a mirror — the run
   folders and each subject's `training_state.yaml` are the record — so
   nothing is lost. (2.0.0 refused the old file and asked for this by hand;
   2.0.1 does it.) A database from a *newer* alhazen is still refused,
   untouched.

**Scripts and code that change:**

- A script that finds runs with a glob such as `data/sub-*/ses-*/run-*` finds
  none of the runs recorded since the upgrade. Call
  `alhazen.data.find_runs(data_root)`, which reads both layouts; or glob
  `data/v*/sub-*/ses-*/run-*` for runs from 2.0 on (and keep the old glob for
  the old ones). A script that needs one version's data globs
  `data/v0.5.0/sub-*/...`.
- A script that concatenates trials tables can now select or group by the
  `experiment_version` column rather than by where the file was found.
- An experiment's own run counter (a copy of `next_run` in a `run.py`) counts
  the wrong folder: use `alhazen.modes.session.next_run(data_root, subject,
  session, experiment_version=...)`.
- `build_session` without `task=` needs `experiment_version=`;
  `SessionPaths.create` needs `experiment_version=`; a `SessionRunner` built
  by hand needs `identity=RunIdentity(experiment=...)`;
  `ExperimentDatabase.write_run` needs `experiment_version=`.
- A database `run_id` now starts with the version:
  `v0.5.0/sub-01/ses-001/run-01/task-saccade-bias/20260928`.
- The run manifest is schema 2 (it records `experiment_version`); a schema 1
  manifest from before 2.0 still verifies, and keeps its number when a report
  is saved into its run.
- The live monitor's saved files are renamed: `figures/dashboard_state.json`
  is now `figures/live_monitor_state.json`, and `figures/dashboard.html` is
  `figures/live_monitor.html`. A run from before 2.0 keeps the old names, so a
  script reading the saved state of runs from both sides looks for the new
  name and falls back to the old one. The manifest covers whichever names a
  run has, and nothing in alhazen opens either file by name.

## 7. Migrating to 2.14: shorter file names

**What changed.** A run's data files no longer repeat the task, which the run
folder already names:

| | Run folder | A file in it |
| --- | --- | --- |
| before 2.14 | `run-01_task-saccade-bias/` | `sub-01_ses-001_run-01_task-saccade-bias_20260928_trials.csv` |
| from 2.14 | `run-01_task-saccade-bias/` | `sub-01_ses-001_run-01_20260928_trials.csv` |

The folders did not change, and no existing file is renamed: a run recorded
before 2.14 keeps its names and is still read.

**Why.** Windows refuses a path of 260 characters or more unless an
administrator has switched on long paths, and most machines have not. The
task appeared twice in every path, so an experiment with a long task name ran
out of room:

```mermaid
graph LR
    A["where the data root is<br/>(yours)"] --> B["v0.5.0 / sub-m01 / ses-001"]
    B --> C["run-01_task-NAME<br/>(the task, once)"]
    C --> D["before 2.14:<br/>sub-m01_ses-001_run-01_task-NAME_20261008_trials.csv<br/>(the task, a second time)"]
    C --> E["from 2.14:<br/>sub-m01_ses-001_run-01_20261008_trials.csv"]
```

A file over the limit cannot be opened, and a run's tables are written when
the session ends, so the failure arrived after the subject's work was done.
Taking the task out of the file names gives its length back in every path.

**A run folder that is still too deep is refused before the session starts.**
On a Windows machine without long paths, `SessionPaths.create` works out the
longest path the run can write and raises a `DataError` when it reaches 260
characters. The message gives the path, its length, and how many characters
shorter the data root has to be. Nothing is created. The two ways out are a
shorter data root (or moving the experiment's folder nearer the drive's root)
and switching on long paths (`LongPathsEnabled`), which needs an
administrator.

**Scripts and code that change:**

- A script that finds a run's table by its ending (`*_trials.csv`,
  `*_events.csv`, `*_frames.csv`) needs no change, and reads runs from both
  sides. So does everything in alhazen: `load_run`, the workspace's data
  page, the training history.
- A script that built the file name from its parts, or matched
  `sub-*_task-*_trials.csv`, finds no run recorded since the upgrade. Match
  the ending, or read the names from the run's `session.json` (`files`, §3).
- `alhazen.data.naming.base_name` no longer takes the task:
  `base_name(subject, session, run, date_yyyymmdd)`.
- The task of a run is in its folder's name
  (`alhazen.data.naming.parse_run_task`), in `session.json` and in the trials
  table, as before.

## 8. Sharing data: the pseudonymized export

A data root is written for the lab that recorded it. Folder and file names
carry the subject's id; `session.json` holds initials, age, the experimenter,
dates and where files were on the rig; `session.log` repeats it in prose.
`alhazen export` writes a second tree without them. The data root is only
read.

**The copy is pseudonymized, not anonymous.** The identifiers alhazen knows
are removed or coarsened; it cannot find every one (see "What it does not
do"). Read the copy before it leaves the lab. The export folder is created
for its owner alone (no access for the group or others on Linux and macOS,
and the export checks that), so opening it to others is a step you take.

On Windows there are no file modes and alhazen does not check access lists,
so it cannot say who can read the export or the key. The export refuses
there unless you pass `--accept-unverified-permissions`, having made the
folders of `--out` and of the key private yourself; `export.json` and the
command's output then say the permissions were not checked.

```
alhazen export --data-root data --out share/export
```

or `alhazen.analysis.export.export_deidentified(data_root, out)`.

**What is written.** The same layout as the data root, so `find_runs` and
`load_run` read it:

```
share/export/
├── participants.tsv                  participant_id, age_range, sex
├── export.json                       what was removed, left out and not checked
└── v0.5.0/sub-P001/ses-001/run-01_task-saccade-bias/
    ├── session.json                  cleaned
    ├── config_snapshot.yaml          the rig and the params as run, cleaned
    ├── sub-P001_ses-001_run-01_trials.csv
    ├── sub-P001_ses-001_run-01_events.csv
    ├── sub-P001_ses-001_run-01_frames.csv
    └── manifest.yaml                 new hashes, of the exported files
share/export-key.tsv                  subject -> export id; owner-only, keep it private
```

**The key file** is the one file that undoes the export.

- It is never inside the export or the data root; a `--key` there is refused.
- It is written owner-only (mode 0600 on Linux and macOS) and replaced
  whole, never edited in place. On Windows it gets its folder's
  permissions, unchecked (above).
- A file already at the key's path is read only if it is a key: a regular
  file, not a symbolic link, yours, readable by nobody else, holding only a
  `subject` / `export_id` table whose export ids are ones alhazen hands out
  (`P001` to `P999`, then `P1000` to `P999999`). Anything else is refused
  and left as it is, before anything is created: an export id becomes a
  folder name, so an id of any other shape is not used. A key that others
  can read is refused with the `chmod 600` to run; alhazen does not change
  its permissions for you.
- A later export with the same key keeps each subject's id and adds the new
  subjects.
- Exports that share a key take turns. Each holds a lock from reading the
  key until it has written it (the empty file `.<key name>.lock` beside the
  key, which stays there), so two exports started together neither hand
  out one id twice nor drop each other's new subjects. One that waits more
  than ten minutes gives up without writing.
- The lock is between exports. Another program that writes the key is not
  held off by it. The export looks at the key again just before replacing
  it and refuses if it is not the file it read; a write made in the instant
  between that look and the replacement is not caught. Do not edit the key
  while an export runs.
- A new key is created with a hard link, which fails if a file has appeared
  at its path. On a filesystem without hard links the export refuses; keep
  the key somewhere else.

| In the data root | In the export |
| --- | --- |
| Subject id (`sub-01`, in every path) | An export id (`P001`), handed out in random order. The key file maps one to the other; a later export reads it, so a subject keeps its id. It is never inside the export. |
| Initials, experimenter, the command line | Removed. |
| Age | A range: `20-24` by default (`--age-bin`), `90+` at the top. |
| Dates and times (`date`, `created`, `started`, `ended`, the date in file names) | Removed; a run keeps `duration_s`. Times inside the tables are seconds on the session clock and are kept. |
| File paths, network addresses, `data_root` | Removed from the copied metadata. |
| Table columns named like an identifier (`subject`, `initials`, `name`, `age`, `sex`, `date`, …; `--drop-column` adds more) | Dropped; `export.json` lists them. |
| `session.json` keys this export does not know | Left out and listed, so a key a later alhazen adds is not shared unseen. |
| `session.log`, `rig.yaml`, `rig-source.yaml`, `rig-merged.yaml`, `params.yaml`, `figures/`, `recording_pointer.yaml`, the database, training state | Not exported. The cleaned snapshot holds the rig and the params as run. |
| `<base>_journal.jsonl` (every frame's gaze input) | Only with `--include-journal`, cleaned like the tables. |
| The eye tracker's own recording (`.edf` and the like) | Only with `--include-recordings`, copied as it is: alhazen cannot read inside it, and it can hold its own date and messages. |

`--keep-subject-ids` (animal ids, say) and `--keep-dates` keep those two;
`--subject` exports only the subjects named.

**The check.** After writing, every text file of the export is searched for
each original `sub-<id>`, each experimenter's name and id, and the data
root's path. A hit refuses the export: `--out` is not created, the key is
not written, and the tree is left in the owner-only folder it was written
in, which the message names (`<out>.<random>.partial`). Delete it when you
have looked. A subject's initials found as a word are a warning, since two
capitals also occur innocently. Passing the check does not mean the copy
holds no identifier.

**Nothing already there is deleted or written over.** Each export writes in
a new folder of its own beside `--out` and renames it at the end. An older
`.partial` folder, another export running at the same time, or an `--out`
that something else filled meanwhile are left as they are; in the last case
the finished export stays in its own folder and the message says where.
Every folder and file name made from the data (an export id, a subject id
that is kept, a version, a task) is checked to be one name inside the export
before anything is written.

**What it does not do.** It does not read free text for names (a task's own
string column, an event's payload), and it cannot judge whether the
measurements themselves identify somebody. `export.json` says so (`status`
and `not_checked`). Whoever shares the data reads it first and decides
whether it may be shared.

### The BIDS layout

`--layout bids` writes a minimal [BIDS](https://bids-specification.readthedocs.io)
dataset over the same cleaned folders:

```
share/bids/
├── dataset_description.json · README · participants.tsv · participants.json
├── sub-P001/ses-001/beh/
│   ├── sub-P001_ses-001_task-saccadebias_run-01_beh.tsv      the trials table
│   ├── sub-P001_ses-001_task-saccadebias_run-01_beh.json     every column described; the cleaned session.json
│   ├── sub-P001_ses-001_task-saccadebias_run-01_events.tsv   onset, duration, trial_type, trial_index, payload_json
│   └── sub-P001_ses-001_task-saccadebias_run-01_events.json
└── sourcedata/alhazen/               the pseudonymized export above
```

- **Times are software times.** `onset` and the `t_<event>` columns are
  seconds on the alhazen session clock: the flip's software timestamp for a
  stimulus event, the moment the session recorded it otherwise. The sidecars
  say they are not hardware-measured onsets. `duration` is `n/a`.
- **Labels.** BIDS labels are alphanumeric, so a task `saccade-bias` is
  `task-saccadebias`. When the export holds more than one experiment
  version, each file also carries `acq-v<version>` (run numbers count
  within a version).
- **Not converted:** eye-tracking samples, frame intervals, the data-quality
  summary and the configuration. They stay in `sourcedata/alhazen/`.
- **Yours to add:** `Authors`, `License` and the like in
  `dataset_description.json`, which a repository will ask for.
- No new dependency: the files are TSV and JSON.

**NWB is not written.** An NWB file needs `pynwb` and HDF5, and a mapping of
this lab's neural recordings that no planned publication has yet asked for.
The BIDS layout, or the pseudonymized folders, are the hand-over until one
does.

## 9. Presentations and the exposure ledger

A *presentation* is one stimulus item on screen from one flip (its onset) to
a later flip (its offset), inside a trial. A trial can hold several. A task
that says which of its events mark the two gets a table with one row per
presentation, and the subject's count of every item across sessions. A task
that says nothing gets neither: its run folder, journal and `session.json`
are what they were in 3.22.0.

### Declaring presentations

```python
from alhazen import EventSchema, Task
from alhazen.data.presentations import ItemSet, PresentationEvents

class Faces(Task):
    events = EventSchema(("STIM_ON", "STIM_OFF"))
    presentations = PresentationEvents(onset="STIM_ON", offset="STIM_OFF")

    def item_set(self):
        # The items this session can show. The codes come from here.
        return ItemSet("faces-v1", ("faces/f01", "faces/f02"), checksums={})

    def build_trial(self, setup):
        seen = setup.exposure.count("faces/f01")   # before this session
        novel = setup.exposure.novel(["faces/f01", "faces/f02"])
        ...
```

A phase queues the events with `ctx.emit_on_flip(name, payload)`, so each is
stamped with the flip that showed or removed the item. The onset payload is
`item` (the id, `[A-Za-z0-9_.:/-]+`), `code`, `presentation` (1-based position
in the trial) and `role` (a free string such as `adapter` or `test`); the
offset payload is `presentation`. An offset with no `presentation` closes the
earliest presentation still open.

**Item codes.** `alhazen.data.presentations.assign_item_codes(items)` is the
one function that assigns them: the sorted ids of the declared set, numbered
from 1 (0 means "no item"). `ItemSet.codes` calls it, and the mapping is
saved as `presentations.codes` in `session.json`. A task with no `item_set()`
has the codes its events carried saved instead.

**With image sets.** A task that declares `image_sets()`
([image stimuli](image-stimuli.md)) declares its items with them: its item
set is taken from the sets (`alhazen.stimuli.session_item_set`), with each
item's file checksum from the manifest and the set's name. A session has
one mapping. `item_codes` and `session_item_codes` of `alhazen.stimuli` call
`assign_item_codes`, so `display.image_sets.codes`, `presentations.codes`,
the `code` of the image events and the table's `code` column are the same
numbers. An id that two declared sets share is refused when the session is
built, as is an `item_set()` that lists other ids than the declared image
sets, gives an item another checksum than its manifest, or puts an item in
another set than the image set that holds it. An `item_set()` that agrees
changes nothing: the checksums and set names recorded and used for the
ledger are always the manifests'. A session of several sets has an empty `image_set` and a `sets` key
(item id to set name) in `presentations`, and the ledger files each item
under its own set.

`PresentationEvents` also takes where the subject is asked to look, which
`gaze_max_dev_dva` is measured from: `fixation_dva=(x, y)` in degrees from
the screen centre (the default), or `fixation_fields=("fix_x", "fix_y")`
naming two trial-record fields when it changes from trial to trial.

### `<base>_presentations.csv`

Built by the session from the declared events, the frame log and the
per-frame gaze log; the task does not write it. One row per presentation
that was flipped onto the screen, including those of trials that broke, were
aborted or were recycled. Empty cells mean "not known".

| Column | Meaning |
| --- | --- |
| `trial_index`, `attempt` | The served trial, and how many times its condition had been served, this one included. A re-served condition has attempts 1 and 2 under two trial indices. Join to `_trials.csv` on both. |
| `presentation` | Position within the trial, 1-based. |
| `item`, `code`, `role` | From the onset event's payload. |
| `onset_s`, `offset_s` | Session clock at the two flips. An item still up when the trial ended takes the flip that blanked the screen (the trial's last flip). Empty when no flip removed it: the session stopped mid-trial. |
| `onset_frame`, `offset_frame` | Flips counted from the trial's first (frame 0). |
| `n_frames` | Flips after the onset flip up to and including the offset flip: the frame-log intervals the item was up for. |
| `n_dropped` | Refreshes missed during those intervals, as the frame QA counts them: a flip that came two refreshes late is 2. |
| `gaze_x_dva`, `gaze_y_dva` | Mean position of the valid gaze samples while it was up, in degrees from the screen centre (x right, y up). |
| `gaze_max_dev_dva` | Largest distance of a valid sample from the trial's fixation position. |
| `gaze_n_missing` | Samples while it was up that were not valid. |
| `lag_s`, `lag_presentations` | Time from this item's previous offset in this session to this onset, and the presentations of other items in between. Empty for an item's first presentation; `lag_s` is also empty when the previous offset was never stamped. |
| `n_before_session` | The subject's presentations of the item before this session, from the exposure ledger. Empty when there was no ledger to read. |
| `n_in_session` | Presentations of the item in this session before this one. |
| `trial_outcome`, `trial_completed` | The trial's outcome and whether it counts as completed. |

**Which gaze samples, and what "valid" means.** The session reads one gaze
sample per frame, before drawing it. The samples of a presentation are those
read after its onset flip and before its offset flip (the journal's `gaze`
lines whose flip time is after the onset and at or before the offset). A
sample is valid under the rule the trial engine already uses for
`InputFrame.gaze`: the tracker returned a sample for that frame. A frame
with none (a blink, a lost eye, a tracker that returned nothing) is missing.
Positions are the ones the task's phases were given, drift correction
applied. On a rig with no eye tracker the four gaze columns are empty.

**When it is written.** Rows are made when a trial ends and journalled with
that trial (`presentations` lines in `<base>_journal.jsonl`); the CSV is
written atomically at teardown and listed in `session.json` (`files`) and
the manifest. `alhazen recover` rebuilds it from the journal. As with the
other tables, a trial that was in progress when the process died is lost.

**Rows are held to one item identity.** As each trial is tabled the session
checks its rows, and a row that fails flags the run (next section):

| Session | A row must |
| --- | --- |
| items declared (`item_set()` or `image_sets()`) | name a declared item, with the code `presentations.codes` gives it |
| no items declared | give a valid id and a whole-number code above 0; an item keeps one code through the session and a code one item |
| both | have a whole-number `presentation` above 0, used once in the served trial (`trial_index`, `attempt`, `presentation`) |

Offset events are checked against the presentation they close, in every
trial, whether or not it showed anything:

| An offset event | Closes | Is a fault when |
| --- | --- | --- |
| with `presentation` | the onset of that position in the trial | the position is not a whole number above 0; the trial showed no such presentation; another offset already closed it; it is not after its onset |
| without `presentation` (the older form) | the earliest presentation that began before it and has no offset yet | there is none |
| either, carrying `item` or `code` | | they differ from its onset's |

Two things are not faults. A presentation with no offset event takes the
flip that blanked the screen at the trial's end, as described above. An
offset may be stamped on the same flip as the next presentation's onset:
only an offset on or before its *own* onset is refused. A payload of any
JSON shape is checked without stopping the session; a `presentation` the
table cannot hold (a list, say) is written to the row as its JSON text.

### A flagged run

A task that sends a wrong code, an undeclared item or two presentations in
one position has a bug, and its subject has still been run. The session does
not stop and nothing acquired is dropped or corrected:

- `_events.csv`, `_trials.csv`, `_frames.csv` and the journal are written as
  for any run, with the payloads exactly as the task sent them.
- Each fault is logged as an error when its trial ends and journalled then
  (`presentation_faults` lines), whether or not the trial made a row: an
  offset in a trial that showed nothing is a fault with no row.
- The rows are written as `<base>_presentations_flagged.csv`, same columns,
  each row as its events carried it. There is no `<base>_presentations.csv`.
- `session.json` has `presentations.valid: false`, `n_faults`, `faults` (the
  first 50, as sentences naming the trial, attempt and position) and lists
  the file as `files.presentations_flagged`. A clean run has `valid: true`.
  A declared `presentations.codes` is never altered by what events carried.
- The exposure ledger is not updated, by the session or later:
  `alhazen exposure --record` refuses a flagged run, and checks the rows of
  any table and the run's `_events.csv` against the session's mapping before
  it counts anything, so renaming the file does not get it counted.
- `alhazen recover` takes the journalled faults, checks the journalled rows
  and events the same way (a session can die before it journals what it
  found), writes the flagged file, prints the faults and records nothing in
  the ledger.
- `load_run(...).presentations` and `load_presentations(run_dir)` are empty
  for a flagged run, with a warning, and `RunData.presentations_flagged` is
  true. `load_presentations(run_dir, flagged=True)` reads the rows.
- The pseudonymized export copies the flagged file under its own name; the
  BIDS layout leaves it out.

Which image each flagged row was can often be worked out from the task's
code and `_events.csv`. Alhazen does not do that for you and offers no
command that marks a flagged run valid: the subject's exposure to those
items is then missing from the ledger, and `n_before_session` in later
sessions is low by that much. Keep a note of it with the run.

### Reading the table

`load_run(run_dir).presentations` is a DataFrame (empty for
a run without the file), `load_presentations(run_dir)` returns it alone, and
`RunData.presentations_with_trials()` joins it to the trials table on
`trial_index` and `attempt`. All three are in `alhazen.analysis.io.session`.

### The exposure ledger

What each subject has been shown, across sessions: per subject id (the ids
of `participants.tsv`) and per item, the number of presentations, the total
time on screen, the first and last date, and the sessions that contributed.

**An item is an image, not an id.** Its key is the image set's name, the id
and, where known, the file's checksum (from the image set's manifest, or
from `ItemSet.checksums`). The same id in another set is another item, and
so are other bytes under the same set and id.

```
<data_root>/exposure/
├── exposure.sqlite3            the ledger
├── csv/exposure.csv            totals per subject and item
├── csv/exposure_sessions.csv   one row per session and item
└── backups/                    a copy made before every schema upgrade
```

It sits in the data root beside `participants.tsv`, because a session knows
its data root and not the workspace that holds the people registry. It
follows that registry's conventions: SQLite with the schema version in
`PRAGMA user_version` (now 1), a backup before any upgrade, a refusal to open
a ledger written by a newer alhazen, and CSV copies rewritten after every
change. An alhazen from before the ledger does not read the folder:
`find_runs` only walks `sub-*` and `v*` folders.

| Table | Columns |
| --- | --- |
| `sessions` | `session_id`, `subject`, `date`, `recorded`, `n_presentations` |
| `exposures` | `session_id`, `subject`, `image_set`, `item`, `checksum`, `n_presentations`, `total_s` |

- **What is counted.** The rows of the presentation table: everything that
  reached the screen, interrupted trials included. A presentation with no
  offset counts once and adds no time.
- **Idempotent per session.** The session id is the experiment version,
  subject, session, run, task and date (and the training ladder and stage for
  a training run). A session already in the ledger is not recorded again;
  nothing changes, the CSV copies included.
- **Real data only.** A session writes the ledger only when its mode is
  `run` or `training`, no device was a stand-in and it is not a rehearsal:
  the rule for [real data](modes.md). `simulate`, `demo`, `test`, `movie` and
  rehearsal sessions never write it and never create it. Every session
  reads it, a rehearsal from the real data root beside its own, so a
  development run sees the counts a real session would.
- **Recovery.** `alhazen recover` records the rebuilt table if the run was
  real data. `alhazen exposure --record <run folder>` records any run folder
  later; recording it twice changes nothing.
- **Before the session.** `task.exposure` (from `make_source` on) and
  `setup.exposure` are an `ExposureView` read once before trial 1:
  `count(item)`, `counts()`, `novel(items)`, `familiar(items, at_least=1)`
  and `available` (false when there was no ledger). `count` also fills
  `n_before_session`. Each item is looked up under its own key in this
  session: its set, its id and its checksum.

**What a session counts as seen.** For one of its items, the ledger's rows
with the same set and id fall into three groups:

| Ledger row's checksum | This session's checksum | Is | `count`, `n_before_session` | `novel` |
| --- | --- | --- | --- | --- |
| the same (both known, or both unknown) | | this item | counted | no |
| known, and different | known | another image: `other_versions(item)` | not counted | yes |
| unknown on one side only | | unverified: `unverified(item)` | not counted | no |

Rows of another set are never looked at. The third row is the policy for an
unknown checksum, which is what a task with a hand-written `item_set()` and
no checksums records, and what a session of such a task knows: alhazen
cannot tell whether those presentations were of this image, so it neither
counts them as it (`n_before_session` stays what is certain) nor calls the
item novel. A design that needs to treat them as seen adds
`setup.exposure.unverified(item)` itself. Sessions that all lack checksums
agree with each other and count as before; sessions that all take their
items from image sets always have checksums.

**Totals by id are for reporting.** `ExposureLedger.totals(subject)` (the
CLI and the API below) lists every key on its own row, checksum included.
`ExposureLedger.id_totals(subject, image_set=None)` adds the rows of an id
together across checksums and, with no set, across sets. It answers "how
often was something called this shown" and must not be used to pick novel
or familiar items; no session code calls it.

```bash
alhazen exposure 01 --rig lab              # every item subject 01 has seen
alhazen exposure 01 --set faces-v1 --data-root data
```

The dashboard's Data pages get the same rows from
`GET /api/data/exposure?project=…&root=…&subject=…[&set=…]`
(`WorkspaceData.exposure`). There is no panel for it yet.

### Exports

The pseudonymized export copies the table with the other tables and keeps
`presentations` in `session.json` without its `ledger` entry (a path on the
rig). The ledger itself is not exported: it holds every subject's id. With
`--layout bids` the table is also written as
`…_presentations.tsv` with a `.json` sidecar describing every column, beside
the `beh` and `events` files; BIDS has no suffix for it, so both are listed
in `.bidsignore`.

### Not run on hardware

Everything above was developed and tested without a rig: the display was the
simulated one or a fake, gaze came from a scripted tracker, dropped frames
from a fake clock, and "real data" sessions from a display faked where it
meets the hardware. No monitor, eye tracker or NI-DAQ device was used. What
remains to check on a rig:

1. A real session of a declaring task: `onset_s` and `offset_s` equal the
   flip times of the events in `_events.csv`, and a photodiode agrees with
   them as it does for any other flip-locked event.
2. `n_frames` and `n_dropped` against `_frames.csv` on a display that drops
   frames, at the rig's refresh rate.
3. Gaze columns against the tracker's own recording for a few presentations:
   the mean position, and that blinks are counted as missing.
4. A run killed mid-session (process kill and power cut), then
   `alhazen recover`: the table is rebuilt and the ledger records it once.
5. Two rigs writing to one data root on a network share: the ledger's SQLite
   file takes both sessions.
6. The time teardown takes to write the ledger and its CSV copies after a
   long session with a large item set.
