# The six modes

Every experiment needs the same six ways of being started, and before this
package each one wrote them again. Two of alhazen's own experiments had
independently grown a stimulus viewer, an autopilot, a ruler check, a
hand-edited config for short runs and a movie writer — the same things,
written twice, including the same off-by-one in the run-number counter.

| mode | what it does | needs a task? | writes data? |
|---|---|---|---|
| `measure` | is this rig telling the truth? display, response keys, eye tracker | no | a report |
| `demo` | look at the stimulus, with nothing else running | yes | no |
| `movie` | write the stimulus to movie files, for a demo you can send | yes | movie files |
| `simulate` | the whole session, driven by a simulated subject | yes | to the rehearsal root |
| `test` | the whole session with fewer trials, for a person to sit through once | yes | to the rehearsal root |
| `run` | the experiment | yes | to the rig's data root |

```
alhazen run --mode demo --task kde-vergence --rig mac
alhazen run --mode movie --task kde-vergence --rig lab --out movies
alhazen run --mode measure --rig lab
alhazen run --mode simulate --task kde-vergence --rig lab --headless
alhazen run --mode test --task kde-vergence --rig lab --sub s01 --ses 1 --initials AB
```

`--rig` takes a rig's name — `lab` is the experiment's own
`configs/rig-lab.yaml`, else the lab rig alhazen ships for every experiment
to share — or the path to a rig file, as it always has
(`--rig configs/rig-lab.yaml`). [Rigs](rigs.md) has the lookup order and how
an experiment's rig builds on a shared one. An experiment's own `run.py` takes
the same flags, through the same code — see
[Starting an experiment](#starting-an-experiment).

## Every mode on every rig

A rig file describes a **machine**: its panel, its devices, where its data
goes. It says nothing about what you are about to do on it, because that is
the mode's business. So there is one rig file per machine — `alhazen new`
scaffolds a laptop (`rig-mac.yaml`) and the rig (`rig-lab.yaml`), and alhazen
ships the machines several experiments share ([Rigs](rigs.md)) — and every
mode takes any of them as it stands, with one exception: run mode, the one
mode that records real data, refuses a **development rig** — one whose file
says `real_data: false`, as alhazen's `laptop`, `mac` and `lab-rehearsal` do
— before anything is written, and says which rigs to name instead
([Rigs](rigs.md#5-real-data-only-on-a-rig-meant-for-it)). Every other mode
runs on a development rig as before; that is what one is for.

The framework used to ship a file per *purpose* as well: `rig-sim` for a
headless run, `rig-auto` for a dry run with the live monitor, `rig-mouse` for
playing the task by hand. Each was the machine's file with a device left out
or swapped for a stand-in, which meant the machine's numbers lived in five
places and a change to a rig's tracker had to be made in the one file that
still mentioned it. Worse, `simulate` refused a rig with real hardware,
so the file that described the rig was the one file the rig could not
rehearse on.

Now the mode decides what to do with the machine, one function
(`alhazen.modes.session.rig_for_mode`), and says what it decided before
trial one:

| mode | what it drives | what it substitutes, and says so |
|---|---|---|
| `run` | the rig, exactly as written — and refuses a development rig (`real_data: false`) before anything is written | nothing |
| `test` | the rig, with a person in the chair | on a rig with no tracker, the mouse cursor stands in for gaze; `--mouse` asks for that on a rig whose tracker is off; on a rig with no pump, a task that pays mid-trial gets a simulated one; on a rig whose display is simulated (the shared `lab-rehearsal`) it is refused before anything is written, whatever the tracker and the task: there is no window for a person to sit at. Use `--mode simulate --headless` there, or a rig with a screen; `--mode test --simulate tracker --gaze autopilot` (or `--simulate all`) still runs, because the task's autopilot supplies gaze |
| `simulate` | nothing that acts on or reads a subject | the task's autopilot for the tracker; the pump and the sync lines are logged rather than fired (and a task that pays mid-trial gets a simulated pump on a rig with none); the recorder is marked absent; a live spike stream is dropped; `--headless` takes the window and the browser away too |
| `measure`, `demo`, `movie` | the panel (`movie`: not even that) | nothing |

```mermaid
flowchart LR
    F["one rig file<br/><i>the machine</i>"] --> RFM["rig_for_mode(mode, rig)"]
    RFM --> R["run<br/><i>as written</i>"]
    RFM --> T["test<br/><i>no tracker → the mouse</i>"]
    RFM --> S["simulate<br/><i>tracker → autopilot<br/>pump, sync → logged<br/>--headless → no window</i>"]
    RFM --> O["measure · demo · movie<br/><i>as written</i>"]
```

Two flags override the machine itself, and each belongs to exactly one mode:
`--headless` to `simulate` (CI, ssh: no window opens and the live monitor does
not open a browser) and `--mouse` to `test`. Any other mode refuses them by
name, with the reason — `--headless` on `test` is refused because a person
needs a window, not silently ignored — because an experimenter who typed
`--headless` and got a window would not know which of the two the data came
from.

Two properties keep the one-file-per-machine rule safe. First, `test` and
`simulate` redirect their data to the [rehearsal root](#the-rehearsal-root)
themselves, so no rig file carries a second `data_root` for the purpose and
a rehearsal can never land where the analysis looks for subjects. Second,
the monitor numbers in each file are that machine's own. They decide what a
degree of visual angle is, so they are measured per machine
(`alhazen calibrate ruler` checks them with a tape measure), and a rig file
is never copied between machines with its numbers left as they were.

The scaffolded files ship with starting-point numbers and say so loudly;
`rig-mac.yaml` also carries the Retina notes — device pixels versus points is
worth exactly one 2x error, once.

## Why three of them are one program

```mermaid
flowchart TB
    subgraph trials["runs trials — one code path"]
        direction TB
        R["run<br/><i>as configured<br/>a subject<br/>data_root</i>"]
        T["test<br/><i>reduced<br/>a subject<br/>rehearsal root</i>"]
        S["simulate<br/><i>reduced<br/>the task's autopilot<br/>rehearsal root</i>"]
    end
    R --> BMS[build_mode_session]
    T --> BMS
    S --> BMS
    BMS --> BS["build_session()<br/>the same wiring, always"]
    BS --> RUN[SessionRunner]

    D["demo<br/><i>no trials, no data</i>"] --> RD["run_demo()"]
    MV["movie<br/><i>no window at all</i>"] --> RMV["run_movie()"]
    M["measure<br/><i>no task at all</i>"] --> RM["run_measurements()"]
```

`run`, `test` and `simulate` differ in exactly three things: the trial counts,
who supplies the gaze and the keypresses, and which directory the data lands
in. Everything else — the phases, the stimuli, the scheduler, the recorder,
the config snapshot, the analysis that reads it afterwards — is the same code.

That is not tidiness, it is the whole value of a rehearsal. A test mode that
built its session differently would be a second implementation of the
experiment, and the day it drifted from the first is the day it stopped
rehearsing anything.

`demo`, `movie` and `measure` are separate programs because none of them runs
a trial — and `movie` never even opens a window.

## What the subject reads first

The instruction screen is part of the session, so all three trial modes show
the same one, and it comes from the task: `Task.instructions()` returns the
text, or `None` to declare that there is none (an animal subject). Whoever
starts the session — `alhazen run --task`, the experiment's `run.py`, a
script calling `build_mode_session` — the subject reads the same words.

| mode | the instruction screen |
|---|---|
| `run` | shown; waits for SPACE, and ESC cancels the session before trial one |
| `test` | the same, for the person rehearsing it |
| `simulate` | shown with `AUTOMATED DEMO — starting automatically...` under it, and the session starts two seconds later by itself; with `--headless` there is no window, so the text goes to `session.log` and the session starts at once |

A task that never overrides `instructions()` shows nothing, as before — and in
`run` mode that is said out loud. A WARNING names the method and the two ways
to answer it, and a line before trial one says the same, so a task that
forgot is not mistaken for one that decided:

```
mode: run — the experiment
data: data
instructions: none — MyTask does not declare instructions(), so the subject is shown nothing before trial one
```

Returning `None` is the answer for a task with nothing to show, and silences
it. An experiment's `run.py` may still pass its own wording
(`run_experiment(instructions=...)`); given, it takes precedence for the
sessions that `run.py` starts.

## `test` — the whole experiment, shorter

Sit through the experiment once before a subject does: every phase, every
condition, the block breaks, the instructions, and the analysis afterwards.

**What it reduces.** Every `SchedulerConfig.n_per_condition`, and the trial
counts of any staircase or QUEST+ block. Found by *type*, walking the params
model, not by field name — experiments do not agree on the name. One task
calls it `paradigm`; another declares `saccade_paradigm` and
`pursuit_paradigm` and schedules them into separate blocks. A reduction that
looked for `paradigm` would silently do nothing to the second, and silently
running the full session when you asked for a short one is the worst outcome
available.

**What it does not touch: block structure.** Blocks are part of what a
rehearsal is for — the break is where a subject stops concentrating and where
the experimenter has to do something — they cost almost nothing once each
block holds one trial per cell, and a task may constrain its own block count
in ways this cannot know. One of alhazen's experiments requires the block
count to be a multiple of its motion levels and would refuse a reduced one.

**It announces every number it changes.** Before the first trial:

```
mode: test — the whole session with fewer trials, for a person to sit through once
data: data-rehearsal  (NOT the rig's data root)
experiment: saccade-bias 0.5.0 — filed under v0.5.0/ (version from pyproject.toml)
reduced: saccade_paradigm.n_per_condition: 10 -> 1
reduced: pursuit_paradigm.n_per_condition: 7 -> 1
```

A mode that quietly redesigned the experiment would put numbers in the config
snapshot that are not the numbers that ran, and the snapshot is the record of
what happened. The `experiment:` line says which version folder the run is
filed under and where that number came from — the last moment to notice a
protocol change nobody bumped the version for ([data on disk](data.md) §4).

The reduced params are re-validated through the task's own model, so a
reduction that breaks the experiment's rules fails here, with the model's own
complaint — not halfway into the session it was meant to rehearse.

## Simulating a device: `--simulate` and `--gaze`

Any mode that runs trials (`run`, `test`, `training`) can stand in for the
devices you name, whether or not they are connected:

```bash
# watch a training stage work itself, in a window
python run.py --mode training --stage fixate --simulate all --gaze autopilot

# the same with no window, for CI or ssh
python run.py --mode training --stage fixate --simulate all --gaze autopilot --headless

# play the task yourself: the mouse cursor is your eye, the rest is the rig's
python run.py --task my-task --mode test --simulate tracker --gaze mouse

# the full session on the real rig, but with the pump logged and not fired
python run.py --task my-task --mode run --simulate reward
```

`--simulate` takes names separated by commas, or `all`:

| Name | What stands in | Who supplies it |
| --- | --- | --- |
| `tracker` | the task's autopilot, or the mouse cursor (`--gaze`) | the task (`Task.simulation`); alhazen (mouse) |
| `reward` | deliveries are logged, no valve opens | alhazen |
| `sync` | pulses are logged, no line is driven | alhazen |
| `recording` | the run is marked as having no recording attached | alhazen |
| `spikes` | the task's simulated neurons (`Simulation.spikes`); none if it has none | the task |

`--gaze autopilot` or `--gaze mouse` says who supplies gaze when the tracker
is simulated. It is required then and has no default: the task playing
itself and you playing it are different things to want. With the autopilot
nobody is in the chair, so nobody is asked for a subject or waited for at a
break, and `--headless` is allowed.

Four rules:

1. **Nothing is simulated unless it is named.** A device that fails to
   connect stops the launch, in every mode.
2. **Any stand-in makes the session a rehearsal.** Its data goes to the
   [rehearsal root](#the-rehearsal-root), run mode's refusal of a development
   rig does not apply, and `session.json` records what was simulated
   ([data on disk](data.md)).
3. **The mode keeps its meaning.** `run` and `training` stay full-length;
   `test` stays the reduced session.
4. **A device the rig does not have is left alone.** Naming it is not an
   error; there is nothing to switch off.

`simulate` mode and test mode's `--mouse` are the older ways to say two of
these: `--mode test --simulate all --gaze autopilot`, and
`--mode test --simulate tracker --gaze mouse`. Both still work. Where this is
going — rig measurements with simulated versions, one Simulate panel in the
workspace, and the old spellings retired — is in
[the design note](design/simulate-as-a-choice.md).

## The rehearsal root

`test` and `simulate` write real files in real formats, and so does any
session with a stand-in (`--simulate`). That is the point:
you want to run the analysis over them. It is also exactly why they must not
land where the analysis looks for subjects.

```
data/            <- run
data-rehearsal/  <- test, simulate, and any mode with --simulate
```

A sibling of the rig's `data_root`, not a subdirectory. An analysis walking
`data_root` (`find_runs`, or a glob of `data_root/v*/sub-*`) finds nothing of
a rehearsal either way, but a sibling is also obvious in a file listing, and a
directory nobody can see is a directory somebody eventually analyses by
accident. Inside it the layout is the real root's — `v<version>/sub-...`, its
own `participants.tsv` and database ([data on disk](data.md)).

## `simulate` — nobody in the chair

A gaze-contingent task on a rig with no gaze source ends every trial
`NO_FIXATION`. That is a non-completed outcome, so its condition is re-served,
and no trial of the session is ever completed. Correct for the experiment,
useless as a smoke test. `simulate` substitutes a subject:

```python
from alhazen.modes.simulation import Simulation

class MyTask(Task):
    def simulation(self, seed: int) -> Simulation:
        return Simulation(
            tracker=MyParticipant(seed=seed),
            response=MyHands(seed=seed + 1),   # optional
            task=None,                          # optional — see below
            describe={"seed": seed},
        )
```

**A simulated subject that never completes a trial stops the session.** An
autopilot does the same thing on every trial, so one whose gaze never lands
in the fixation window ends every trial `NO_FIXATION`, and nobody is there to
answer a pause. Wherever the task's autopilot supplies gaze — `simulate`, and
`--gaze autopilot` in the other modes, with a window or `--headless` — 50
trials in a row that were not completed end the session:

```text
Stopped: 50 trials in a row were not completed (50 NO_FIXATION). The simulated
participant never did what the task waits for. Check the gaze that
MyTask.simulation() returns against the fixation window.
```

The message counts each outcome of the streak, and names the fixation window
only when every one of them is about fixation. The session is torn down as
any other: its files are closed, the trials so far stay under the rehearsal
root, `session.json` says `"status": "stopped"` with this sentence as
`status_reason`, `session.log` has it, and the command exits 1, so the
dashboard files the run as failed with the sentence and not as completed.

What counts is what the task's own `max_consecutive_failures` counts: a
completed trial and a `DROPPED_FRAMES` trial end the streak, a `PAUSED` trial
and one a device cut short neither count nor end it. The count is separate
from the task's, whose pause resumes by itself with nobody in the chair. The
50 is a constant (`AUTOPILOT_MAX_CONSECUTIVE_FAILURES` in
`alhazen/session/streaks.py`), not a setting, and a session with a person in
the chair — `run`, `training` and `test` without the autopilot — has no such
limit.

`task` is there because one of alhazen's experiments needs it: its autopilot's
gaze has to know where *this trial's* target is, and target position is drawn
per trial, so a scripted trace cannot do it. Substituting a task subclass that
publishes the current plan is the smallest honest way to connect them.

**The seed is the session's.** `simulation(seed)` receives the seed the
session runs with: the one given with `--seed`, or the one the session drew
when none was given (every run the workspace starts), which the console
prints before trial one and the snapshot records. So two unseeded rehearsals
have different subjects, and `--seed N` repeats the subject as well as the
session. (Before 2.4.0 an unseeded rehearsal handed the subject 0, so every
such rehearsal had the same subject.)

**It drives no hardware.** Nobody is in the chair, so nothing that acts on
a subject or reads one is driven: the rig's tracker stands down for the
autopilot, a `nidaq` pump and sync lines become `simulated` (deliveries and
pulses logged, not fired), a `spikeglx` recorder becomes `simulated` (the run
is marked as having no recording attached) and a live spike stream is
dropped. A task that asks for reward mid-trial (`mid_trial_reward = True`)
is refused by `run` on a rig with no pump at all; `simulate` and `test` stand
a simulated one in, so the rehearsal still builds and every drop is still
requested, queued and recorded. Each substitution is a line in the summary
printed before trial one:

```
mode: simulate — the whole session, driven by a simulated subject
data: data-rehearsal  (NOT the rig's data root)
experiment: saccade-bias 0.5.0 — filed under v0.5.0/ (version from pyproject.toml)
reduced: paradigm.n_per_condition: 10 -> 1
autopilot: seed=1
eyetracker: eyelink stands down — the task's autopilot supplies gaze
reward: nidaq stands down — deliveries are logged, not pumped
sync: nidaq stands down — pulses are logged, not fired
display: none (--headless) — no window opens, and the live monitor does not open a browser
```

The data still lands in the rehearsal root, so an invented subject never
writes a run directory where the analysis looks for real ones. The rig file
is not touched: the substitutions live in the copy handed to
`build_session`, and the config snapshot records that copy — the one that
actually ran.

**A break between blocks resumes by itself.** A simulation has nobody to
press SPACE, but on a real display it still has a keyboard wired, so its rest
screen used to wait for a key the person watching a dry run had no reason to
press. In simulate mode the rest screen says it resumes by itself in 10
seconds, and it does unless a key is pressed first. Resume and quit do what
they say; any other key, at the rig or in the live monitor, means somebody is
there, and the break then waits for them. Fault pauses never time out. With no
keyboard wired at all (`--headless`), the break resumes at once, as before.
The wait is `SIMULATION_REST_RESUME_S` in `modes/session.py`.

A design whose breaks end with a validation of the eye tracker
(`blocks.validate_after_break`) is rehearsed with it: the validation runs
against the autopilot's gaze. When nobody pressed anything, the validation
advances from target to target by itself, and a result that does not pass is
resumed on at once, with a line in the log saying nobody was there to decide
([eye tracker](eye-tracker.md#validation-at-block-breaks)). A simulation
never waits under a heading nobody will read.

### A subject whose eye is never still

Where a simulated subject looks, and when, is the experiment's own model. What
every such model shares is that a real eye never holds still:

```mermaid
flowchart LR
    B["the experiment's subject<br/><i>where it means to look now:<br/>fixation, flight, landing</i>"] --> A((+))
    N["GazeNoise.offset_dva(t)<br/><i>drift + microsaccades<br/>+ tracker noise</i>"] --> A
    A --> G["get_gaze()<br/><i>the sample the session reads</i>"]
```

`alhazen.modes.gaze_noise.GazeNoise` is that part, in degrees: a slow drift
that is pulled back to the point being fixated (a standard deviation of
0.15° per axis by default), about one microsaccade a second (0.3° typical,
aimed roughly back at the point), and the tracker's own noise on every sample
(0.02°). The subject adds the offset to the point it is aiming at, on every
sample:

```python
from alhazen.modes.gaze_noise import GazeNoise

class MyParticipant:
    def __init__(self, seed: int) -> None:
        plan_seed, noise_seed = np.random.SeedSequence(seed).spawn(2)
        self._rng = np.random.default_rng(plan_seed)      # the trial plans
        self._noise = GazeNoise(np.random.default_rng(noise_seed))

    def get_gaze(self) -> GazeSample | None:
        now = self._clock.now()
        aim = self._aim_px(now)                            # the experiment's model
        dx, dy = self._noise.offset_dva(now)
        k = self._screen.px_per_deg
        return GazeSample(gx=aim[0] + dx * k, gy=aim[1] + dy * k, t=now)
```

Give it a generator of its own. How many numbers it draws depends on how many
samples are taken, which depends on the frame timing, so sharing the trial
plans' generator would make one trial's plan depend on how fast the last one
was drawn, and a seeded rehearsal would stop replaying. It is exact at any
frame rate, refuses a clock that runs backwards, and with every size set to 0
it is a still eye. Record `noise.describe()` in `Simulation.describe`, so the
snapshot says how noisy the subject was.

## `demo` — look at the stimulus

The stimulus is the one thing in an experiment that no test can check. A test
can assert that dot *k* is where the formula says; it cannot assert that a
human sees a transparent cylinder, that a percept flips on its own, or that an
illusory strip appears at all.

```python
from alhazen.modes.demo import DemoControl, DemoView

class MyTask(Task):
    def demo_views(self, setup) -> list[DemoView]:
        return [DemoView(name="main", caption="the ambiguous cylinder",
                         draw=lambda elapsed: ..., key="1")]

    def demo_controls(self, setup) -> list[DemoControl]:
        return [DemoControl("t", "show / hide the target", toggle)]
```

`setup` carries the display, the screen, the params and an rng. `draw` is
called once a frame with the seconds since that view was selected, so a still
display ignores it and a moving one uses it.

**The window comes from `PsychoPyDisplay`**, not from a hand-rolled
`visual.Window`. That is the difference between judging the stimulus a session
shows and judging one that resembles it: the backend applies the registered
monitor and the measured gamma, and refuses to open if the framebuffer is not
the size the rig config claims. Both experiments had the hand-rolled version,
and on a Retina Mac — the machine a stimulus is most often judged on — that
meant judging it at half its designed size.

On Windows the backend first declares the process DPI-aware (per-monitor,
falling back to system-wide; a failure is logged as a warning). Without that,
Windows display scaling shrinks the "fullscreen" window: at 150 % a 2560x1440
laptop panel gives an unaware process 1707x960 pixels, which the framebuffer
check then refuses. It also repairs a declaration in pyglet 1.4.11 (PsychoPy's
pin on Windows) that otherwise makes the first text drawn fail with
`ctypes.ArgumentError ... expected LP_c_ubyte instance`.

The viewer keeps `RIGHT`, `SPACE`, `LEFT`, `S`, `ESC` and `Q` for itself and
refuses a binding that would shadow one, because it checks its own keys first
and the on-screen table is the only documentation anybody reads.

**A stimulus that fills the window.** The caption and the key table sit at
fixed fractions of the window, which a large stimulus can run into. A task
whose stimulus does says where it draws, and the viewer keeps off it:

```python
class MyTask(Task):
    def demo_stimulus_extent(self, setup):
        # (left, bottom, right, top), degrees from the window's centre, y up
        return (-13.3, -7.3, 13.3, 7.3)
```

The stimulus is never moved or scaled. The caption keeps its usual place if
two lines of it clear the stimulus there, else it goes just under the
stimulus. The key table stays drawn in its corner if it clears the stimulus;
if it would cover it, it starts hidden behind a one-line `H   show the keys`,
and `H` shows and hides the full table (which then lists `H` too). Whatever
still cannot fit — no room under the stimulus, a stimulus wider than the
window — is printed as a `WARNING:` when the demo opens, not drawn over in
silence. A task that declares nothing keeps the fixed layout, its own use of
`H`, and the reserved keys above. `alhazen.modes.demo.demo_layout` is the
layout itself, for an experiment's tests to check its stimulus against.

## `movie` — a demo you can send

A moving stimulus is the one part of an experiment a figure in a paper cannot
carry, and `demo` only helps the person in the room. Movie mode writes the
conditions to `.mp4` files for everyone else — collaborators, a lab meeting,
reviewers.

```python
from alhazen.modes.movie import MovieClip, MovieSetup

class MyTask(Task):
    def movie_clips(self, setup: MovieSetup) -> list[MovieClip]:
        return [
            MovieClip(
                name="occluder-near",
                label="occluder motion · near",
                frames=lambda: self.trial_frames(setup, "occluder", "near"),
            ),
            # ... one clip per condition worth showing
        ]
```

The task composites the pixels — each clip yields numpy frames, `(h, w)`
luminance or `(h, w, 3)` RGB, in 0..1 floats or uint8, **one frame per screen
flip** — because the pixels are the experiment's own. Everything after the
frames is the mode's: the encoder, `--scale`, `--clip <name>` selection, and
`--sheet`, which tiles every clip into one movie with a caption over each
panel, all running on one clock.

Use `setup.background_color` when filling the undrawn parts of a frame.
It is the task's window colour in PsychoPy RGB (−1 to 1). To get RGB
levels from 0 to 1, use `(channel + 1) / 2` for each channel. Movie mode
doesn't change the pixels your task provides.

**What a movie is, exactly.** Every frame is built by the experiment's own
geometry on the screen of the rig `--rig` names, at that rig's resolution,
pixels-per-degree and refresh rate — the stream's length in frames divided by
the refresh rate *is* the clip's duration. Cut movies against the lab rig's
config, not a laptop's: the movie previews the rig, and the rig is where the
sizes are true.

**What it is not.** It does not open a window and does not capture one, so it
can say nothing about frame timing, tearing, or what a monitor actually
emitted — that is `measure`'s job, and the frame-QA log's during a session.
And it is not the renderer's own output: whether the stimulus *looks right*
on a real display is `demo`'s question.

Frames outside 0..1 are refused by name rather than clipped: clipped quietly,
a compositing bug ships in a movie that looks merely "a bit off", which is
the worst possible place to discover a rendering error.

The encoder is an extra (`pip install "alhazen-vision[movie]"`), because
imageio-ffmpeg ships an ffmpeg binary a rig that never writes a movie should
not have to install. The mode says so, naming that command, if it is missing.

## `measure` — is the rig telling the truth?

Three rig properties sit under every number an experiment produces, and all
three can be wrong without anything complaining:

- **the display** — a degree comes from `width_px / width_cm`, and durations
  are counted in frames of `refresh_rate_hz`;
- **the response keys** — a reaction time is a flip-to-key interval, and the
  input path adds delay and jitter to it;
- **the eye tracker** — a gaze-contingent trial asks whether the subject is
  inside a window, and a tracker 1.5° out answers a different question from
  the one the design asked.

It reports rather than passes judgement on numbers alhazen invented: what was
measured, what the config claims, and where they disagree. The exit code is
non-zero on a disagreement, so it can gate a pre-session script.

`--skip` takes any of `display`, `geometry`, `keys`, `tracker`, and is
validated against that list — an experimenter who thinks they skipped the
tracker and did not will sit through it wondering why.

The tracker measurement **calibrates first**, through the same `calibrate()`
a session runs, and the report names the calibration it measured against. An
accuracy is the error *of a calibration*: uncalibrated gaze compared with
target positions measures nothing, and on a TRACKPixx3 with no calibration it
is NaN against a number. A calibration that is aborted, or that the device
reports as failed, ends the measurement with that as its verdict rather than
reporting an accuracy it did not measure. When a target's press finds no gaze
position, the prompt says why in the tracker's own words where it can — on a
TRACKPixx3, whether the device has no calibration or the camera has no eye.

The run ends with the **ruler**: the same 10-degree bar `alhazen calibrate
ruler` draws, on the window everything else was measured through, with the
centimetres to expect between its ticks printed and carried in the report as
`display ruler`. The geometry measurement earlier in the run computes that
number; this is the bar to hold a tape against. `--skip ruler` leaves it out,
since it is the one measurement that needs a person holding something.

Reports are written beside the **rig config**, timestamped and never
overwritten. They describe the machine, they outlive the data, and a rig that
has drifted is only visible by comparing two of them.

!!! note "What the key-latency number is, and is not"
    Flip-to-key contains the panel's latency, the person's reaction time and
    the input hardware, and nothing separates them without hardware alhazen
    does not have. So it reports two things and says what each one is: the
    **poll lag**, which is alhazen's own contribution and has no human in it,
    and the **flip-to-key distribution**, which is dominated by the person.
    Where a photodiode is configured the marker flips the patch too, so a
    simultaneous recording holds the ground truth for the display half.

## `training` — one stage of a monkey's training ladder

A monkey is shaped toward the experiment through a ladder of smaller tasks,
each paid on its own success. An experiment ships each ladder as a YAML file
and registers it in run.py beside `PARAMETERS`:

```python
LADDERS = {"Pursuit (monkey)": HERE / "configs" / "training-pursuit.yaml"}
...
run_experiment(tasks=TASKS, ladders=LADDERS, default_rig="laptop", argv=argv)
```

```
python run.py --mode training --stage saccade --rig lab --sub m01 --ses 4 --initials MK
python run.py --mode simulate --stage saccade --headless     # rehearse the stage
```

Training mode runs the stage the operator names, on the rig exactly as run
mode drives it (a development rig is refused), at full length. The stage
names its task (so `--task` may be left out) and its params (so `--params`
is refused): its file, its overrides, and a reward policy that pays the
stage's success outcome and nothing else, plus the device-fault reward. A
stage whose params are not a monkey's is refused. The session is filed under
`<data_root>-training/<ladder>/<stage>/` — never the experiment's data root —
and session.json says `mode: training` and which stage (`training`); every
row carries `training_ladder` and `training_stage`. Test and simulate take
`--stage` to rehearse a stage, reduced, under
`<data_root>-training-rehearsal/<ladder>/<stage>/`.

Moving up a rung is the operator's decision. A stage may declare a
criterion; the workspace shows what it says about the subject's latest
trials at that stage as a recommendation and never acts on it. The design,
and what a ladder file holds, is docs/design/training-mode.md.

## Test versus pilot, and using the two together

These get confused because they can come out the same length by accident,
from opposite directions. They are different things.

**`--mode test` is a rehearsal.** It runs the whole experiment — every phase,
every condition, the block breaks, the instructions — with the trial counts
turned down, a person in the chair, and three things that make it safe to run
as often as you like: its data goes to a sibling of the rig's `data_root`
named `<data_root>-rehearsal`, where no analysis will find it; real hardware
the mode cannot use is stood down and said so before trial one; and on a
machine with no tracker, `--mouse` puts the cursor in for gaze. What it
reduces is exactly two things (`modes/rehearsal.py` `shrink_params`): every
scheduler's `n_per_condition`, to 1 by default, and an adaptive block's trial
and reversal counts.

**A pilot is a real run with a shorter config.** `python run.py --params
configs/task-pilot.yaml` writes to the real `data_root`, drives the rig as
written, and reduces nothing — the pilot config *is* the design, at the size
the pilot needs.

**The reduction is per block, not per session.** This is the part that
surprises people. `shrink_params` deliberately leaves block structure alone:
a design with six blocks still runs six blocks in test mode, each holding
one trial per cell. Blocks are part of what a rehearsal is for — the break is
where a subject stops concentrating and where the experimenter has to do
something — they cost almost nothing at one trial per cell, and a task may
constrain its own block count in ways the framework cannot know (one
experiment requires it to be a multiple of its motion levels, and would refuse
a reduced one). So a default config with 6 blocks × 24 cells rehearses at 144
trials, and a reader who does not know the rule reads that as a bug.

**The two compose.** `--mode test --params configs/task-pilot.yaml` is the
actual short rehearsal: the pilot's block structure with one trial per cell,
to the rehearsal root, with the rehearsal's substitutions. For the experiment
above that is 72 trials. Use it to sit through the pilot once before the
subject does; use the pilot config alone, in the default mode, for the pilot
itself.

`describe()` prints every number test mode changed before trial one, and the
same lines go into the run's `session.log`, so a rehearsal never quietly
redesigns the experiment: the snapshot records the numbers that ran.

## Starting an experiment

An experiment package ships a `run.py` so it can be started without installing
anything. It needs to say which task, and which rig to start on when the
command line names none:

```python
from alhazen.cli.modes import run_experiment

raise SystemExit(
    run_experiment(
        task_class=MyTask,
        default_rig="laptop",
        argv=sys.argv[1:],
    )
)
```

`default_rig` takes what `--rig` takes. A name is looked up in the experiment
the task belongs to — `"laptop"` is its own `configs/rig-laptop.yaml`, else
alhazen's shared laptop — wherever the command is typed, so
`python ~/exp/run.py` from another folder starts on the same rig. `"laptop"`
is what the run.py `alhazen new` writes passes, and what the lab's
experiments pass. A path works too, written as
`HERE / "configs" / "rig-mac.yaml"` (with `HERE = Path(__file__).parent`) for
the same reason. The shared laptop is a development rig, so a run-mode
command that names no `--rig` is refused before anything is written, its
first remedy line saying that no `--rig` was given
([Rigs](rigs.md#5-real-data-only-on-a-rig-meant-for-it)).

**Every session names its task**, with `--task`, even when the experiment has
only the one: `python run.py --task my-task --mode demo`. With `task_class=`
the flag's only choice is the task's `name`. It is required in every mode but
measure, which checks the machine and runs no task, and training, where the
`--stage` names the task. A command that leaves it out is refused as a usage
error (exit status 2), before anything loads, naming the `--task` to pass:

> run.py (my-task): error: every session names its task; pass --task my-task
> (alhazen 3.0 no longer runs a default task when --task is left out)

From 2.5 to 2.x such a command still ran the task it always ran, with a
`FutureWarning`; 3.0 removed that ([versioning](versioning.md) §4).

An experiment that ships several tasks declares them once, as a table, and
alhazen owns the `--task` flag — its choices are the table's keys, and the
chosen task's params file stands in for `--params`:

```python
TASKS = {
    "rf-map-v4": (V4RFMapTask, HERE / "configs" / "task.yaml"),
    "rf-map-mt": (MTRFMapTask, HERE / "configs" / "task.yaml"),
}

raise SystemExit(
    run_experiment(
        tasks=TASKS,
        default_rig="laptop",
        argv=sys.argv[1:],
    )
)
```

A command without `--task` is refused, listing the declared tasks to choose
from. `default_task=` — which named the task such a command ran — was
deprecated in 2.5 and removed in 3.0: a run.py that still passes it is
refused with a `TypeError` saying to delete it and name the task with
`--task`. (The workspace still reads it out of the run.py of a project
pinned to alhazen 2.x, whose own alhazen accepts it, to choose which task
its Task parameters menu opens on.)

Name each params file as `HERE / "configs" / "task.yaml"` (with
`HERE = Path(__file__).parent`), like a `default_rig` path: a bare string is resolved
against the directory the command is typed in, so `python ~/exp/run.py` from
elsewhere would not find it. Write the table as a module-level dict literal:
the experiment workspace
([workspace](workspace.md)) reads it out of `run.py` to know which tasks
there are. Beside it, a module-level `PARAMETERS = {"Label": ("task",
HERE / "configs" / "task-x.yaml"), ...}` names the workspace's Task
parameters menu, each entry pairing a parameter file with the task it runs
([workspace](workspace.md#configure-and-run)); `run_experiment` does not
read it. Exactly one of `task_class=` and `tasks=` is given.

Everything else the session needs from the experiment is declared on the
task, because an installed package's entry point hands `alhazen run --task`
the task class and nothing else — so what is declared there reaches both
entry points, and `alhazen run --task my-task` and `python run.py` start the
same session:

```python
REPO = Path(__file__).resolve().parents[2]   # src/<package>/task.py -> the repository


class MyTask(Task):
    @classmethod
    def default_params(cls):
        # The params file when no --params is given, in every mode.
        return REPO / "configs" / "task.yaml"

    def instructions(self) -> str | None:
        # What the subject reads before trial one; None for an animal.
        return (REPO / "instructions.md").read_text(encoding="utf-8")
```

**The params file.** Without `--params`, a session loads the file the task
declares; `--params` names another (a pilot's, say). A declared file that is
not there stops the session with `INVALID`, naming it — the params model's
defaults are never run in its place, because they are not the experiment.
A task that declares no file runs its model's defaults, as before, and the
line printed before trial one says so:

```
params: the defaults of MyParams — no --params given, and MyTask declares no default_params()
```

`REPO` found from `__file__` reaches the repository's `configs/` only while
the package is installed editable (`pip install -e .`); a regular install
carries no `configs/`, and the session says so by name rather than guessing.

**The wording.** See [What the subject reads first](#what-the-subject-reads-first).
The display joins hard-wrapped lines into paragraphs itself (`show_message`
reflows by default), so the file can stay wrapped at 80 columns and needs no
joining of its own. An indented line or a list item keeps its break.

**A `run.py` written before tasks could say either still works.**
`run_experiment` still takes `default_params=`, `instructions=` and
`params_hook=`, and **each one, when given, takes precedence over the task's
own** for the sessions that `run.py` starts (`--params` still wins over
`default_params=`). `alhazen run` keeps using the task's.

The flags are shared with `alhazen run` through the same code, because two
entry points that drifted apart would mean a flag behaving one way at the rig
and another way in a script.

### Parameters derived from the invocation

`Task.make_source(params, rng)` receives the task's params and the
scheduler's generator, and nothing else. That is right for almost every
design, and wrong for one shape: a scheduler that has to know **which
subject and which session it is**, because it carries state across
sessions. An adaptive search that pools every block an animal has ever run
is the general case, and it has no route from the command line to its own
code — the dispatch loads the params from YAML and constructs the task with
nothing in between.

`Task.params_hook` is that route, and the only one:

```python
class MySearchTask(Task):
    @classmethod
    def params_hook(cls, params, args):
        root = Path(load_rig(args.rig).data_root)
        # A rehearsal's data goes to the rehearsal root, and state derived
        # from the data root must follow it: a simulated subject writing into
        # a real animal's search would be indistinguishable from real work.
        if not Mode(args.mode).writes_real_data:
            root = rehearsal_root(root)
        return params.model_copy(update={
            "state_dir": root / f"sub-{args.sub}" / "my-search",
            "session": args.ses,
        })
```

It runs once, between the load and the task's construction, for `alhazen run
--task` and `run.py` alike, and whatever it returns is re-validated through
the task's own params model — so a hook that returns something the task
cannot express fails with the config still on screen rather than mid-session.
For `run`, `test` and `simulate`, `args.sub` and `args.ses` are settled before
it runs — from the flags, from the prompt, or simulate's own `sim` and `1` —
so what the hook files state under is what the session records. `demo` and
`movie` have nobody in the chair and pass them as given.

A hook that refuses a file should name it with
`alhazen.task.params_source(args)` rather than `args.params`. From a shell
the two agree (the file as given). The experiment workspace runs a copy of
the file chosen in its Task parameters menu, so `args.params` names the
copy, and passes the original as `--params-source`, which the helper
returns. An experiment that must also run on an alhazen without the helper
imports it in a `try` and falls back to `args.params`:

```python
try:
    from alhazen.task import params_source
except ImportError:  # an alhazen from before it
    def params_source(args):
        return getattr(args, "params", None)
```

`run_experiment(params_hook=...)` still works: given, it **replaces** the
task's hook for the sessions that `run.py` starts — the two are not chained,
so a `run.py` written before tasks could declare a hook keeps doing exactly
what it did. It is also where a flag of the experiment's own can reach the
hook, since `alhazen run` accepts only its own flags.

Do this in the hook rather than in `run.py` itself. A `run.py` that parsed
`argv`, loaded the params and called `build_session` directly would be a
second copy of the mode dispatch, which is the thing `run_experiment` exists
to prevent — and `alhazen run` would never see it.
