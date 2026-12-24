# Evidence and comparison: `alhazen tune`

Two implementations of one published experiment, a reference checked by hand and a
candidate, can be compared only on facts. `alhazen tune` produces the facts. It calls no
model and computes no score.

```
alhazen tune evidence PROJECT --out DIR [--seed N ...] [--trials N]
alhazen tune compare REFERENCE_DIR CANDIDATE_DIR [--json]
```

`PROJECT`'s files are those of a snapshot (no `.venv`, no data folders); in a git work
tree, the files git tracks and the new ones it does not ignore, by the same rule.

In Python: `alhazen.agent.tuning.collect(files, seeds=..., images=folder)` returns an
`Evidence`, and `alhazen.agent.tuning.compare(reference, candidate)` returns the rows.

## What the evidence is

For every task and parameter file in `run.py`'s `TASKS` and `PARAMETERS`, and every seed,
`evidence` runs the session three times. Each run executes the experiment's own `run.py`
in run mode with every device simulated and the task's own simulated subject, so the
session has the shipped trial counts and every setting `run.py` gives it.

| Run | Clock | Recorded |
| --- | --- | --- |
| still | moves one frame per flip and during the runner's waits | trial table, events, keys |
| moving | also moves 0 to 1.5 s per trial, seeded, while a row is written and the next trial is built | the same |
| rendered | as still, on a real PsychoPy window | one PNG per change of picture, with a timeline |

- **Trial table.** Each row is split into alhazen's own columns, the times of its events,
  the condition's parameters and the experiment's columns.
- **Moving clock.** The amount for each gap depends on the seed and the trial's number
  only, so two experiments get the same amounts. The part spent while the row is written
  is inside an interval timed from the trial's end (until it is longer than the interval)
  and is added to one timed after the bookkeeping. The part spent building the next trial comes after the wait and lengthens
  the gap in every experiment.
- **Rendered trials.** Up to 12 per session, chosen among the first 96 so that as many
  different conditions as possible appear. The window is drawn by Mesa's software renderer
  under `Xvfb`. A picture is a run of frames with the same pixels; its entry has the image,
  its first frame, its number of frames, its milliseconds, and the events and key presses
  that fell in it. A trial with more than 60 changes keeps evenly spaced images and says
  `thinned`; every change stays in the timeline.

Everything runs inside the process sandbox of `alhazen build`'s checks (bubblewrap, no
network), the X server included, and is read back as data. Without the sandbox nothing is
run. Without `Xvfb` or PsychoPy the sessions are run and no picture is made. In both cases
`not_produced` in `evidence.json` names the part and the reason. A session that crashes,
never ends or records nothing is an outcome in the record (`crashed`, `timed_out`,
`no_trials`), not an error. The screen of a break between blocks is not counted among the
pictures of the trial before it.

## What the comparison measures

Only what does not depend on a column name, a condition label, a phase name or an outcome
name:

- whether each session finished; sessions, trials built, recorded and completed;
- the design: completed trials per different condition (the counts, sorted) and per block;
- timing: each rendered trial's picture durations in frames and ms, the frames from a key
  press to the next picture, and the time between trials on both clocks (minimum, median,
  maximum);
- keys: presses of each key, presses followed by an event within a frame, and how the
  trials they were pressed in ended (`completed`, `success`).

A part that either record says was not produced is a row of its own, not aligned: two
records with nothing in them are not two experiments that agree.

Each row has the measure, the value in each experiment, the difference and the place in
each `evidence.json` the value comes from. Sessions are paired by their order in `run.py`;
rendered trials by their pictures (the module text of `alhazen.agent.tuning.compare` gives
the rule). What has no partner is listed as not aligned. A picture that ends with a key
press is marked and its duration is not compared.

## What it does not show

- **No panel.** Time is simulated and every frame is exactly one refresh: nothing here
  measures a display, a real clock, dropped frames or input latency.
- **No subject.** Responses are the task's simulated subject's. A key mapping that the
  simulated subject follows faithfully looks the same in both experiments.
- **No practice label.** alhazen has no marker for practice trials. A practice block shows
  as a block with its own counts; a practice parameter file as its own session.
- **Blocks without breaks.** A block is seen by alhazen's block-break event, so blocks run
  with `breaks: false` count as one.
- **No validity.** Equal rows mean the two programs behaved alike in these runs, not that
  either implements the paper.
