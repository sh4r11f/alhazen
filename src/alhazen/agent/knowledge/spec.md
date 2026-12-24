## Lessons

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

## Implementation and verification

- Import PsychoPy lazily inside the stimulus constructor and give every stimulus a
  NullStimulus twin on a simulated display, so the tests and `--mode simulate --headless`
  run without a window.
- Every stimulus has a simulated twin (`NullStimulus` when `setup.display.kind == "simulated"`)
  and imports PsychoPy lazily inside `__init__`; dva to px once, at construction, with
  `setup.screen.deg2px`.
- The simulated subject is imperfect (latency scatter, occasional fixation breaks and missed
  responses) and must never produce the hypothesised effect by construction.
- `simulation(seed)` returns `alhazen.modes.simulation.Simulation(tracker=..., response=...,
  describe={...})` with an imperfect subject: lognormal latencies, landing scatter, about 2%
  no fixation, 5% fixation breaks, 1% no response, so every outcome branch and exclusion
  rule runs; `GazeNoise` on its own seeded generator. Never a subject that produces the
  hypothesised effect by construction unless the docs say so.
- A measured but wrong response is `completed=True`: re-serving by where the eye landed
  biases the data. Fixation failures and no-response are `completed=False`.
- Use `LandingSample`, not `LandingCheck`, for landing position.
- Check gaze first (`None` gaze is a blink: unverifiable, treat as outside), then time with
  `ctx.time_up(t0, s)` and end with `ctx.end_undrawn(...)` before drawing, then draw.
- A reward that pays the dependent measure trains the hypothesis.
- Condition labels must not be words CSV readers treat as missing ("null", "NA").
- Parameter files and the parameters model agree key for key; docs/experiment.json parameter
  defaults equal the YAML values; every value a paper does not state is marked ASSUMED.
- Tests are focused: they cover this experiment's own logic (trial outcomes, scheduling, the
  rules the request names), each in a few lines, not the framework.
- A test of a value the record stores rounded (for example `round(ms, 3)`) compares with a
  tolerance that includes that rounding; never assert exactly on a boundary.
- Documentation is concise and says each thing once.

### New experiments

Use `status: demo` with `original.citation` naming what the design is based on when the
experiment replicates no paper.

### Changes to existing experiments

Keep the tests passing and plan focused tests for what changes; keep docs/experiment.json and
docs/methods.md true to the changed experiment (parameter defaults equal to the YAML values,
every new assumption listed, a deviation row when a replication now departs from the paper).
