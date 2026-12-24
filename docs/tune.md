# Evidence and comparison: `alhazen tune`

Two implementations of one published experiment, a reference checked by hand and a
candidate, can be compared only on facts. `alhazen tune` produces the facts. It calls no
model and computes no score.

```
alhazen tune evidence PROJECT --out DIR [--seed N ...] [--trials N]
alhazen tune compare REFERENCE_DIR CANDIDATE_DIR [--json]
```

`alhazen tune review` and `alhazen tune validate`, which give these facts to a reviewer
model, are in [Reviewing a candidate](tune-review.md).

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
- **Answer table** (`answers`, per session; evidence version 2). For each condition, in
  the experiment's own labels: the trials built, and for each different sequence of keys
  pressed in a trial, how many trials and how they ended (`completed, success`, with the
  experiment's own outcome name). Two experiments that swap their two answer keys, each
  with a simulated subject that follows its own mapping, differ here and in no measured
  row. Labels cannot be aligned by code, so `compare` makes no row of it; a reviewer is
  given both tables.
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

### Whose clock

The session's clock is simulated. The experiment's own code usually asks the time itself:
a simulated subject calls `time.monotonic()` to decide when its key press is due, or binds
it as a default argument when its module is imported. So in the process that runs
`run.py`, for as long as `run.py` runs, these four read the session's clock:

| Replaced | Left as it is |
| --- | --- |
| `time.monotonic`, `time.perf_counter`, `time.monotonic_ns`, `time.perf_counter_ns` | `time.time`, `time.sleep`, `time.process_time`, `datetime` |

The experiment's modules are imported after the replacement, so a function bound at import
is the replaced one. Code that waits on real time is not touched: the standard library's
threads, queues, selectors and subprocesses are imported first and wait in C; the X server
is started before `run.py`; PsychoPy and pyglet keep their own clocks. The step's limits on
time, processor time, memory and files are kept by the sandbox from outside the process
and do not read these functions. An experiment that waits for the clock to move without
flipping a frame or calling the session's clock never ends, and is stopped at the step's
limit (`timed_out`).

### Limits

Each run of a session is one step with its own limits. A still or moving run has 300 s. A
rendered run has 900 s, and as much processor time as that on every processor, since the
software renderer draws on several threads. One evidence run has 3600 s in all and covers
the first 32 sessions `run.py` declares; `listing.left_out` and `not_produced` name any
others.

A step that a signal ended says which, and the limit that sends it (`SIGXCPU`: processor
time), with outcome `killed`. When rendering stops early, the trials already rendered stay
in the record, `rendered.outcome` is `partial`, `rendered.asked` and `rendered.missing`
count the trials, and `not_produced` says how many are missing and why. `compare` then
gives a row "trials asked for and not rendered", not aligned.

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
each `evidence.json` the value comes from. Rendered trials are paired by their pictures (the module text of `alhazen.agent.tuning.compare` gives
the rule). What has no partner is listed as not aligned. A picture that ends with a key
press is marked and its duration is not compared.

### How sessions are paired

By what they did, never by their names: a candidate may list its sessions in another
order, or have more or fewer. Only sessions run with the same seed can be paired. Every
such pair of a reference session and a candidate session has a distance, compared part
by part in this order:

1. one finished on the still clock and the other did not;
2. the difference in the number of different conditions;
3. the trials that would have to move for the completed trials per condition to be equal
   (sorted counts, the shorter list padded with zeros);
4. the same for the completed trials per block;
5. the rendered trials left without a partner of exactly equal picture durations;
6. how far apart the two are in their records' order.

The closest pair is taken, then the closest among the sessions that remain, until one
side has none left. The row `session pairing` lists the pairs, a session's rows are named
by the reference's number and say where they are in each record, and a session left over
is a row `reference session N, not paired` or `candidate session N, not paired`.

### Versions of `evidence.json`

| Version | Change |
| --- | --- |
| 1 | The first. |
| 2 | Each session has `answers`. Reading a version 1 record computes them from its still-clock run. |

## What it does not show

- **No panel.** Time is simulated and every frame is exactly one refresh: nothing here
  measures a display, a real clock, dropped frames or input latency.
- **No subject.** Responses are the task's simulated subject's. A key mapping that the
  simulated subject follows faithfully gives the same rows in both experiments; only the
  answer table tells them apart.
- **One simulated rig, one session at a time.** The rig is 1920 by 1080 at 60 Hz and
  57 cm, with no devices, and each session starts in a fresh copy of the project. A
  parameter file that needs an eye tracker, a sync line, another refresh rate or viewing
  distance, a measured calibration, or data from an earlier session is refused by the
  experiment's own checks; the session's outcome is `stopped` or `crashed` with the
  experiment's message.
- **No practice label.** alhazen has no marker for practice trials. A practice block shows
  as a block with its own counts; a practice parameter file as its own session.
- **Blocks without breaks.** A block is seen by alhazen's block-break event, so blocks run
  with `breaks: false` count as one.
- **No validity.** Equal rows mean the two programs behaved alike in these runs, not that
  either implements the paper.
