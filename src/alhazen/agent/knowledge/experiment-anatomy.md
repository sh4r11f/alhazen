# Writing an alhazen experiment

What an experiment repository built on alhazen must contain to run on a rig and to be listed on
the Experiment Platform. Distilled (October 2026) from the classics collection
(alhazen-experiments, `classics/britten-1992` is the reference layout) and from experiments
run on alhazen rigs. alhazen's
distribution is `alhazen-vision` (the import is `alhazen`); the PyPI name `alhazen` is an
unrelated project and must never be installed.

## 1. The repository

A complete, standalone project. It never imports from, reads from or links to another folder.

```
pyproject.toml   .python-version (3.11)   .gitignore   run.py   README.md   instructions.md
configs/   task.yaml  task-monkey.yaml  rig-booth.yaml  rig-monkey-example.yaml  training-<name>.yaml
src/<pkg>/ __init__.py  task.py  stimuli.py  phases.py  simulate.py  preview.py  analysis.py
tests/     conftest.py  test_task.py  test_scheduling.py  test_simulate.py  test_project.py
docs/      methods.md  experiment.json  listing.json
scripts/ci_local.py
```

(`uv.lock`, `docs/preview.png` and `notebooks/analysis.ipynb` are produced on a machine with
the environment: `uv lock`, `python -m <pkg>.preview`, and a notebook saved without outputs.)

### pyproject.toml

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "alhazen-<folder-name>"
version = "0.1.0"                 # the PROTOCOL version: runs are filed under data/v<version>/
description = "<one line>"
requires-python = ">=3.10"
license = "Apache-2.0"
dependencies = [
  "alhazen-vision>=3.0.0",        # the floor must never be above the tag below
  "numpy>=1.24", "pandas>=2.0", "pyyaml>=6.0", "matplotlib>=3.7", "pillow>=10.0",
]

[project.optional-dependencies]
# No psychopy extra needed: PsychoPy is a core dependency of alhazen-vision from 3.8.15.
# Experiments made earlier keep `psychopy = ["alhazen-vision[psychopy]"]`, which still works.
movie = ["alhazen-vision[movie]"]
dev = ["pytest>=8", "ruff>=0.6", "tomli>=2.0; python_version < '3.11'"]

[dependency-groups]
dev = ["alhazen-<folder-name>[dev]"]

[project.entry-points."alhazen.tasks"]
<task-name> = "<pkg>.task:<TaskClass>"   # one line per task in run.py TASKS

[tool.uv.sources]
alhazen-vision = { git = "https://github.com/sh4r11f/alhazen", tag = "v3.8.10" }

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["src", "tests"]
addopts = "-m 'not display'"
markers = ["display: needs a real window"]

[tool.ruff]
line-length = 100
target-version = "py310"
[tool.ruff.lint]
select = ["E", "F", "W", "I", "UP", "B"]

[tool.alhazen]
title = "<Title shown by the dashboard>"
```

Rules: the `[tool.uv.sources]` entry is exactly `git = "https://github.com/sh4r11f/alhazen"`
with a `tag` of the form `vX.Y.Z` that exists; `.python-version` is `3.11`; bump `version`
whenever the protocol changes, so data from two protocols never mix.

### run.py

```python
"""Run <Title> in any of alhazen's modes.

    python run.py --task <task> --rig <rig> --sub S01 --ses 1 --initials AB
    python run.py --task <task> --mode simulate --headless --sub sim --ses 1 --seed 1
"""
from __future__ import annotations
import sys
from pathlib import Path
from alhazen.cli.modes import run_experiment
from <pkg>.task import <TaskClass>

HERE = Path(__file__).parent

# task name -> (Task class, params file it runs with when --params is not given)
TASKS = {
    "<task-name>": (<TaskClass>, HERE / "configs" / "task.yaml"),
}
# the dashboard's parameter-set menu: label -> (task name, params file)
PARAMETERS = {
    "Main (human)": ("<task-name>", HERE / "configs" / "task.yaml"),
    "Main (monkey)": ("<task-name>", HERE / "configs" / "task-monkey.yaml"),
}
# monkey training ladders: label -> ladder file ({} when none)
LADDERS = {
    "<Ladder title> (monkey)": HERE / "configs" / "training-<name>.yaml",
}


def main(argv: list[str] | None = None) -> int:
    return run_experiment(tasks=TASKS, ladders=LADDERS or None, default_rig="laptop",
                          argv=list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
```

Hard constraints (the dashboard and the catalogue read this file without running it):
`TASKS`, `PARAMETERS` and `LADDERS` are module-level dict literals; every path is written
`HERE / "configs" / "<file>"`; every key is double-quoted, indented exactly four spaces, with
the closing `}` at column 0; every `PARAMETERS` value is `("<task-name>", path)` with a task
from `TASKS`; labels end in `(human)` or `(monkey)`, matching the file's `subject_kind`;
`default_rig="laptop"` (a development rig, so run mode without `--rig` is refused).

### configs/task*.yaml (parameter files)

Every key is a field of the task's `params_model` (extra keys fail at load). Durations are
`{ms: N}` or `{frames: N}`; sizes in degrees of visual angle end in `_dva`; speeds in
`_dva_s`; times in `_ms`. Every file states `subject_kind: human` or `subject_kind: monkey`.
A monkey file carries a `reward:` block; a human file must not. The `paradigm:` block is a
`SchedulerConfig` (`kind: sequence|constant|staircase|questplus`, `n_per_condition`,
`shuffle`, optional `blocks: {n_blocks, trials_per_block, breaks: true}`). A `quest:` block
states `n_alternatives` or `lower_asymptotes` (the guess rate has no default). No YAML anchors,
aliases or merge keys. Section headers `# --- name ---` group parameters in the guide; a
value the source paper does not state is marked `# ASSUMED (not in the paper): <reason>`,
a stated one `# paper: p. N`.

```yaml
subject_kind: monkey
# --- fixation and timing --------------------------------------------------
fix_size_dva: 0.3
fix_window_dva: 1.5                  # ASSUMED (not in the paper): typical for a monkey rig
acquire_timeout: {ms: 5000}
hold: {ms: 500}
hold_jitter: {ms: 300}
# --- stimulus ---------------------------------------------------------------
stimulus_duration: {ms: 1000}
contrast: 0.5
paradigm:
  kind: sequence
  n_per_condition: 20
  shuffle: true
reward:
  by_outcome:
    CORRECT: {n_pulses: 1, pulse_ms: 200, inter_pulse_ms: 200}
```

The monkey twin is identical to the human file except `subject_kind` and the `reward` block.

### configs/rig-*.yaml

A rig describes one machine. A collection ships example geometry only: no real addresses
beyond `127.0.0.1` / `100.1.1.1`, no home paths, no emails.

```yaml
monitor: {name: booth, width_px: 1920, height_px: 1080, width_cm: 53.0, distance_cm: 57.0,
          refresh_rate_hz: 60.0, fullscreen: true}
display:
  backend: psychopy
  feedback_beeps: false
  frame_qa: {policy: recycle_trial, max_dropped_fraction: 0.10}
live_monitor: {enabled: true, auto_open: true, port: 0}
devices: {}                       # write {} for none: a bare `devices:` is null and fails
data_root: data
real_data: true
```

A monkey example rig adds `devices: {eyetracker: {backend: eyelink, host_ip: 100.1.1.1,
calibration_type: HV9, edf_host_filename: NAME.EDF, accuracy_max_deg: 0.5}, reward: {backend:
nidaq, device: Dev1, channel: ao0, voltage: 5.0}, sync: {backend: nidaq, pulse_ms: 2.0,
event_lines: {TRIAL_START: Dev1/port0/line0, STIM_ON: Dev1/port0/line1}}}`. Sync lines and
photodiode events may name only events the task declares plus `TRIAL_START`. A lab's shared
rig is extended with `extends: lab` (mappings merge, scalars replace; never set `monitor:`
in an extending file).

### configs/training-<name>.yaml (monkey ladder)

```yaml
name: <name>
title: <Ladder title> (monkey)
description: From a held fixation point to the full task.
task: <pkg>.training:<TrainingTaskClass>   # a subclass of the task, by import path, not in TASKS
params: task-monkey.yaml                    # relative to this file; must be subject_kind: monkey
stages:
  - id: fixate
    title: Hold the fixation point
    description: The point alone; a held fixation is rewarded.
    overrides: {training_stage: fixate, paradigm.n_per_condition: 4}
    success: FIXATION_HELD
    reward: {success: {n_pulses: 1, pulse_ms: 200, inter_pulse_ms: 200}}
    criterion: {window: 50, min_trials: 30, promote_when: {completed_rate: 0.8}}
  - id: full
    title: The full task
    task: <task-name>
    success: CORRECT
```

The training task's params model adds `training_stage: Literal["fixate", ...]`, its
`outcomes` add `FIXATION_HELD=dict(completed=True, success=True)`, and `instructions()`
returns `None`. Advancement is always the operator's decision.

### instructions.md

What a human reads before trial one, in plain words, short enough for one screen, ending
with "Press SPACE to begin." The task reads it with `encoding="utf-8"`. Monkey-only tasks
return `None` from `instructions()`.

## 2. The task

```python
from __future__ import annotations
from pathlib import Path
from pydantic import Field
from alhazen import (CircleRegion, Condition, Duration, SubjectParams, Task, TrialPlan,
                     TrialSetup, outcomes, section)
from alhazen.core.events import EventSchema
from alhazen.core.trial import PhaseAction, TrialContext
from alhazen.paradigms.config import SchedulerConfig
from alhazen.stimuli.base import NullStimulus
from alhazen.stimuli.fixation import make_fixation
from alhazen.task import phases

PROJECT = Path(__file__).resolve().parents[2]   # src/<pkg>/task.py -> the repository root


class MyParams(SubjectParams):                   # SubjectParams adds subject_kind and reward
    fix_size_dva: float = 0.3
    fix_window_dva: float = 1.5
    acquire_timeout: Duration = Duration(ms=5000)
    hold: Duration = Duration(ms=500)
    hold_jitter: Duration = Duration(ms=300)
    stimulus_duration: Duration = Field(Duration(ms=1000), json_schema_extra=section("stimulus"))
    contrast: float = Field(0.5, json_schema_extra=section("stimulus"))
    response_timeout: Duration = Duration(ms=2000)
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=20)


class MyTask(Task):
    name = "<task-name>"                         # lowercase, hyphens; the TASKS key
    events = EventSchema(("FIX_ON", "FIX_ACQUIRED", "STIM_ON", "RESPONSE_CUE", "RESPONSE"))
    outcomes = outcomes(
        CORRECT=dict(completed=True, success=True),
        WRONG=dict(completed=True, success=False),
        NO_FIXATION=dict(completed=False),
        FIXATION_BREAK=dict(completed=False),
        NO_RESPONSE=dict(completed=False),
    )
    params_model = MyParams

    @classmethod
    def default_params(cls) -> Path:
        return PROJECT / "configs" / "task.yaml"

    def instructions(self) -> str | None:
        return (PROJECT / "instructions.md").read_text(encoding="utf-8")

    def conditions(self, rng) -> list[Condition]:
        return [Condition({"side": s}) for s in ("left", "right")]

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        p = self.params
        hz = setup.refresh_rate_hz
        fixation = make_fixation(setup.display, setup.screen, p.fix_size_dva)
        stimulus = (NullStimulus("stimulus") if setup.display.kind == "simulated"
                    else MyStimulus(setup, p, setup.condition))
        regions = {"fixation": CircleRegion((0.0, 0.0), setup.screen.deg2px(p.fix_window_dva))}
        plan = [
            phases.AcquireFixation(hold_s=0.2, timeout_s=p.acquire_timeout.seconds(hz),
                                   on_timeout=self.outcomes.NO_FIXATION),
            phases.HoldFixation(duration_s=p.hold.seconds(hz), jitter_s=p.hold_jitter.seconds(hz),
                                on_break=self.outcomes.FIXATION_BREAK),
            phases.HoldFixation(duration_s=p.stimulus_duration.seconds(hz),
                                on_break=self.outcomes.FIXATION_BREAK, concurrent=["stimulus"],
                                onset_event="STIM_ON", duration_record_key="stimulus_s"),
            phases.ResponseWindow(keys={"left": self.outcomes.CORRECT if setup.condition.params["side"] == "left" else self.outcomes.WRONG,
                                        "right": self.outcomes.CORRECT if setup.condition.params["side"] == "right" else self.outcomes.WRONG},
                                  timeout_s=p.response_timeout.seconds(hz),
                                  on_timeout=self.outcomes.NO_RESPONSE),
        ]
        return TrialPlan(phases=plan, stimuli={"fixation": fixation, "stimulus": stimulus},
                         regions=regions, record={"side": setup.condition.params["side"]})

    def score(self, record):
        return record

    def simulation(self, seed: int):
        from <pkg>.simulate import simulated_subject
        return simulated_subject(seed)
```

Rules the engine enforces or that were learnt the hard way:

- Declare every event a phase emits (library defaults: `AcquireFixation` emits `FIX_ON` and
  `FIX_ACQUIRED`; `StimulusResponse` `STIM_ON` and `RESPONSE_ONSET`; `LandingSample` `LANDED`;
  `ResponseWindow` `RESPONSE_CUE` and `RESPONSE`). Never declare the reserved ones
  (`TRIAL_START`, `TRIAL_END`, `REWARD*`, `PAUSED`, `RESUMED`, `FEEDBACK`, `CALIBRATION`, ...).
- Outcomes: only `completed` drives scheduling (a non-completed trial is served again);
  `success` drives feedback, reward and training criteria. A measured but wrong response is
  `completed=True`: re-serving by where the eye landed biases the data. Fixation failures and
  no-response are `completed=False`.
- Resolve every `Duration` with `.seconds(hz)` and pass plain floats to phases.
- Every stimulus has a simulated twin (`NullStimulus` when `setup.display.kind == "simulated"`)
  and imports PsychoPy lazily inside `__init__`; dva to px once, at construction, with
  `setup.screen.deg2px`. Colours are PsychoPy signed RGB (-1..1). The window background is a
  fixed mid-grey; a dark background is a drawn disc or rect.
- Phases: `AcquireFixation`, `HoldFixation` (jittered foreperiod; `concurrent=[keys]` draws
  stimuli during the hold), `StimulusResponse` (saccade go-window; `depart_region`),
  `LandingSample` (where the saccade came to rest; use it, not `LandingCheck`, for landing
  position), `ResponseWindow` (keys), `Blank`, `Feedback`, `TrialFeedback` (must be last).
- A custom phase: `name`, `on_enter(ctx)`, `on_frame(ctx) -> PhaseAction | Outcome`; check
  gaze first (`None` gaze is a blink: unverifiable, treat as outside), then time with
  `ctx.time_up(t0, s)` and end with `ctx.end_undrawn(...)` before drawing, then draw. Write
  results only into `ctx.record` under unique column names; draw jitter from `ctx.rng`;
  `ctx.emit_on_flip("EVENT")` stamps the flip that shows it.
- Reward lives in the params file (`reward.by_outcome.<OUTCOME>`), never in code; a reward
  that pays the dependent measure trains the hypothesis.
- `simulation(seed)` returns `alhazen.modes.simulation.Simulation(tracker=..., response=...,
  describe={...})` with an imperfect subject: lognormal latencies, landing scatter, about 2%
  no fixation, 5% fixation breaks, 1% no response, so every outcome branch and exclusion
  rule runs; `GazeNoise` on its own seeded generator. Never a subject that produces the
  hypothesised effect by construction unless the docs say so.
- A scripted observer (a request that fixes the answer per condition) is a response device
  with `on_event(event)` and `poll()`: `TRIAL_START`'s payload holds the condition's
  parameters, and a key counts only from the second `poll()` call after the `RESPONSE_CUE`
  event (count `poll()` calls, never wall-clock time); a key returned by the first is
  discarded as pressed before the cue.
- `score(record)` adds derived columns; `trial_timing` / `duration_schedule` keep the
  dashboard's duration estimate honest; `params_hook(cls, params, args)` handles
  counterbalancing (recorded into the params so the snapshot holds it).
- Condition labels must not be words CSV readers treat as missing ("null", "NA").

## 3. The documentation the catalogue reads

### docs/listing.json

```json
{
  "status": "adaptation",
  "status_reason": "One sentence on what differs from the original and why.",
  "collection": "contributed",
  "authors": [{"name": "<name>", "role": "replication"}],
  "original": {"citation": "Author, A. (1992). Title. Journal, 12(1), 1-10.", "year": 1992,
               "doi": null, "url": null, "experiments": "Experiment 1"},
  "hardware": {"display": true, "keyboard": true, "audio": false, "eye_tracker": false,
               "reward": false, "microstimulation": false, "recording": false},
  "subjects": ["human"],
  "category": "attention",
  "tags": ["attention", "cueing"],
  "notes": ""
}
```

`status` is `original-protocol`, `adaptation` or `demo` (a new design that replicates no
paper is `demo` with `original` describing what it is based on, or `citation` naming the
design note). `category` is one of attention, memory, spatial, eye-movements, motion,
size-shape, depth, colour. `hardware.display` is always true.

### docs/experiment.json

```json
{
  "schema": "alhazen-documentation",
  "schema_version": 1,
  "title": "<Title>",
  "summary": "<one paragraph, at most 1000 characters>",
  "methods": "docs/methods.md",
  "references": [{"id": "author1992", "citation": "Author, A. (1992). ..."}],
  "license": {"code": "Apache-2.0", "docs": "CC-BY-4.0", "assets": "CC-BY-4.0"},
  "tasks": [
    {
      "id": "<task-name>",
      "title": "<Task title>",
      "summary": "<one or two sentences>",
      "parameters_file": "configs/task.yaml",
      "parameters": [
        {"name": "fix_window_dva", "label": "Fixation window", "group": "Fixation",
         "type": "number", "unit": "dva", "default": 1.5,
         "meaning": "Radius of the window gaze must stay in.", "source": "paper p. 3"},
        {"name": "hold", "label": "Hold before the stimulus", "group": "Timing",
         "type": "duration", "default": {"ms": 500}, "meaning": "..."}
      ],
      "outcomes": [
        {"name": "CORRECT", "completed": true, "success": true, "meaning": "..."},
        {"name": "NO_FIXATION", "completed": false, "meaning": "..."}
      ],
      "events": [{"name": "STIM_ON", "meaning": "The stimulus appears."}],
      "timeline": {
        "phases": [
          {"id": "acquire", "label": "Acquire fixation", "timing": {"kind": "event", "until": "FIX_ACQUIRED", "max": {"param": "acquire_timeout"}}},
          {"id": "hold", "label": "Hold", "timing": {"kind": "parameter", "param": "hold"}},
          {"id": "stimulus", "label": "Stimulus", "timing": {"kind": "parameter", "param": "stimulus_duration"}, "start_events": ["STIM_ON"]},
          {"id": "response", "label": "Response", "timing": {"kind": "event", "until": "RESPONSE", "max": {"param": "response_timeout"}}}
        ],
        "branches": [{"from": "*", "kind": "failure", "when": "gaze leaves the window", "outcome": "FIXATION_BREAK"}],
        "end": {"outcome": "CORRECT", "label": "Correct"}
      },
      "diagram": {"caption": "The display", "width": 30, "height": 20, "elements": [
        {"type": "circle", "cx": 0, "cy": 0, "r": {"param": "fix_size_dva", "factor": 0.5}, "role": "stimulus", "label": "fixation"}
      ]}
    }
  ],
  "assumed": [{"item": "Fixation window", "value": "1.5 dva", "reason": "Not stated.", "key": "fix_window_dva", "file": "configs/task.yaml"}],
  "deviations": [{"item": "Response", "original": "Lever", "here": "Keyboard", "reason": "No lever on a booth rig."}]
}
```

Every documented parameter `name` must exist in `parameters_file` with an **equal** default
(a mismatch refuses the whole document). Parameter `type` is one of duration, number,
integer, boolean, string, choice, object; `meaning` is required. Outcome and event names are
UPPER_CASE; every outcome has `completed`. Each `assumed[].key` leaf must appear on a line
of the YAML containing `ASSUMED`. The timeline is structured (phases with `timing.kind` of
`fixed {ms}`, `parameter {param}`, `event {until, max}` or `conditional`), never a text line.

### docs/methods.md

Sections, in order: title; **Original** (citation, which experiment); `## Question`;
`## Apparatus` (Original vs Here); `## Stimuli`; `## Procedure`; `## Design`; `## Analysis`;
`## Deviations from the original` (a table `| Item | Original | Here | Reason |`, one row per
`deviations` entry); `## Assumed, not in the paper` (a table `| Item | Value chosen | Reason |
Where |`, exactly one row per `assumed` entry); `## Verification` ("Software only: unit tests
and a simulated session; no participant data has been recorded; no replication is claimed");
`## References`. The file ends with the licence line: "This methods write-up is licensed under
CC BY 4.0; the code in this folder under Apache-2.0." `[[param:name]]` references must name
documented parameters.

## 4. Tests (display-free, under a minute)

- `tests/conftest.py`: a fixture writes a temporary `rig-sim.yaml` (`display: {backend:
  simulated}`, `devices: {}`, `data_root: <tmp>/data`, `real_data: false`) and runs
  `run.py --task <t> --mode simulate --headless --rig <that> --sub sim --ses 1 --seed 1` as a
  subprocess for each parameter set, then finds `*_trials.csv`.
- `tests/test_task.py`: trial logic on alhazen's real `TrialEngine` with the fakes in
  `alhazen.testing` (`FakeClock`, `FakeDisplay`, `EventCollector`, `ScriptedInputs`); drive
  every outcome.
- `tests/test_scheduling.py`: drain `task.make_source(params, rng)` with fake results and
  assert counts and re-serving of non-completed trials.
- `tests/test_simulate.py`: assertions on the simulated sessions (`subject_kind` column, seeds).
- `tests/test_project.py`: TASKS, PARAMETERS and LADDERS are dict literals (via `ast`) and
  their files exist; experiment.json parameter defaults equal the YAML; rig files load and name
  only declared events; every ladder stage resolves.
- `scripts/ci_local.py` runs `uv lock --check`, `python -m ruff check .` and
  `python -m pytest -q`, prints `== name` per check and `all checks passed`, exits 1 on failure.
- `.gitignore`: `data/`, `data-*/`, `movies/`, `.venv/`, `__pycache__/`, `*.egg-info/`,
  `.pytest_cache/`, `.ruff_cache/`, `.ipynb_checkpoints/`.

## 5. Lessons

- **Measurement**: when the measure is an eye position, it is read offline from the
  tracker's own record; online endpoints only steer the trial. Feedback must not add
  luminance during measurement; a feedback point keeps the stimulus drawn under it. A
  `max_consecutive_failures: 5` pause catches a calibration at the edge of the window (a
  long run of failed trials otherwise looks like a blinking dot). Counterbalance the order
  of conditions by the subject's row in `participants.tsv`, recorded in the params.
- **Recording and geometry**: require binocular recording when the measure needs both eyes,
  and have the analysis refuse a monocular record; measure IPD and viewing distance per
  subject when the measure depends on them; read stimulus clocks after the first drawn
  frame, not in `on_enter`; refuse a stimulus that does not fit the rig's screen in
  `params_hook`.
- **One geometry module** feeds the trial, the preview, the movie and the analysis, so the
  four never disagree; frame timelines are tested frame by frame against the engine;
  cross-session state follows the rehearsal root in test modes.
- **Live analysis**: a live between-trial analysis (`live_analysis`) draws its result as it
  fills; drop default live-monitor panels whose columns the task never writes.
- **Timing**: a phase of d seconds is on screen for `round(d*hz)` frames; checking time after
  drawing makes a phase one frame too long (a bug worth a protocol version bump
  wherever it was found). Jitter foreperiods so the go signal cannot be anticipated. Record realised
  values (frames, ms) beside the requested ones.
- **Eye tracking**: `accuracy_max_deg: 0.5` when position is the dependent variable;
  `LandingSample` with a dwell when the trial ends at the landing, with
  `settle_speed_dva_per_s` when a pursuit starts there; a blink at the cue stamps the onset
  with the eye at fixation, so pass `depart_region="fixation"`.
- **Monkey and human**: one task, twin parameter files; training ladders are subclasses by
  import path; reward follows the subject's response even when frame QA recycles the trial;
  a human keyboard adaptation keeps the aperture at fixation and gives green/red feedback.
- **Honesty**: `status` is accurate; every value the paper does not state is marked ASSUMED
  in the YAML comment, the methods table and `experiment.json`; docs say that tests and
  simulations verify only the software.
