# How to extend alhazen

Each of these is a seam the framework was built around: something an
experiment will need that the core deliberately does not decide.

## Set experimenter command keys

The rig YAML can override the experimenter's keyboard shortcuts. For example,
this leaves all plain letters free for the subject:

```yaml
command_keys:
  skip_trial: ctrl+s
  pause: ctrl+p
  calibrate: ctrl+c
  quit: ctrl+q
  manual_reward: ctrl+r
  promote_stage: [ctrl+u, ctrl+bracketright]
  demote_stage: ctrl+d
  hold_stage: ctrl+h
```

Leave out `command_keys` to keep the usual shortcuts. If you set it, list
each command and give it a key, a list of keys, or `null` to remove its
shortcut. Quit must have a key. Shortcuts cannot belong to two commands.
`ctrl`, `alt` and `shift` can be combined; case and modifier order do not
matter. The pause menu and live monitor show the rig's bindings. Removing a
shortcut does not remove the corresponding live monitor button.

Use the default `event` response backend to share a letter between a plain
response and a modified command. The timestamped `ptb` backend reads a
separate queue without modifiers, so use different base keys for responses
and experimenter shortcuts with that backend.

## Add a stimulus

Implement `update(dt)` and `draw()`. Convert degrees to pixels **once**, at
construction, through `Screen`, and import the renderer lazily so importing
your module stays safe on a machine with no display.

```python
class Bar:
    def __init__(self, display, screen, length_dva, pos_dva):
        from psychopy import visual          # inside __init__, never at module top
        self._stim = visual.Rect(
            display.window,
            units="pix",
            width=screen.size2px(length_dva),     # a full width: size2px
            height=screen.size2px(0.1),
            pos=tuple(screen.deg2px(value) for value in pos_dva),  # a coordinate: deg2px
        )

    def update(self, dt): ...                # advance any time-varying state
    def draw(self): self._stim.draw()
```

Give it a simulated twin through a factory, so the same task code runs
headless:

```python
from alhazen.stimuli import NullStimulus


def make_bar(display, screen, length_dva, pos_dva):
    if display.kind == "simulated":
        return NullStimulus("bar")           # records draw counts; draws nothing
    return Bar(display, screen, length_dva, pos_dva)
```

## Preview an experiment's stimuli

Declare every stimulus the experiment shows once, for all its tasks, by
naming the function that draws them in its `pyproject.toml`:

```toml
[tool.alhazen]
stimuli = "my_experiment.stimulus_set:stimulus_images"
```

The function takes the rig's `Screen` and returns one `StimulusImage` per
stimulus: its name, which becomes the file's name; the picture at the rig's
pixel scale, `(height, width)` luminance or `(height, width, 3)` RGB, as
floats in [0, 1] or uint8; and a one-line caption saying what to look for.

```python
import numpy as np

from alhazen.stimuli import StimulusImage


def stimulus_images(screen):
    size = int(round(screen.size2px(2.0)))
    return [
        StimulusImage("square-grey", np.full((size, size), 0.5), "a grey square, 2 deg across"),
        StimulusImage("square-white", np.ones((size, size)), "the same square at full white"),
    ]
```

Then draw them all, in the experiment's folder:

```bash
alhazen preview --rig lab --out docs/stimulus-check
```

That writes one PNG per stimulus and an index, `README.md`, listing them
with their sizes and captions, at the scale of the rig named. It takes no
task and no parameter file: the stimuli are the experiment's, and a shorter
configuration runs fewer of them, not different ones. The workspace's
**Preview images** runs the same command
([Experiment workspace](workspace.md)).

Each stimulus is declared once. The command refuses the same picture under
two names, two names one filesystem would take for one file, and an output
folder that holds an image the declaration no longer has, so the folder
always shows exactly the declared set. Everything is drawn and checked
before anything is written.

A test worth keeping beside the declaration: draw every condition each of
the experiment's parameter files can run, and check that each one is among
`alhazen.stimuli.preview.declared_stimuli(root, screen)`. That is what makes
the set the experiment's own rather than one file's.

## Add a phase

An object with `name`, `on_enter(ctx)` and `on_frame(ctx) -> PhaseAction |
Outcome`. Take **plain values** in the constructor — seconds, region names,
stimulus keys, Outcomes — never config models: resolving a `Duration` against
the measured refresh rate is the task's job, done once in `build_trial`.

```python
class WaitForKey:
    name = "wait_for_key"

    def __init__(self, key: str, timeout_s: float, on_press, on_timeout):
        self._key, self._timeout_s = key, timeout_s
        self._on_press, self._on_timeout = on_press, on_timeout

    def on_enter(self, ctx):
        # Read right after the flip before this phase's first frame: the
        # moment the timeout starts.
        self._t0 = ctx.clock.now()

    def on_frame(self, ctx):
        if self._key in ctx.inputs.keys:
            return self._on_press
        # Asked before anything is drawn. On the frame the time runs out the
        # phase draws nothing and ends undrawn, so it is on screen for
        # timeout_s, to the nearest frame — not one frame longer.
        if ctx.time_up(self._t0, self._timeout_s):
            return ctx.end_undrawn(self._on_timeout)
        return PhaseAction.CONTINUE
```

Three rules that are not optional:

- **Touch nothing but `ctx`.** No hardware, no bus, no window, no module
  state. That is what lets every phase be tested against a fake clock.
- **Check gaze before checking completion.** If the phase requires fixation,
  test it first — otherwise a blink on the final frame passes as success.
- **Time a duration with `ctx.time_up`, before drawing, and end with
  `ctx.end_undrawn`.** The engine flips every frame a phase draws, so a
  phase that compares `ctx.clock.now() - self._t0` with its duration after
  drawing shows the frame its time ran out on as well: one frame too long.
  `end_undrawn(then)` returns `then` unchanged and tells the engine not to
  flip; the next phase draws that frame instead. Check what the phase
  measures (a key, gaze) first, so the inputs read on that frame still
  count. The rule, the rounding and what happens to a dropped frame are in
  [architecture §2.3](architecture.md#23-how-long-a-phase-lasts).

## Add a paradigm

Satisfy `TrialSource`: `next()`, `record(condition, result)`, `summary()`.

```python
class MyScheduler:
    def next(self):                          # None means the session is done
        ...
    def record(self, condition, result):
        if not result.outcome.completed:     # no measurement: serve it again
            self._queue.append(condition)
    def summary(self):                       # a DataFrame, or None
        ...
```

- Draw randomness **only** from the injected generator.
- Read `TrialResult.outcome`, never the record. A scheduler that reaches into
  measurements is how a scheduler and an analysis end up disagreeing about
  what "correct" meant.
- An adaptive scheduler asks a `score(result) -> bool` whether a *completed*
  trial was a success, defaulting to `outcome.success`, as the built-in
  staircases and QUEST+ do. Pass it the task's `score_trial` from
  `make_source`, or a task that titrates something else gets accuracy. The
  built-in ones refuse (`TypeError`) an answer that is not a `bool`.
- A queue-based scheduler may define `remaining()` (planned trials still
  queued); `BlockPlan` then refuses a `trials_per_block` that would cut it.
- A scheduler that leaves breaks between blocks (`take_block_break()`, as
  `BlockPlan` does) may carry `validate_after_break = True` to end each
  break with a validation of the eye tracker
  ([eye tracker](eye-tracker.md#validation-at-block-breaks)). A task that
  builds its own `BlockPlan` passes `breaks=` and `validate_after_break=` on
  from its params' `BlockConfig`: a session whose params ask for the
  validation and whose scheduler does not carry it is refused.
- `record()` is called for *every* outcome, including PAUSED and ABORTED.

## Add a device backend

Satisfy its protocol in `devices/`, import the vendor SDK **inside the method
that needs it**, and raise a typed alhazen error naming what to install:

```python
class MyTracker:
    def connect(self):
        try:
            import theirsdk
        except ImportError as e:
            raise TrackerError(
                "theirsdk is not installed — pip install alhazen-vision[theirs], or use "
                "backend 'mouse_sim' for development"
            ) from e
```

Then add it to that device's `make_*` factory — the one both `build_session`
and `check-rig` call, so a clean check exercises the real constructor — and
ship a `Simulated*` sibling in the same change.

## Add a training stage or metric

A curriculum is config, so a stage needs no code. A **metric** does:

```python
from alhazen.training import register_metric

register_metric("mean_saccade_error_dva", lambda window: ...)
```

The function receives the sliding window of recent trial summaries and
returns a number; name it in a stage's `promote_when` or `demote_when`. A
summary carries `outcome`, `completed`, `success`, `rt_ms` and `stage`; list
any other record field the metric reads in the curriculum's `record_fields`
(here, `record_fields: [saccade_error_dva]`). If the task's phases write the
RT under another name, set the curriculum's `rt_key` to it.

## Add a display backend

Satisfy `DisplayBackend`: `kind`, `window`, `open`, `close`, `flip`,
`measure_refresh_rate`, `show_message`, `set_gamma`. `flip()` blocks until
the buffer swap and returns nothing — the engine stamps the clock immediately
after, so there is exactly one clock and one stamping site.

`show_message(text, *, reflow=True)` takes `reflow` keyword-only, defaulting
to `True`: when it is set, pass the text through `alhazen.display.reflow`
before laying it out; with `reflow=False`, draw every line break as given.
A backend with no screen records the flag rather than dropping it. A backend
that predates the argument still works — alhazen never passes `reflow` to a
`show_message` that does not take it — but its messages are drawn unreflowed.

## Run a task for humans and for monkeys

The lab rig has a juice line whoever is in the chair, so who the subject is
is declared where a session is chosen: in its params file. Mix
`alhazen.SubjectParams` into the task's params model and give every file a
`subject_kind`:

```python
from alhazen import SubjectParams


class MyParams(SubjectParams):
    eccentricity_dva: float = 10.0
```

```yaml
# configs/task.yaml: a human session. The reward line is never opened.
subject_kind: human
```

```yaml
# configs/task-monkey.yaml: the same session for a monkey.
subject_kind: monkey
reward:
  by_outcome:
    CORRECT: {n_pulses: 2, pulse_ms: 200, inter_pulse_ms: 200}
  on_fault: {n_pulses: 1, pulse_ms: 200, inter_pulse_ms: 200}   # optional
  on_calibration_target: {n_pulses: 1, pulse_ms: 100, inter_pulse_ms: 0}  # optional
  on_validation_target: {n_pulses: 1, pulse_ms: 60, inter_pulse_ms: 0}    # optional
  validation_pays: fixation                                               # fixation · within_limit
  accept_pays: press                                                       # press · measured
```

The rig file says which line the juice goes out on (`devices.reward`:
`device`, `channel`, `voltage`); the params file says what pays and how much
(pulse width sets the volume per pulse). A human file with a `reward` block,
a monkey file without one, or a block naming an outcome the task does not
declare are refused when the session is built. A monkey session shows no
instruction screen and is refused in run mode on a rig with no reward line.
Name the Task parameters entries so the kind is visible (`"Main (human)"`,
`"Main (monkey)"`); session.json, session.log and every trial row record it.

`on_fault` is what a trial a device cut short (the eye tracker stopped
mid-trial) pays; `{n_pulses: 0}` pays nothing for it.

`on_calibration_target` sets the amount for each calibration target, and,
unless `on_validation_target` gives them their own, for each target of
Alhazen's validation. A drift correction's target is not paid. Each target can pay once per
walk, including when moving back to redo a target. Omit both entries to
leave target rewards off. `reward.scale` also applies to these pulses.

- **When targets are paid, SPACE accepts and pays in one moment by
  default.** With a reward dispenser and `on_calibration_target` or
  `on_validation_target` set, the experimenter's accept (SPACE or ENTER at
  the rig, Resume on the live monitor) pays at the press. Sessions with no
  target rewards are unchanged: a manual validation still measures the gaze
  window after the press. To keep the previous behaviour in a session that
  pays for targets, set this in the params file:

  ```yaml
  reward:
    on_calibration_target: {n_pulses: 1, pulse_ms: 100, inter_pulse_ms: 0}
    accept_pays: measured
  ```

  or choose **Calibration accept pays: When measured** in the parameter
  set's fields on the dashboard. A target the automated routine takes is
  paid when it is taken, either way. The `REWARD` event says how the target
  was taken (`accepted: manual`, `manual_sent` or `auto`) and the mode
  (`accept_pays`).
- **Validation pays for the fixation.** A validation target is paid for a
  stable fixation on it, whatever the measured error, so a poor fit does
  not teach the animal to stop looking. In a manual validation SPACE is
  taken only on a stable fixation just before the press: under `press` that
  fixation is the measurement and is paid at once, under `measured` the
  window after the press is measured and then paid; when the
  eye was not there or not still, the press takes and pays nothing and the
  progress line says `ACCEPT NOT TAKEN`. Pass and fail are still decided by
  the error limits. `validation_pays: within_limit` pays only a target
  measured within `eyetracker.accuracy_worst_limit_deg` instead, which was
  the rule before.
- **An EyeLink calibration** under `measured` pays an accepted target when
  the Host PC's progress shows it taken. Under `press` it pays a manual
  accept once Alhazen has sent it
  to the Host PC for a target that is up (`accepted: manual_sent`: the
  experimenter's judgement, since the Host PC does not say whether it took
  the target), and a target the Host PC takes by itself on acceptance
  inferred from the Host PC's progress (`auto`); never both for one target.
- **Drift correction** shows the same target and takes the same keys; its
  target is not paid. Use R or the live monitor's Reward there.
- **S skips, N swaps the picture.** S leaves the target on screen unaccepted
  and unpaid (in a validation it counts as missed; there is no skip in an
  EyeLink calibration). N puts another picture on a picture target without
  moving, accepting or paying.

The details, tracker by tracker, and the limits on an EyeLink are in
[Paying for targets](eye-tracker.md#paying-for-targets) and
[the walk's keys](eye-tracker.md#the-walks-keys-skip-and-a-new-picture).
To keep a monkey looking at the target itself, see the ring motions in
[The calibration target](eye-tracker.md#the-calibration-target).
If a curriculum stage pays only for targets after scaling, the rig needs an
eye tracker even when the session starts in a different stage.
If a target delivery fails, the session stops and asks you to check the pump
before starting another session.

To give a reward in µL, measure the valve first: Measure rig, Reward, Juice
per pulse delivers armed trains into a beaker and records the µL per pulse of
that width beside the rig file (`rig-lab.yaml` → `rig-lab.reward.yaml`). Then
an entry can ask for a volume instead of a count:

```yaml
reward:
  by_outcome:
    CORRECT: {volume_ul: 250, pulse_ms: 200, inter_pulse_ms: 200}
```

The session turns it into pulses of that width from the measurement, and
refuses to start when that width was never measured on the rig's line at its
voltage, or was measured at another pulse spacing: what a pulse delivers
depends on what the line was doing just before it, so a calibration is of a
width at an `inter_pulse_ms`. Separated pulses may be given in any count at
the measured gap.

A zero-gap train (`inter_pulse_ms: 0`) is one continuous opening of
`pulse_ms × n_pulses`, not pulses. It gets a volume only from a zero-gap
measurement of that same opening (same width, same pulses per train; Juice
per pulse accepts a gap of 0), never from separated pulses and never worked
out from the per-pulse average: a calibration that weighed 4 × 20 ms as one
80 ms opening gives the volume of 4 × 20 ms and of nothing else. So the
`volume_ul` asked for must come to the measured count, and a reward scale
that would change the count is refused. One pulse has no spacing and uses
any separated-pulse measurement of its width.

A calibration entry that does not record its spacing (written by hand, or
before the spacing was kept) is accepted for separated pulses with a WARNING,
and `session.json` marks it `calibration_spacing: not_recorded`: it is not
called a measurement at the reward's spacing, and it never serves a zero-gap
train. Rewards given as `n_pulses` are not affected. If a monkey curriculum requests rewards with positive stage scales,
at least one stage must yield a pulse after conversion and scaling. A
curriculum with every stage scale set to zero can run without payouts.
The Run page's Rig summary shows what was measured; session.json's
`reward.volumes` says what each entry came to in µL, or null where nothing
was measured.

## Set the experiment's background colour

Override `Task.background_color()` to choose what the window clears to:

```python
class MyTask(Task):
    def background_color(self) -> tuple[float, float, float]:
        return (-1.0, -1.0, -1.0)  # black
```

Return red, green and blue levels from −1 to 1. White is `(1.0, 1.0, 1.0)`;
if you don't override the method, the window still uses mid-grey
(`(0.0, 0.0, 0.0)`). You can also read the colour from `self.params`. It is read once, when the
session starts: in a training session that is with the opening stage's
values, and the colour does not change when the stage changes during the
session.
This is a task setting, not a rig setting: it stays with the experiment
when you run on another rig.

The window uses this colour behind stimuli and messages, on the blank
frame that ends a trial, and throughout the interval before the next
trial. A configured photodiode patch still draws black in its corner on
the trial-end blank. The colour is recorded under `display.background_color`
in `session.json`, including for simulated sessions.

## Say what the subject reads before trial one

Override `Task.instructions`. Every way of starting a session shows what it
returns — `alhazen run --task`, the experiment's `run.py`,
`build_session(task=...)` — so this is the one place the wording lives:

```python
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]   # src/<package>/task.py -> the repository


class MyTask(Task):
    def instructions(self) -> str | None:
        # A file under review, so what the subject reads cannot drift from
        # what was agreed. Read as UTF-8 by name: on a Windows rig the
        # default code page turns every em-dash into three wrong characters.
        return (REPO / "instructions.md").read_text(encoding="utf-8")
```

- **Return `None` for a task with nothing to show** — an animal subject. That
  is a declaration, not an omission: leave the method out altogether and
  `--mode run` logs a WARNING naming it, because a task that forgot looks
  exactly like one that decided.
- **Declare it once on a shared base** when a family of tasks answers the
  same way; every task under the base inherits the answer.
- **Hard-wrapped text is fine.** The display reflows prose: a single newline
  inside a paragraph becomes a space, a blank line separates paragraphs, and
  an indented line or a list item keeps its break.
- **It may quote the params.** It is called once per session, after a
  curriculum has set the stage's values, so `self.params` is what the session
  runs at.
- **Fail loudly.** A missing file raises its own error before the run
  directory is created; empty text is refused, since shown it would be a
  blank screen waiting for SPACE.

## Say which params a task runs with

Override `Task.default_params` — a classmethod, because it decides the params
the task is built with — to name the file a session loads when nobody passes
`--params`. `alhazen run --task` and the experiment's `run.py` both use it,
in every mode:

```python
class MyTask(Task):
    @classmethod
    def default_params(cls):
        return REPO / "configs" / "task.yaml"   # REPO as in the recipe above
```

- **Absolute, or relative to this file.** A relative path is resolved
  against the file the method is written in — never the working directory,
  which is wherever `alhazen run` was started — so a config kept inside the
  package can be named as `"configs/task.yaml"`.
- **A missing file stops the session by name.** The params model's defaults
  are not the experiment, so they never run in place of a file the task
  declared. `REPO` found from `__file__` reaches the repository only while
  the package is installed editable (`pip install -e .`).
- **`--params` still wins**, for a pilot or a one-off; so does
  `run_experiment(default_params=...)` for the sessions `run.py` starts.

When the params depend on *who* and *which session* — a scheduler that
carries state across sessions — override `Task.params_hook` as well:

```python
class MySearchTask(Task):
    @classmethod
    def params_hook(cls, params, args):
        return params.model_copy(update={"session": args.ses})
```

It runs after the subject and session are settled and before the task is
built; what it returns is re-validated through `params_model`, and an
exception it raises is not caught. [docs/modes.md](modes.md#parameters-derived-from-the-invocation)
has the whole contract, including why state derived from the data root must
follow a rehearsal to the rehearsal root.
