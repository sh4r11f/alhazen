# Getting started

From nothing to a running session. No rig, no eye tracker, and no renderer
needed — everything here works on a laptop.

## Install

```bash
pip install alhazen-vision
```

That is everything needed to build an experiment, run complete simulated
sessions, analyse what they produce, and open a real window: PsychoPy, the
renderer, is a core dependency since 3.8.15, so every demo, run and rig
measurement finds it. It installs on Python 3.10 to 3.12 (3.10 to 3.11 on
Windows, where PsychoPy needs pyWinhook); on a newer Python alhazen installs
without it and can only simulate. (`alhazen-vision[psychopy]` still works and
adds nothing.) NI-DAQ support is installed separately:

```bash
pip install "alhazen-vision[nidaq]"      # reward and TTL sync hardware (Windows rigs)
```

Neither eye tracker's SDK is on PyPI. `pylink` ships with SR Research's
EyeLink Developer's Kit — and the PyPI package of that name is something else
entirely. `pypixxlib` ships with VPixx's Software Tools installer, which puts
it on no Python path: it leaves a source archive on the rig, and that archive
is what goes into your environment —

```bash
pip install "C:\Program Files\VPixx Technologies\Software Tools\pypixxlib\pypixxlib-1.9.2.tar.gz"
```

— with whatever version your Software Tools shipped (it depends only on
numpy and pypng). alhazen will tell you which SDK is missing, and where it
comes from, if you try to use a tracker, a DATAPixx3 reward gate or DATAPixx3
sync lines without it: the message names the exact file and the environment.

**In a uv project** (a `.venv` built from a `uv.lock`, like the experiments
that pin alhazen from a tag) that `pip` is the wrong one: the `.venv` has no
pip of its own, so a bare `pip` installs into whichever other environment is
first on PATH. Install with uv instead, from the project folder, naming
`.venv` so that an activated conda environment cannot take it instead:

```bash
uv pip install --python .venv "C:\Program Files\VPixx Technologies\Software Tools\pypixxlib\pypixxlib-1.9.2.tar.gz"
```

The SDK is not in `uv.lock` (it cannot be: the archive exists only on
machines with Software Tools), so a plain `uv sync` removes it again. Sync
with `uv sync --inexact`, or run the install again after each sync. `uv run`
leaves it alone. The dashboard does this itself for the experiment copies it
downloads: on a machine with Software Tools it installs pypixxlib into each
copy's environment after building it.

## Scaffold an experiment

```bash
alhazen new saccade_bias
cd saccade_bias
pip install -e ".[dev]"
```

You now have a working experiment package:

```
saccade_bias/
├── src/saccade_bias/task.py   the experiment: params, events, outcomes, one trial, the instructions
├── configs/task.yaml          the task's parameters (the file task.py names)
├── configs/rig-mac.yaml       a development laptop: a window, no devices (read its Retina notes)
├── configs/rig-lab.yaml       the rig: fill in your monitor, uncomment your devices
├── tests/test_task.py         tests on a fake clock, no display needed
└── run.py                     starts any of the six modes, on either rig, without installing
```

One rig file per machine — not per purpose — because a rig file describes
the machine and the mode decides what to do with it: every mode runs on
both files, substituting for what the machine lacks and saying so
([the modes page](modes.md#every-mode-on-every-rig) explains). The monitor
numbers in each file decide what a degree of visual angle is, which is why
there is one per machine and never one shared between them.

A `run.py` command with no `--rig` starts on the rig named `laptop`: the
experiment's own `configs/rig-laptop.yaml` once you add one, else alhazen's
shared laptop — the lab's development laptop, with that machine's screen
measurements ([Rigs](rigs.md) has the shared rigs, and how a file of your own
can extend one and change only what differs). On your own laptop, add that
file, or name a rig: `--rig mac` is the scaffolded Mac file. Both are
development rigs: every mode runs on them except run mode, the real session,
which refuses them before anything is written — a real session names the rig
the subject sits at, `--rig lab` ([Rigs](rigs.md#5-real-data-only-on-a-rig-meant-for-it)).

## Run its tests

```bash
pytest
```

Five tests, on a fake clock with scripted gaze: the trial completes when the
subject looks at the point, times out when they never do, and — the one worth
reading — treats a blink during the hold as a break rather than as continued
fixation. The last two check that the params file the task names is there and
loads, and that the task tells its subject what to do.

## Run a session

```bash
python run.py --task saccade-bias --mode simulate --rig lab --headless --sub s01 --ses 1
```

That is a complete session, on the rig's own config, with nobody in the
chair and no window open — `simulate` stands the rig's devices down and
`--headless` takes the panel away, so it runs on a laptop with nothing
attached. `--task saccade-bias` names the task, though the package has only
the one: every session names its task, and since alhazen 3.0 a command
without it is refused. Look at what it wrote:

```
data-rehearsal/v0.1.0/sub-s01/ses-001/run-01_task-saccade-bias/
├── session.json               what this run is: experiment, version, subject, rig
├── config_snapshot.yaml       exactly what ran: config, seed, versions, git SHA
├── rig.yaml  params.yaml      the files the session was started from, as they were
├── sub-s01_..._trials.csv     one row per trial that produced a measurement
├── sub-s01_..._events.csv     every event, timestamped by the flip that showed it
├── sub-s01_..._frames.csv     every frame interval, and which were dropped
├── session.log
└── manifest.yaml              a hash of every file above
```

`v0.1.0` is your experiment's version, the `version` in its `pyproject.toml`.
Every run is filed under the version that recorded it, so data from two
versions of the protocol never mix: bump it whenever the protocol changes
([data on disk](data.md) says what counts, and what each file is for).

The snapshot is the important one. It is written *before the first trial*, so
a session that crashes still documents what it was trying to do, and every
later analysis reads the rig's configuration out of it rather than being told.

It landed under `data-rehearsal/`, not `data/`: a simulated subject writes
real files in real formats, which is exactly why it must not land where the
analysis looks for real ones. A real session (`--mode run`, the default)
writes the same layout under `data/`.

## Read the run back

```bash
alhazen report --run data-rehearsal/v0.1.0/sub-s01/ses-001/run-01_task-saccade-bias
```

Trial counts by outcome, frame-drop statistics, and a manifest check. Exits
non-zero if anything is wrong, so it can gate a pipeline.

## Change the experiment

Open `src/saccade_bias/task.py`. Four things to try:

1. **Change a duration.** `configs/task.yaml`'s `hold_duration: {ms: 500}`
   can also be `{frames: 30}` — frame-denominated durations are exact, and
   both resolve once against the display's *measured* refresh rate.
2. **Add a phase.** Compose the reusable phases in `alhazen.task.phases`;
   the trial is just a list ([API reference](reference.md#writing-a-task)).
3. **Change the scheduling.** `paradigm: {kind: staircase, ...}` in the task
   config turns the same trials into an adaptive staircase, with no code
   change.
4. **Change what the subject reads.** `instructions()` returns the text shown
   before trial one — in every mode that runs trials, however the session was
   started. Return `None` for a task whose subject reads nothing (an animal);
   leave the method out and a real session warns that it was never said.

## When you get to the rig

```bash
alhazen monitor register --rig lab      # tell PsychoPy about the panel
alhazen calibrate ruler --rig lab       # is the geometry right?
alhazen check-rig --rig lab --pulse     # is everything wired?
alhazen run --task saccade-bias --rig lab --sub s01 --ses 1 --initials AB
```

Type these from the experiment's folder: `lab` is its `configs/rig-lab.yaml`,
because a rig name is looked up in the experiment's `configs/` before among
the rigs alhazen ships for every experiment to share, and a path to the file
works as well ([Rigs](rigs.md)).

`alhazen run --task` starts the same session `run.py` does. With no
`--params` it loads `configs/task.yaml`, because the task names that file
(`default_params()` in `task.py`), and it shows the subject the task's
`instructions()` before trial one; the line printed before the first trial
says which params file is running. The task finds `configs/` from its own
file, so keep the package installed editable (`pip install -e .`): a session
that cannot find the file stops and names it rather than running the params
model's defaults instead.

`monitor register` writes the rig's monitor into PsychoPy's own monitor
database — the one Monitor Center edits, under `~/.psychopy3/monitors` — using
the name in `monitor.name`. Do it once per rig, and again whenever you change
the geometry or measure a new gamma. From then on the panel is visible to
every PsychoPy tool on that machine, sessions inherit whatever calibration is
stored on it, and `check-rig` tells you if the config and the registration
have drifted apart. `monitor list` shows what PsychoPy knows; `monitor show
--rig <yaml>` compares one rig against it and exits non-zero if they disagree.

A machine driving two panels needs two names: rigs left on the default share
one registration and overwrite each other.

`calibrate ruler` opens the rig's own display and draws a bar of the size you
asked for, with ticks at each end and the length it *should* measure printed
underneath. Hold a tape against it; press any key to close. If the tape
disagrees, `monitor.width_cm` or `monitor.distance_cm` is wrong, and every
stimulus size on that rig is scaled by the same error until you fix it. On a
simulated display there is nothing to measure, so it prints the report and
returns.

`calibrate gamma --rig <yaml> --measurements <csv>` fits the panel's luminance
response and writes it to `<rig>_gamma.yaml`, beside the config it belongs to.
Every session built from that config applies it when the display opens.

`check-rig` constructs the same device objects a session would, so a clean
check actually predicts a working session. `--pulse` fires one reward pulse
and one pulse per sync line, so you can hear the pump and see the lines on a
scope before an animal is in the chair. See
[docs/pre-session-checkout.md](pre-session-checkout.md) for what each line of
its output means and what to physically verify against it.
