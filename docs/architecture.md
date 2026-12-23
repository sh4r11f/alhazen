# Architecture

*How the package is put together and why it is shaped that way. It is a
living document: update it in the same change that changes the code.*

## 1. The shape of the package

A hardware-free core that runs complete simulated sessions and writes the
full documented data layout; a device layer that puts a real eye tracker,
reward pump and TTL sync behind protocols; and the task layer an experiment
actually writes against — one `Task` subclass, a library of reusable phases,
reward policy as data, and the scheduler library.

```
src/alhazen/
├── errors.py       # shared exceptions; outside the layer contract (anything may import)
├── core/           # clock, rng streams, events+bus, commands, trial vocabulary, TrialEngine
├── display/        # DisplayBackend protocol, simulated + psychopy backends, Screen, FrameMonitor,
│                   #   text.reflow (hard-wrapped prose → paragraphs, for show_message),
│                   #   ruler.py (the bar `calibrate ruler` and measure mode draw)
├── stimuli/        # Stimulus protocol, NullStimulus, FixationPoint, PhotodiodePatch,
│                   #   preview.py (an experiment's declared stimuli as PNGs: alhazen preview)
│                   #   image.py (ImageStimulus: a set's bitmaps as textures made before the
│                   #   first trial), imageset.py (the set's manifest and loader), imageprep.py
│                   #   (preparation: mean and RMS contrast, no clipping), generators.py
│                   #   (Gabor, Walsh patterns); see image-stimuli.md
├── scenes/         # illusion-studio scenes: expressions, loader, headless renderer
├── devices/        # EyeTracker (eyelink/viewpixx/mouse_sim/scripted), RewardDispenser,
│                   #   SyncOutput, SubjectKeyboard, SpikeSource (spikeglx/simulated);
│                   #   eyetracker/calibration.py is our own cal graphics for the
│                   #   EyeLink, viewpixx.py draws its own, guide.py is the screen
│                   #   before either, procedures.py validates and drift-corrects any
├── neural/         # pure-numpy neural arithmetic: threshold spike detection, the live
│                   #   stream→session timebase, probe grids and RF accumulation — shared
│                   #   by the live device path and the offline analysis
├── paradigms/      # Condition, TrialSource, SimpleSequence, ConstantStimuli, staircases,
│                   #   QUEST+, adjustment, BlockPlan, SchedulerConfig + make_scheduler
├── task/           # Task, RewardPolicy, TrialSetup/TrialPlan, phases/ (the phase library),
│                   #   live.py (the between-trials live-analysis seam)
├── training/       # curricula: stages, ramps, criteria, per-subject state
├── analysis/       # reading a run back: io/ readers, TTL alignment, photodiode, report
├── modes/          # the six ways to start an experiment (docs/modes.md)
├── session/        # SessionRunner, build_session, DataRecorder, the pause menu,
│                   #   eyetracker.py (the session's calibration/validation/drift
│                   #   results and live monitor panels), check_rig, identity.py (a
│                   #   run's session.json and file copies); the runner's
│                   #   internal parts: streaks.py, reward_payer.py, pause_control.py
├── config/         # pydantic models (extra=forbid, frozen), YAML loader, snapshot writer,
│                   #   rigs.py (rig names, the shared rigs, `extends`; §12),
│                   #   experiment.py (which experiment and version a task belongs to,
│                   #   and where it declares its stimuli)
├── rigs/           # the shared rig files: package data, not a Python package
├── data/           # naming, SessionPaths and find_runs, manifest, participants registry, percents
│                   #   (a measured fraction written beside its threshold, §10.2),
│                   #   atomic (replace a file whole)
│                   #   presentations.py (the presentation table's rows and item codes) and
│                   #   exposure.py (the per-subject exposure ledger); docs/data.md §9
├── live_monitor/   # isolated local HTTP process, panel statistics, and the browser page
├── testing/        # PUBLIC fakes: FakeClock/FakeDisplay/FakeStimulus/Scripted*/EventCollector
│                  # and SortedSpikePublisher, the sorter that lives outside this repo
├── _scaffold/      # the template `alhazen new` renders
├── agent/          # the experiment-building agent: build(), prompts and knowledge/, the
│                   #   bounded drafts, static and sandboxed checks, providers (agent.md)
└── cli/            # new · run · dashboard · validate · rigs · preview · check-rig · sim-sorter ·
                    #   calibrate · report · build
```

Layering is enforced by import-linter (pyproject `[tool.importlinter]`),
top to bottom: `cli` → `agent` → `platform_client` → `rigtests` → `modes` →
`session | testing | analysis` → `training` →
`task` → `live_monitor` → `paradigms | devices` → `core | neural` →
`stimuli | scenes` → `display` → `config | data | _scaffold | plotting` →
`_deprecation`. Imports point only downward; `errors`, `version` and the
shared `_atomic` file writer sit outside the contract. `_deprecation`, the
`@deprecated` decorator, is a single module with a line of its own at the
bottom, so that every layer may import it
while it imports nothing else from alhazen. `neural` shares core's line so
that both the device layer (live, during a session) and
the analysis layer (offline, over the files) can run the same spike detection
and the same map arithmetic without either importing the other. `modes` sits
below `platform_client` and above `session`, which every mode builds or
drives. `rigtests`, the rig testing tasks and the analysis of their runs
(docs/rig-tests.md), sits above `modes`: its tasks hand simulate mode their
simulated subject. `cli` adapts `modes`; the ruler that `--mode measure` and
`alhazen calibrate ruler` both draw lives in `display/ruler.py` so that
`modes` never imports from `cli`. `_scaffold` imports nothing from alhazen but
`errors`, and its line keeps it that way. `agent` (the experiment-building agent behind
`alhazen build`, [agent.md](agent.md)) sits directly under `cli`, which is the only package
that imports it, and nothing loads it until a build is asked for; it uses
`platform_client`'s errors, bundle rules and path safety, renders the starter with
`_scaffold`, and reads `config`, `devices` and `task` for the names and signatures a draft
must match. `platform_client` (what a rig shares with an Experiment Platform: the library
protocol, bundles, sources and upload servers) sits under `agent` and imports
nothing that runs or presents an experiment. The Experiment Platform itself (catalogue,
accounts, machines, the AI assistant and its web app) is the separate `alhazen-platform`
package. It depends on alhazen and adds `alhazen platform ...` through the
`alhazen.commands` entry point group, which `cli/main.py` reads at startup; alhazen
never imports it.

The experiment workspace (`alhazen dashboard`) lives in `cli/workspace.py`
and `cli/dashboard.py`, above the execution layers. It discovers downstream
checkouts by reading config and script files, then supervises each project's
own entry point in a child process. A loopback HTTP server serves the bundled
`cli/assets/` interface, authenticated control requests, bounded log tails,
and media with byte-range support. A workspace stores its project registry
and unique run directories with parameter/rig snapshots and logs. An
experiment that declares its stimuli (`[tool.alhazen] stimuli`) gets its
Preview images from alhazen, `alhazen preview` in the project's interpreter,
rather than from its own `preview.py`: the declaration is read from the
pyproject with `config/experiment.py`, never by importing the experiment,
and drawn by `stimuli/preview.py` in the child. No launcher
HTTP or process bookkeeping enters the trial engine. A rig config's measurements are
`cli/rig_measurements.py`: a store under each config's folder that every
Measure rig report is copied into (from the Rigs page, which runs measure
mode on the config with the dashboard's own alhazen and no experiment, or
from an experiment's Run page when its run ends), drawn by
`assets/workspace_rig_measure.js`. The management pages
(Experiments, General, History) are `cli/workspace_manage.py` and
`assets/workspace_manage.js`; the subjects and experimenters they manage are
`cli/people.py`'s SQLite database in the workspace, the system of record for
those records, with CSV copies derived from it. Sessions keep writing
`participants.tsv` and the rebuildable `experiment.sqlite3` mirror as before;
the workspace reads `participants.tsv` (import, a pre-launch initials check)
and never writes it. The existing `live_monitor/`
package remains the session monitor, with its own pause-only controls. See
[Experiment workspace](workspace.md) for the launch and storage contracts.

The Workspace worker waits for the child to exit before finalizing the run
under the workspace lock. It releases the active run slot under that same
lock even if final history I/O fails. The in-memory record keeps the child's
exit status and a separate finalization error for the dashboard, and the
server logs the error; the on-disk record may still reflect launch time.

Parameter dropdowns read the task's Pydantic schema through an isolated
`cli/workspace_schema.py` subprocess in the project's interpreter. The server
does not import task modules itself. Rig measurement omits task parameters.
The subject's initials are checked on the page and again by the launcher
with the command line's own rule (`config.models.normalize_initials`, whose
sentence `workspace.js` repeats and a test holds equal), then passed as
`--initials`; the run record keeps subject, session and initials for the
history.
`cli/console_break.py` makes a Windows console break — how the workspace stops
a child — raise the same `KeyboardInterrupt` as Ctrl+C, so a stopped session
still tears down; `_run_session` and the workspace server both arm it.
The Rig menu is the command line's rig list (`config/rigs.py`, §12), with the
shared half taken from the *project's* alhazen: registering a project asks its
interpreter which shared rigs it ships, the record keeps their files, and the
workspace merges an `extends` over exactly those files — for the summary, and
for the merged `rig.yaml` a run folder keeps. The child is the project's
alhazen, not the workspace's, so the workspace speaks each child's version:
`--no-dashboard-browser` to one before 1.9 (`no_browser_flag`), and a rig's
pre-1.9 `dashboard:` section, which 2.0 refuses, read as `live_monitor:` by
the check before a launch when the project's alhazen is 1.x and still reads
it (`_as_the_project_reads_it`; `config.loader.validate_rig` is that check).
The same check refuses a Run launch on a development rig (`real_data:
false`) with `alhazen.modes.real_data_refusal` — the rule the command line
applies — naming the menu's collecting rigs (`config.rigs.collecting_rigs`
over the project's shared rigs), before a run record exists; the page only
warns ahead of it, from the merged rig it summarises.

Three placements carry the weight:

- **Devices** sit above core because they need the clock, `Event`, `Screen`
  and the config models — and *nothing below them imports devices*. Only
  `session/builder.py` wires them, which is what keeps the engine and every
  phase hardware-free.
- **Task** sits above paradigms (`Task.make_source` builds schedulers) and
  below session (the runner calls a task, never the reverse) — which is why
  `TrialSetup` and `TrialPlan` live in `task/plan.py` rather than with the
  runner that consumes them. **Training** sits between them: it re-validates
  parameters through the task's own model, and the runner drives it. Nothing
  in `task` knows a curriculum exists.
- **Analysis** shares the session line and imports none of session, task,
  devices or stimuli — so an analysis machine needs no renderer and no device
  SDK, and an analysis can never quietly re-declare what the rig was doing
  (§7).

The live monitor is session infrastructure but runs in a separate spawned
process. The runner publishes replaceable snapshots only between trials and
receives browser commands only while paused, so a slow or closed browser
cannot enter the frame loop or delay a flip.

## 2. The frame loop (`core/engine.py`)

One loop per displayed frame, and the only code that touches the display, the
command source, and the bus:

1. poll experimenter commands (skip / pause / calibrate / quit / manual reward)
2. run per-frame health checks (today one: "is the tracker still recording,
   and still delivering" — §4.3). A check returns None, or a `HealthFault`:
   the reason, and what the device said about it (a bare reason string, the
   1.5.0 shape, is refused since 2.0 with a TypeError naming the check). A
   failed check is a **system fault** — a device stopped,
   which is never the subject's doing — and its reason (`tracker_stopped`) is
   written as the row's `fault`, its words as `fault_detail` (§2.2). A check
   runs every frame, so it must not make a round trip to its device on the
   healthy path. While the trial is still measuring, it also aborts
   the trial: the reserved `ABORTED`, with the same reason as
   `abort_reason`, and the condition is served again. During the **closing
   phase** (the one declaring `must_be_last`, e.g. `TrialFeedback`) it
   aborts nothing: everything was measured before that phase began, so the
   row is flagged, a WARNING is logged, the phase runs to its end, and the
   trial keeps its outcome
3. snapshot inputs into `ctx.inputs` (gaze, converted to centered px)
4. `phase.on_frame(ctx)` draws and decides (CONTINUE / ADVANCE / Outcome).
   A phase whose time is up decides *before* drawing and ends through
   `ctx.end_undrawn` (§2.3): the engine then skips steps 5–10 for it, and the
   next phase is entered and draws this same frame, from step 4, with the
   commands, health checks and inputs already taken
5. draw the rig's `overlay(ctx)`, if any — today, the photodiode patch
6. `display.flip()` — the only moment photons change
7. read the session clock once — the flip's time, which steps 8–10 all
   record — and compute `ctx.dt` (duration of the just-shown frame)
8. feed the FrameMonitor (dropped-frame policy:
   log/warn/mark_trial/recycle_trial/abort_run; at the trial's end its
   `end_trial()` logs one line per trial with drops and, under
   `recycle_trial`, turns a trial that dropped more than
   `max_dropped_fraction` of its frames into the reserved `DROPPED_FRAMES`
   outcome — `completed=False`, so the scheduler re-serves it like a fixation
   break, with the outcome it would have had kept as
   `outcome_before_frame_qa` and the row flagged `fault: dropped_frames` (a
   system fault, §2.2); `max_consecutive_recycles` in a row abort the
   run naming the display. Only a COMPLETED trial can be recycled: one that
   already ended in a fixation break or a pause is being re-served for its
   own reason. **The verdict governs data quality only — never what the
   subject is told or paid.** It arrives after the closing phase has already
   judged the subject's own outcome (`TrialFeedback` sees the pre-QA outcome,
   by design), and `TrialResult` carries the replaced Outcome as
   `outcome_before_frame_qa`, with `response_outcome` resolving to it, so the
   runner pays on the response (§5.3). A correct trial the display recycles
   is shown as a success, paid, and served again; a display fault never
   costs the subject anything. Under every marking policy `n_dropped_frames`
   is `0` on a clean trial, never absent. On a simulated display the policy is stood
   down to `log` at build time — the flip times there measure how accurately
   the host can wait, not whether a panel is holding its refresh)
9. emit the events the phase queued via `ctx.emit_on_flip`, every one
   stamped with the flip's time from step 7 — the photon-honest timestamp.
   Not with the clock read again as each is emitted: by then the bus's
   subscribers (a tracker message, a sync pulse) have run for the events
   before it, and events shown by one flip would carry different, later
   times
10. hand the phase's mid-trial reward requests (`ctx.request_reward`) to the
    reward worker and emit a `REWARD` for each, stamped with that same flip;
    then report every delivery the worker has finished since the last frame
    as `REWARD_DELIVERED` or `REWARD_FAILED`, and every drop a manual reward
    cancelled as `REWARD_CANCELLED`. Neither step waits for the pump (§5.3)

The overlay runs *after* the phase and *before* the flip, so it can see what
that frame queued. That is what lets the photodiode patch mark the exact flip
an event's timestamp refers to.

Invariants the tests pin:

- `TRIAL_START` emits immediately (it precedes every other event in the
  trial); visual events emit only after their flip, and carry that flip's
  time — as do the frame log and the per-frame inputs for that frame.
  Events with no flip of their own (`TRIAL_START`, `TRIAL_END`, `PAUSED`, a
  manual `REWARD`, a drop's end) are stamped as they are emitted.
- Every emitted event mirrors into the trial record as `t_<name>`.
- A phase of duration *d* is on screen for *d*, to the nearest frame: a timed
  phase asks `ctx.time_up` before drawing and ends through
  `ctx.end_undrawn`, and the engine does not flip a frame a phase ended
  undrawn (§2.3).
- Every record carries `fault`: `none` unless a system fault hit the trial
  (`dropped_frames`, `tracker_stopped`) — a value on every row, never an
  empty cell, for the reason `n_dropped_frames` is `0` on a clean trial.
- Phases are dumb: they only touch `TrialContext`, never hardware — which is
  why the whole engine runs against `alhazen.testing` fakes.
- Subscriber exceptions propagate out of `EventBus.emit` (a broken recorder
  or sync line aborts loudly).
- An unverifiable gaze/position is outside every region (the blink rule,
  `CircleRegion.contains(None) is False`).

### 2.1 `InputFrame` — what a phase can see

One snapshot per frame, assembled by the builder's input provider (step 3)
and handed to every phase as `ctx.inputs`. Phases never touch a device; this
is the whole of what they get.

| field | type | meaning |
|---|---|---|
| `gaze` | `tuple[float, float] \| None` | Where the subject is looking, in **centered px, y up**. `None` means unverifiable — a blink, a track loss, or no tracker at all. |
| `keys` | `tuple[str, ...]` | The **subject's** key presses since the previous frame, oldest first. A tuple, not one key: a fast double-press inside a frame must not be silently dropped. Distinct from the experimenter's keys (`core/commands.py`) — different person, different keys, different consequences. |
| `wheel` | `float` | Scroll-wheel movement over that frame, positive up — an adjustment task's knob. |
| `gaze_t` | `float \| None` | When the tracker took the sample behind `gaze`, in **seconds on the session clock**; `None` whenever `gaze` is `None`. A display frame that brings no new tracker sample repeats the previous one *with the same* `gaze_t`, so equal times mean one sample seen twice — a speed computed across it is a false zero — and the gap between two new samples is their real spacing, not the nominal frame period. |

Two rules the fields carry:

- **The conversion happens once.** Trackers report screen px with y growing
  *down*; phases read centered px with y growing *up*. The builder's
  `make_input_provider` closure is the only place that changes. A second
  conversion site is how a task ends up silently mirrored about the
  horizontal midline.
- **`None` passes straight through as `None`.** An unverifiable position is
  never replaced by the last known one, and `CircleRegion.contains(None)` is
  False, so no region ever credits fixation that cannot be verified.
- **A sample keeps its own time.** Every backend stamps `GazeSample.t` on
  the session clock when the sample was taken or first read, never simply
  "now": the EyeLink backend keeps the first-read time for as long as the
  link's newest sample has the same tracker timestamp, and the TRACKPixx3
  reader's time is when it read the device. The provider copies it into
  `gaze_t` untouched — time is not a coordinate, so the one conversion site
  stays the one conversion site.

Fields are only ever **appended**, with defaults, so a phase or a test that
reads one of them is unaffected by the others.

The command source has two reads, and the difference is load-bearing.
`poll()` (step 1, every frame) asks the keyboard only for the keys the
command map binds, because reading a key *removes* it from the queue and the
subject's response keys are read from that same queue later in the same
frame. `poll_raw_keys()` asks for everything, and is called only from the
pause flow — where the session is stopped, nothing else is polling, and the
keys that matter (`space` to resume, `q`/`escape` to quit) are on purpose not
commands.

### 2.2 System faults on the record

Two failures are the rig's, never the subject's, and the engine is where
both are seen: a health check that fails (a device stopped — today the eye
tracker, `tracker_stopped`, step 2) and frame QA's recycle (`dropped_frames`,
step 8). Every row names the one that hit its trial in a single column,
`fault`:

| The trial | `outcome` | `abort_reason` | `fault` | Lost to the fault? |
|---|---|---|---|---|
| nothing failed | its own | — | `none` | no |
| the tracker stopped while it was measuring | `ABORTED` | `tracker_stopped` | `tracker_stopped` | yes |
| the display dropped frames, and frame QA recycled it | `DROPPED_FRAMES` | — | `dropped_frames` | yes |
| the tracker stopped during its closing phase | its own | — | `tracker_stopped` | no |
| the experimenter skipped it | `ABORTED` | `skipped_by_user` | `none` | no — not a fault |

Beside it, `fault_detail` holds what the failed health check said about the
fault, in the device's words — "no new sample from the EyeLink for 58 ms
(limit 50 ms); the Host PC … reports recording ended (isRecording 3,
ABORT_EXPT) …" — so a pulled cable can be told from a Host PC abort
([eye-tracker.md](eye-tracker.md), "When the tracker drops out"). It is only
on a row whose fault a health check reported with a detail; a dropped-frames
row carries its own account in `frame_qa_reason`, and when frame QA's
recycle replaces a closing-phase tracker flag, the detail goes with it. Free
text, for a person: select on `fault`, never on this.

`fault` is on every row, `none` included: a value a reader can select on
(`trials.fault != "none"`), never an empty cell, for the reason
`n_dropped_frames` is `0` on a clean trial. It says which fault *hit* a
trial. Whether that fault *cost the trial its measurement* is a second
question, answered from the row alone by
`core.trial.lost_to_fault(outcome, row)`: `DROPPED_FRAMES`, or `ABORTED`
whose `abort_reason` is its `fault` — the engine writes both from the one
failed check, and that pairing is what tells a tracker abort from a skip.
`TrialResult.lost_to_fault` carries the answer, and an analysis applies the
same rule to trials.csv. What the session does about a lost trial is §5.3.

**A tracker that stops after the measurement.** A stop during the closing
phase — feedback on screen, everything already measured — used to be handled
like any other: the health check aborted the phase. When a measuring phase
had already decided the outcome, the trial kept it, but the feedback was cut
off before it was drawn and the row claimed an `abort_reason` for a trial
that was not aborted. When the closing phase was the one deciding the
outcome — a `LandingCheck` that ADVANCEs into `TrialFeedback(then=...)` —
the finished measurement came back `ABORTED` and was served again. Now the
engine flags the row, logs a WARNING and lets the phase finish, and the trial
keeps the outcome its own phases give it: it is paid, scheduled and counted
by that outcome, and nothing is lost to the fault. The flag stays because
the eye data for the end of that trial is missing, and an analysis of
anything during feedback (a pupil response to the reward) needs to know.

Two faults on one trial — the tracker stopped during feedback, then frame QA
recycled the trial — flag `dropped_frames`, the fault the trial is served
again for; the tracker stop is in the log. A failed health check is always a
device that stopped, never something the subject did, so a check added later
is treated like the tracker's: its reason becomes the row's `fault`.

### 2.3 How long a phase lasts

**The rule.** A phase of duration *d* is on screen for *d*, to the nearest
frame: the next phase's first frame — or, when the phase ends the trial, the
empty frame that takes its stimulus off — appears *d* after the phase's own
first frame. 600 ms at 120 Hz is 72 frames. Every library phase with a
duration, a timeout or a dwell follows it (§5.2), and an experiment's own
phase gets it by calling the same two methods.

| *d* | 60 Hz | 120 Hz | 144 Hz | 165 Hz |
|---|---|---|---|---|
| 600 ms | 36 | 72 | 86 (86.4) | 99 |
| 500 ms | 30 | 60 | 72 | 83 (82.5) |
| 100 ms | 6 | 12 | 14 (14.4) | 17 (16.5) |
| 250 ms | 15 | 30 | 36 | 41 (41.25) |

Until 2.5 every timed phase was one frame longer. The engine runs a frame as
`on_frame` (draw, then decide) → flip, and a phase that compared its clock
with its duration *after* drawing still showed the frame on which the answer
became yes: `ceil(d·hz) + 1` frames — 608 ms for a 600 ms hold at 120 Hz, and
at an exact multiple one more again whenever the clock's floating-point sum
landed a hair short of it. `StimulusResponse` and `ResponseWindow`, which
timed from their own first flip, showed one frame more than that. Events were
always stamped with the real flips, so recorded times were right; the nominal
durations were not.

**The mechanism: decide before drawing, and end without the frame.** Two
methods on the context, and one path in the engine.

```python
# fragment: the shape of every timed phase
def on_enter(self, ctx):
    self._t0 = ctx.clock.now()  # read right after the flip before this phase's first frame

def on_frame(self, ctx):
    if ctx.time_up(self._t0, self._duration_s):  # before anything is drawn
        return ctx.end_undrawn(PhaseAction.ADVANCE)  # or an Outcome
    draw_stimuli(ctx, ["fixation"])
    return PhaseAction.CONTINUE
```

- `ctx.time_up(since, duration_s)` counts the frames flipped since `since`
  *by the clock* — the time since `since` in frame periods, rounded to a
  whole frame — and says whether they have reached `duration_s` in whole
  frames. Asked at the top of `on_frame`, it is True on the first frame that
  would be past the duration, so ending there leaves exactly that many
  frames on screen. `since` is the moment the timed thing could first be
  drawn: the clock read in `on_enter`, which is right after the flip before
  the phase's first frame, or a flip-stamped event's time for something timed
  from an earlier flip (`LandingSample` times its dwell from
  `RESPONSE_ONSET`, the flip just before its own first frame).
- `return ctx.end_undrawn(then)` ends the phase with `then` —
  `PhaseAction.ADVANCE` or an Outcome — without showing this frame. The phase
  must not have drawn anything on it. `end_undrawn` returns `then`
  unchanged, so what `on_frame` returns is what it always returned; the
  context carries "not shown" to the engine, which clears it before every
  `on_frame`. Returning anything other than what it returned is a
  `TypeError`, as is passing it `CONTINUE`.

What the engine does with a frame a phase ended undrawn:

- **No flip for it.** The next phase is entered at once and draws *this*
  frame. Its `on_enter` events, and anything the ending phase queued, flush
  on the flip that shows it — the flip that first shows the next phase, so
  invariant 1 holds. The frame's commands, health checks and input snapshot
  are not taken again: it is one frame, and the keys in it must reach the
  next phase, and the database's frame log, exactly once.
- **An Outcome** ends the measurement as any Outcome does. The closing phase
  (`must_be_last`), when there is one, draws the frame, so feedback follows
  the stimulus with no blank frame between. With none, the engine shows the
  frame empty — the flip on which the stimulus goes off, stamped, fed to frame
  QA and carrying the frame's events like any other — and then blanks the
  display as it always has.

```mermaid
sequenceDiagram
    participant E as TrialEngine
    participant H as HoldFixation (d = 3 frames)
    participant S as StimulusResponse
    participant D as Display
    E->>H: on_enter — t0 = the clock, just after the last flip
    loop frames 0, 1, 2
        E->>H: on_frame: gaze inside; time_up? no — draw the point, CONTINUE
        E->>D: flip, stamp
    end
    E->>H: on_frame: gaze inside; time_up? yes (3 frames since t0) — end_undrawn(ADVANCE), nothing drawn
    Note over E,D: no flip: the same frame, its inputs reused
    E->>S: on_enter — queues STIM_ON
    E->>S: on_frame: draw the target, CONTINUE
    E->>D: flip — STIM_ON stamped 3 frames after the hold's first flip
```

**Rounding: the nearest frame, half a frame up.** A duration becomes
`round(d / frame period)` whole frames, a value exactly half-way taking the
longer count. `Duration.n_frames` uses the same function
(`config.models.whole_frames`), so a phase given `Duration.seconds(hz)` lasts
exactly `Duration.n_frames(hz)` frames. "The next frame" (at least *d*) was
the alternative; it loses on two of the three things durations are for:

- *An exact multiple must come out exact on a real rig.* The frame period is
  the **measured** refresh rate, which is never exactly the nominal one: at
  120.01 Hz, 600 ms is 72.006 frames and "the next frame" makes it 73; at
  119.99 Hz it makes it 72. Flip stamps jitter by tens of microseconds as
  well. Nearest puts the decision half a frame away from every whole number;
  "the next frame" puts it on the whole number, where noise decides.
- *A foreperiod's jitter wants no bias.* `HoldFixation` draws its duration
  from a uniform range so that the go cannot be timed. Rounding each draw to
  the nearest frame keeps the realised durations centred where they were
  drawn; "the next frame" moves every one later, by half a frame on average.
- *A response timeout wants the whole of it*, and that is the case for "the
  next frame": a timeout that is not a whole number of frames can be cut by
  up to half a frame. That is accepted, because the rounding is not the
  larger loss. Input is read once per frame, at its start, so the last input
  a phase can see is the one read at the start of its last frame on screen;
  a response made during that frame is read after the stimulus has gone (see
  below). A response window that must count every response up to *T* with
  nothing on screen past *T* is more than a frame-locked display can give;
  ask for *T* plus one frame.

Half up because the two counts are equally near and the longer one is never
short of what was asked. It matters more often than it looks: at 165 Hz every
odd multiple of 100 ms is exactly half-way (500 ms is 82.5 frames), and the
rounding half to even that `Duration.n_frames` used before gave 82 frames for
500 ms and 116 for 700 ms.

**What a phase still sees on its last frame.** The time-up check runs on a
frame whose inputs have been read, and the phases that measure a hold or a
response look at those inputs first and only then ask about the time. So:

- a hold is verified up to the start of its last frame on screen, as before:
  a break read on the time-up frame is a break, not a pass (the blink rule);
- a response is counted when it is read by the time-up frame — up to one
  frame before the timeout. Before 2.5 it was counted up to the timeout, with
  the stimulus up two frames past it. `rt_ms` is measured as before.

**Dropped frames.** Frames are counted by the clock, not by calls: a flip
more than half a frame late — the line frame QA's default tolerance draws —
counts as the frames it took. A phase with a dropped frame inside it still
ends on time, one frame shorter. One whose own first flip is late ends on
time too, because `since` is the flip *before* its first frame: it absorbs
the late flip, and the trial keeps its schedule. A late flip of the next
phase's first frame stretches this phase's last frame; nothing a phase does
can prevent that, and frame QA records it.

**The simulated display and its clock.** On simulated time — `FakeClock`
with `FakeDisplay`, or a `SimulatedDisplay` handed the clock's `advance`
(`build_session(clock=FakeClock())`) — every flip is exactly one frame, so
every count is exact and the same on every machine. A `SimulatedDisplay`
paced against real time behaves like a panel: a late flip is a drop, and is
counted by time. An unpaced one (`frame_period_s=0`) flips as fast as the
host allows, so a timed phase shows as many frames as fit and ends when real
time reaches its duration, as it always did.

**Where the frame period comes from.** The engine sets
`ctx.frame_period_s` at the start of every trial: the frame monitor's
expected period — the measured refresh rate, which every session wires — or,
in an engine built without a monitor (a test), the display's own
`frame_period_s` (`FakeDisplay` and `SimulatedDisplay` report one). A context
that has neither — a phase stepped by hand in a test, with no engine — is
refused by `time_up` with a `ValueError` saying to set `ctx.frame_period_s`
(since 3.0; from 2.5 to 2.x it fell back to `ctx.dt` with a
`DeprecationWarning`).

**What does not change.** One clock: `time_up` reads `ctx.clock`, the
session clock. Events stamped on flips: nothing is emitted except after a
flip, and a phase's entry event lands on the flip that first shows it,
carried frames included. `ctx.dt` is still the measured length of the frame
before. Frame QA sees every flip and only flips: a frame not shown is not a
skipped vsync, because the next phase draws in the same frame time. Phases
that end on a condition — gaze arriving or leaving, a key, a commit, an eye
that settles — still show the frame on which they saw it; only time ends
changed. `FrameSequence` counts frames, not time, and already showed exactly
its `n_frames`.

**An experiment's own phase** gets the rule by moving its time check to the
top of `on_frame` and ending through the context:
`if ctx.time_up(self._t0, d): return ctx.end_undrawn(then)`, with
`self._t0 = ctx.clock.now()` in `on_enter`. A phase that keeps checking after
drawing keeps the old, one-frame-longer timing and nothing else changes for
it; a phase that subclasses a library phase inherits the rule.

Alternatives weighed, and why not:

| Alternative | Why not |
|---|---|
| A helper that decides one frame ahead ("will the flip after this one be past my time?"), with no engine change | It has to predict the next flip from the nominal period, and the phase is gone before the input it should check last arrives: a break in a hold's final frame would reach `StimulusResponse` as a 0 ms saccade instead of a break. |
| A new return value (`PhaseAction.ADVANCE_UNDRAWN`, or a wrapper around the Outcome) | Everything that runs or wraps `on_frame` would have to learn it: a subclass that inspects `super().on_frame()`, a test that steps a phase by hand. The mark on the context leaves every return value as it was. |
| Timing from the phase's own first flip (its onset stamp) | Unknown until that flip, so the first frame cannot be decided, and a phase stepped by hand has no flips to read. The flip before the first frame is known in `on_enter`, and differs only when the first flip is late. |
| "The next frame" rounding | Above: exact multiples become a coin toss on a measured refresh rate, and every jittered foreperiod moves half a frame later. |
| A grace frame for response windows (the stimulus off at *T*, one more input read after it) | The trial ends a frame later, and when the response hands over to another phase (the landing) the target blinks off for a frame. |

### 2.4 Frame and trial timing

Every time below is the session clock read right after `flip()` returned:
when the swap was done, not when the panel lit. Only a photodiode says when
the panel changed (§7.3).

**The first timed phase.** A phase counts from the flip before its first
frame (§2.3). The trial's first phase has no flip before it: its `since` was
the moment the trial was assembled, somewhere inside a refresh, so the same
duration lasted N or N+1 frames depending on where that moment fell. It now
counts from its own first flip, and lasts the same number of frames on
every trial. The row carries that flip as `t_first_flip`.

**The flip that takes a stimulus off.** A trial that ends on a drawn frame (a
response, a fixation break) is followed by a blank flip. That flip is now
stamped (`t_display_blank`) and is a frame interval like any other: it
closes the last drawn frame, which frame QA did not measure before. A trial
whose last phase ran out of time undrawn stamps the empty frame that
replaced the stimulus.

**Moving stimuli.** `draw_stimuli` hands a stimulus `ctx.frame_dt(key)`: 0
on the first frame it is on the screen, the measured time since the last
flip after that. A stimulus carried from one phase into the next keeps
moving; one that left the screen for a frame starts again from its state at
that time, with no jump. A phase that calls `stimulus.update` itself keeps
whatever it did.

**Frame QA.** A flip later than `tolerance` allows is a late flip; the
refreshes it skipped are missed refreshes. One 100 ms stall on a 120 Hz
panel is one late flip and eleven missed refreshes. `frame_qa.count` says
which the budgets (`max_dropped_fraction`, `max_dropped_per_trial`) are
counted in:

| `count` | Counted | Fraction of |
|---|---|---|
| `missed_refreshes` (default) | refreshes that passed with no new frame | the refreshes the trial spanned |
| `late_flips` | flips that came late, however late (what was counted before) | the trial's flip intervals |

The row has both: `n_dropped_frames` (late flips, as before),
`n_missed_refreshes` and `longest_frame_interval_s`.

**The frame period.** After the short refresh check (`display.warmup_flips`),
the display is flipped `display.refresh_measurement_flips` times (240) and
the period is the span of that run over the refreshes it covered. A missed
refresh in the run is counted and does not lengthen the period.
`session.json` keeps the result under `display_timing`: `source`
(`frame_period_measurement`, or `refresh_rate_check` when the display cannot
time its flips or the count is 0), `refresh_rate_hz`, and `measured` with
the period, the standard deviation, shortest, longest and median interval,
the missed refreshes and the `time_base`. A rate outside
`refresh_tolerance_hz` of the rig's is refused before the session, as before.

**Foreperiods.** `HoldFixation(foreperiod=Foreperiod(...))` draws the hold
from a named distribution:

| `kind` | Fields | Drawn |
|---|---|---|
| `fixed` | `duration_s` | that duration |
| `uniform` | `min_s`, `max_s` | uniformly between them |
| `exponential` | `min_s`, `max_s`, `mean_s`, `at_max` | `min_s` plus an exponential with mean `mean_s`: a flat hazard up to `max_s` |
| `list` | `values_s` | one of the values, each equally likely |

`at_max` has no default, because the two answers are different experiments:
`clip` shows `max_s` for every draw past it (the hazard is flat until
`max_s`, where the remaining probability sits), `redraw` draws again (no
pile at `max_s`, and a hazard that rises towards it). `duration_s` and
`jitter_s` still work and mean what they did: fixed, or uniform within
± `jitter_s`. The row records the draw (`hold_duration_s`), the draw in
whole frames (`hold_duration_frames`) and what was shown
(`hold_duration_shown_s`: first flip of the hold to the flip that ended it,
a missed refresh included).

**The inter-trial interval.** The params' `iti` is counted from the trial's
`TRIAL_END`, so writing the row and paying the reward happen inside it and
the gap between trials is the interval. Each row has `iti_s` (what was to be
waited after the trial, any timeout included), `iti_error_timeout_s` and
`iti_before_s` (the gap that came before the trial, `TRIAL_END` to
`TRIAL_START`, as the clock measured it; absent on the first trial and after
a pause or a break). Work between trials that outlasts the interval does not
stop the session: the next trial starts at once, the log says so, and
`iti_before_s` holds the gap there was. Two params fields change this:

- `iti_timed_from: after_bookkeeping` starts the wait after the row is
  written, as before this change.
- `iti_error_timeout: {duration: {ms: 2000}, after: incorrect}` adds time
  after an error. `after` is `incorrect` (completed, not a success),
  `not_completed`, or `incorrect_or_not_completed`, and must be given. A
  trial lost to the rig, skipped or paused is never an error; a trial frame
  QA recycled is judged on the outcome it had.

The interval is a wait on the host's clock, not a count of frames: the next
trial's first flip comes at the first refresh after it.

**Checking it without a rig.** `alhazen.testing.VsyncDisplay` flips on a
refresh grid whatever moment the flip is asked for, so a test can start
trials anywhere inside a refresh and count frames
(`tests/unit/test_frame_and_trial_timing.py`). On a rig, the check is a
photodiode over the patch: 200 trials of a 100 ms first phase started at
jittered times, every interval the same number of frames. That has not been
run.

**Migrating.**

- A first phase that lasted N or N+1 frames lasts N.
- Frame-QA budgets count missed refreshes. A trial with long stalls is
  recycled or aborted sooner than before; `frame_qa.count: late_flips`
  restores the earlier count. The blank flip at a trial's end adds one
  interval to `frames.csv` and to the trial's count.
- The session's frame period comes from the 240-flip measurement, about 2 s
  longer at startup on a 120 Hz panel.
  `display.refresh_measurement_flips: 0` restores the short check alone.
- A moving stimulus drawn through `draw_stimuli` is one frame of motion
  behind where it was on every frame: its first frame shows its start.
- The gap between trials is `iti`, where it was `iti` plus the time the
  bookkeeping took. `iti_timed_from: after_bookkeeping` restores that.
- Runs written before this read as they did. The new columns and
  `display_timing` are absent from them.

## 3. Experiment-declared vocabulary

The generalization at the heart of the package:

- **Events** are declared names (`EventSchema(("STIM_ON", ...))`), validated
  at emit time; `TRIAL_START/TRIAL_END/REWARD/PAUSED/RESUMED` are reserved.
- **Outcomes** are declared per task (`outcomes(CORRECT=dict(completed=True,
  success=True), ...)`); the framework interprets only `completed` (which
  drives scheduler re-queueing) and reserves `PAUSED`, `ABORTED` (the
  experimenter's skip, or a device health check that failed) and
  `DROPPED_FRAMES` (frame QA's recycle).
- **Trials** are assembled by the experiment's `build_trial(TrialSetup) ->
  TrialPlan(phases, stimuli, regions, record)`; derived measures come from
  the experiment's `score(record)` hook, never from the engine.

All four arrive together on one `Task` subclass (§5), which
`build_session(task=...)` reads them from.

## 4. The device layer

One protocol per device class, at least one real backend, one simulated, and
— where a test needs to *drive* the device — one deterministic double. Vendor
SDKs are imported inside the method that needs them, so `import alhazen` and
the whole default test suite work with none of them installed.

| Protocol | Backends | Notes |
|---|---|---|
| `EyeTracker` | `eyelink`, `viewpixx`, `mouse_sim`, `scripted` | screen-px gaze on the session clock; Host-PC overlay where one exists; the native recording landed in the run directory at teardown |
| `RewardDispenser` | `nidaq`, `datapixx`, `simulated` | pulse train (n, width, gap); NI-DAQ waveforms end at 0 V. DATAPixx3 uses a DOUT (`dout<N>`) or DAC (`dac<N>`) gate and returns to its configured rest level; only a DOUT gate excludes DATAPixx3 sync. For a task that asks for reward mid-trial, `QueuedReward` wraps the backend and runs every delivery on one worker thread (§5.3); `alhazen.testing.ScriptedReward` holds and fails deliveries on the test's say-so |
| `SyncOutput` | `nidaq`, `datapixx`, `simulated`, `none` | one digital line per configured event name |
| `SpikeSource` | `spikeglx`, `simulated` | live threshold-crossing spikes on the session clock, drained between trials; a background fetch thread whose faults re-raise on the session's own thread. The simulated backend fires to a configured stimulus event from ground-truth receptive fields, so a live analysis runs — and is asserted on — with no probe in any brain ([live-spikes.md](live-spikes.md)) |

`scripted` is test-only and is rejected by *both* `build_session` and
`check-rig` with a `ConfigError`: a rig YAML has no way to supply a gaze
trajectory, so naming it there is a broken config, and a session that "ran"
on replayed gaze would be worse than one that refused to start.

### 4.1 Calibration graphics, written here rather than vendored

pylink runs calibration by calling back into a display object the host
program supplies (draw a target here, take this camera-image line, what keys
were pressed). SR Research publishes an example implementation of that
callback surface; alhazen does not vendor it, because that file is
**GPL-2.0-or-later** and this package is MIT — a licence mix that would
propagate to every experiment installing it.
`devices/eyetracker/calibration.py` is alhazen's own implementation against
the same documented interface.

It is split so the interesting parts are testable with no SDK at all:
assembling the camera image, drawing crosshair overlays into it, and
translating key names and colour indices are plain functions with unit tests.
Only the thin `pylink.EyeLinkCustomDisplay` subclass needs the real SDK, and
it is defined inside `make_calibration_graphics()` because subclassing needs
pylink at class-definition time. Beeps are generated tones — alhazen ships no
sound assets, and a machine with no working audio still calibrates.

`doTrackerSetup()` is pylink's loop, and alhazen runs its calibration
inside it, on the one link and the one thread. At every `get_input_key()`
`EyeLinkTracker` reads the tracker's mode, result code and text
(`devices/eyetracker/eyelink_result.py`, `ResultReader`, code and text kept
apart), takes the keyboard's SPACE / BACKSPACE / ESC and the live monitor's
Resume / Back / Pause as the walk's commands (`set_command_source`, the
same path the TRACKPixx3 walk reads), and asks `CalibrationDrive`
(`devices/eyetracker/eyelink_drive.py`) for the one key to return as
`pylink.KeyInput`: start the calibration, take or step back a target,
accept the fit after the last one, leave. The target callbacks tell the
drive what the tracker drew and erased. The result is what the drive saw
(a fit, abandoned, refused, left early, link lost), with the tracker's code
and text as evidence; `session/eyetracker.py` then validates a fit like any
tracker's. Operator detail:
[docs/eye-tracker.md](eye-tracker.md#calibrating-an-eyelink).

### 4.2 How a device reaches the engine

The engine has no device imports. `build_session` turns each device into a
narrow hook or a bus subscriber, and the runner owns their lifecycle:

```mermaid
graph TB
    RIG["rig.yaml<br/>devices: eyetracker / reward / sync"] --> B["session/builder.py<br/>build_devices + validation"]
    B --> TRK["EyeTracker"]
    B --> RWD["RewardDispenser"]
    B --> SNC["SyncOutput"]
    TRK -->|"get_gaze() → screen→centered px"| IP["engine: input_provider"]
    TRK -->|"is_recording() · recording_fault()"| HC["engine: health_checks"]
    TRK -->|"start/stop_trial, overlay, shutdown"| RUN["SessionRunner: lifecycle"]
    RWD -->|"deliver(pulses)"| MR["engine: on_manual_reward ('r' key)"]
    RWD -.->|"mid_trial_reward tasks only:<br/>wrapped in QueuedReward"| QR["engine: reward_requests<br/>(submit / completed / wait_idle)"]
    TRK -->|"send_message()"| SUB1["bus: TrackerMessageSubscriber"]
    SNC -->|"pulse(line)"| SUB2["bus: sync subscriber"]
    BUS["EventBus"] --> SUB1
    BUS --> SUB2
    BUS --> REC["bus: DataRecorder → events.csv"]
    PD["PhotodiodeConfig"] --> OV["engine: overlay(ctx) → PhotodiodePatch"]
```

Bus subscription order is fixed: **tracker messages → sync pulses →
recorder**. No subscriber depends on another's side effects, so the order is
not behaviorally load-bearing; it is kept fixed so the two hardware paths
(which can fail and abort the emit) run before the in-memory bookkeeping.

Two coordinate rules that only bite in analysis if broken:

- Trackers report **screen px, y down**; phases read **centered px, y up**.
  The conversion lives in exactly one closure (`make_gaze_input_provider`),
  reused by the test harness rather than reimplemented.
- `get_gaze() → None` (no sample, track loss, or an EyeLink `MISSING_DATA`
  sentinel — a blink is *data saying "no eye"*, not missing data) passes
  through as `None` and is therefore outside every region.

### 4.3 One trial's device lifecycle

```mermaid
sequenceDiagram
    participant R as SessionRunner
    participant T as EyeTracker
    participant E as TrialEngine
    participant B as EventBus
    R->>T: draw_host_overlay(cross + region boxes)
    R->>T: start_trial(i, "attempt n")
    R->>E: run_trial(ctx, phases)
    loop every frame
        E->>T: is_recording() · recording_fault()  (health check)
        E->>T: get_gaze()      (input provider)
        E->>B: emit queued events after the flip
        B->>T: send_message(text)
    end
    E-->>R: TrialResult
    R->>T: stop_trial()   (finally — however the trial ended)
```

The overlay comes before the recording because an EyeLink's Host PC draws
only while offline (`EyeLinkTracker.draw_host_overlay`, which also ends each
command with its color). A session that fails with a trial's picture on the
live monitor and no row for it sends that picture once more, marked
`failed` with the number of completed trials and the error
(`SessionRunner._unfinished_trial`), so the Trial view does not show it as
running.

A tracker that stops recording mid-trial fails the health check: the engine
aborts the trial (`ABORTED`, `tracker_stopped`, and the tracker's words as
`fault_detail`) and the runner pays it the task's fault reward and serves it
again — or, in the trial's closing phase, the row is only flagged (§2.2;
§5.3, "System faults").

**Two questions, because one is not enough.** `is_recording()` is a flag
the backend keeps from `start_trial` to `stop_trial` — `procedures.py` reads
it to know whether a segment is already open — and it asks the device
nothing, so on its own it cannot see a recording that died in between. The
EyeLink and TRACKPixx3 backends also answer `recording_fault()`, an optional
capability (`devices/eyetracker/protocol.py`) that the builder's health
check calls when a tracker has it:

- **stale samples** — the newest sample not replaced for
  `eyetracker.max_sample_gap_ms` (50 ms on an EyeLink, 100 ms on a
  TRACKPixx3 by default). A blink is a sample saying "no eye", with a
  timestamp that still advances, so it never reads as one;
- **the device asked** — the EyeLink's `isRecording()`, only once the samples
  are stale, to say why; the TRACKPixx3's reader thread asking every half
  limit whether free-run sampling still feeds the session's buffer, and
  whether the register read failed — its live gaze report and its recorded
  samples are separate paths, and the first carries on when the second stops.

The healthy path costs no device round trip — the EyeLink reads pylink's
local link buffer, the TRACKPixx3 reads what its reader thread keeps current
— which is what lets it run every frame at 120 Hz ([eye-tracker.md](eye-tracker.md),
"When the tracker drops out", has the per-backend table and the rig
verification checklist).

**After a dropout.** Once `recording_fault()` has reported, the backend
remembers it until the next `start_trial`. Meanwhile a device that refuses
the stop at the trial's end, or the messages the dropout is followed by
(its `TRIAL_END`, the fault reward's `REWARD`), is logged rather than raised
— raising there, in the runner's `finally` or inside the engine's own
bookkeeping, would lose the trial's row over a failure the dropout already
explains. The next trial's `start_trial` is where the tracker is found to be
back or not: it re-opens the recording (the TRACKPixx3 also restarts a gaze
reader that died, once the device answers again, and re-arms a recording it
finds stopped), and a device that is gone raises a `TrackerError` naming the
rig and what the previous trial died of, which ends the session with its data
saved. A device that answers but keeps dropping out stops the session at the
pause screen after `eyetracker.max_consecutive_dropouts` trials in a row
(§5.3, "System faults").

`stop_trial()` is idempotent and guaranteed by a `finally`: a tracker left
believing it is still recording writes the next trial's samples into this
trial's segment. At teardown the runner adds `tracker.shutdown(...)`,
`sync.close`, `reward.close` — before the manifest is written, so the
retrieved recording is covered by it, and each as its own step, so one
device's failure never prevents another's release. Only the run directory and
the base name in that path are a promise; the suffix belongs to the backend
(§4.7). A build that fails before there is a runner releases the same devices
itself, by the same one-failure-never-blocks-another rule (§9, the live monitor's
guard). A recording a backend cannot hand over is a failed step, never only a
log line: an EyeLink whose link is down at teardown raises a `TrackerError`
naming the EDF left on its Host PC, and the run is recorded as `failed` —
in the database, in the saved live monitor and in `session.log`'s closing
`session end: FAILED in teardown` line. Both real backends release their
device in a `finally`, whatever else failed.

**Reward policy is not here.** Inside a trial the device layer is reached two
ways. The experimenter's manual-reward key: the engine delivers, *then* emits
`REWARD{manual: true}` — in that order, because an event claiming a reward
the pump never gave is a lie in the data. (For a task with mid-trial reward
the key cancels every drop still queued and is delivered next, §5.3.) And,
for a task that declares `mid_trial_reward`, a phase's `ctx.request_reward`,
which the engine hands to the reward worker after the flip (§5.3). Between
trials the runner waits for that worker to go idle (`engine.settle_rewards`)
*inside* the tracker's recording segment, so the eye data covers the last
drop's whole delivery, and before it pays the outcome. Teardown settles once
more — as its own step, before the recorder writes — for a trial a quit or a
fault cut short, and `reward.close` then joins the worker before releasing the
device.

### 4.4 Config that names events

`sync.event_lines` and `display.photodiode.events` are keyed by the
*experiment's own* event names, so they can only be validated against its
`EventSchema` — which is why that check lives in `build_session` and fails
loudly there, naming the offending key and the declared vocabulary. An
unvalidated typo would surface as a TTL pulse that silently never fires.

### 4.5 The photodiode patch

Every software timestamp is taken right after `flip()` returns: a claim about
when photons changed, not a measurement. `PhotodiodePatch` (installed as the
engine's overlay) turns white on exactly the frame whose flip carries a
configured event — the same flip that stamps the event and fires its sync
pulse — so a diode taped over the corner, a TTL line, and the recorded
timestamp all refer to one instant. It is drawn on *every* frame, white or
black, so the corner's mean luminance is constant. On a simulated display it
records its white/black trace into `states` instead of drawing.

### 4.6 `alhazen check-rig`

`check_rig(rig, pulse)` returns one `CheckResult` per component (config,
monitor, data_root, eyetracker, reward, sync, recording, spikes); the CLI
prints them and exits 1 if any failed. Every check runs even after one fails — whoever came to check the
whole rig wants the complete picture from one invocation. It constructs the
*same* backend objects a session would (`make_tracker` / `make_reward` /
`make_sync`), so a clean check predicts a working session instead of
exercising a parallel code path. With `--pulse` it fires one 50 ms reward
pulse and one pulse per mapped sync line, because constructing a backend only
proves the SDK imports. It never opens a window, and says so rather than
implying the display was verified.

A real eye tracker gets one step more than a connect: the **dropout test**.
check-rig opens a recording segment as a trial does, polls the session's own
health check (`make_tracker_health_check`) at 120 Hz for a second — nothing
may be reported — then stops the recording through the SDK behind the
session's back (`simulate_dropout`: the EyeLink's `stopRecording()`, the
TRACKPixx3's `TPxDisableFreeRun()`) and times the report. A stop that is not
reported within `max_sample_gap_ms` plus 50 ms, or a check that fires on
normal recording, fails the line. The record keeps the limit, the longest
gap seen while recording normally, the check's measured per-frame cost, the
latency and the tracker's own words ([eye-tracker.md](eye-tracker.md),
"Checking it before a session").

Each check also carries `evidence`: what that device did, in numbers. `ok`
answers "may the session start" and is gone as soon as the terminal scrolls;
the evidence is what makes today's checkout comparable with last week's, and
`session/checkout.py` writes it to a file the caller names (JSON, plus a
readable rendering beside it) on every run, passing or failing. It is
deliberately not a gate: a record that could fail a rig would be a second,
quieter set of thresholds living in a file nobody reads.

One check depends on something no repository here contains: `sorted_stream`
spikes come from a real-time sorter, somebody else's program on somebody
else's machine, so `FAIL spikes` was the one line an experimenter could not
have seen before the morning it mattered. `testing/sorter.py` closes that
gap — it publishes the `docs/live-spikes.md` contract (and, under `fault`,
each of the ways that contract gets broken), so the whole checkout including
its failures is rehearsable against `examples/rig-rehearsal.yaml` with no
hardware. It belongs in `testing/` rather than `devices/` for the same reason
`FakeDisplay` does: it is the *other side* of a seam, not a backend a session
ever constructs.

### 4.7 Two eye trackers behind one seam

`eyetracker.backend` selects between them and nothing else in a config
changes. What differs is entirely behind `EyeTracker`, and is worth naming
because the two devices are not the same shape of thing.

| | `eyelink` (SR Research) | `viewpixx` (VPixx TRACKPixx3) |
|---|---|---|
| Where it lives | a separate Host PC on the tracker subnet | a camera inside the display chassis, on the DATAPixx3 |
| Native recording | an EDF the Host PC writes to its own disk, retrieved at teardown | samples in the DATAPixx3's RAM ring buffer, drained to CSV by this machine |
| Gaze frame | screen px, y down | **centered px, y up** — converted once, in the backend |
| "No eye" | coordinates set to `-32768` | coordinates parked at `±9000`, or NaN |
| Eyes | tracker reports which one; binocular ties break to left | always binocular; `eyetracker.eye` picks `left`/`right`/`average`: the subject's eye once the rig sets `camera_left_is`, the side of the camera image until then |
| Calibration | `doTrackerSetup()` runs it on the Host PC, after alhazen's guide screen | alhazen shows the guide, draws the target grid in the session window with a live "eyes:" line read from a register cache it refreshes itself, samples a pulsating target at its minimum size, and fits from it; the result has a record for each calibrated eye, read by the session or not |
| Calibration state | the Host PC's | read from the device at `configure()` and after each `calibrate()`; **the gaze report is a calibrated read**, NaN without one, so `get_gaze()` is gated on it, `gaze_status()` says whether it was the calibration or the eye that was missing (the raw eye vectors are read beside the calibrated positions to tell), and the runner pauses before trial 1 with that reason. The device keeps a calibration across runs; the log says so at `configure()` |
| Validation, drift correction | `devices/eyetracker/procedures.py`, the same on both: generic over `get_gaze()`, results on the live monitor ([eye-tracker.md](eye-tracker.md)) | |
| Background | the calibration, the validation and a task's trials are drawn on the one window, cleared to `WINDOW_BACKGROUND` (`display/psychopy_backend.py`) at every flip | |
| Camera image | on the Host PC's own screen | read through `camera_frame()` into the live monitor's *Eye tracker* group while paused, with the frame's grey levels (`grey_levels()` in `devices/eyetracker/trackpixx_setup.py`: image mean, pupil and iris ring per eye, 0 to 255) computed on the pixels already read |
| Messages | written into the EDF, which then carries its own alignment | written to a sidecar CSV stamped on **both** clocks, because nothing can be written into the sample stream |
| Dropout detection | the newest link sample not replaced for `max_sample_gap_ms` (50 ms); `isRecording()` asked once it is, to say why | the gaze reader dead, or stalled past `max_sample_gap_ms` (100 ms); the reader asks the device every half limit whether free-run sampling still feeds the session's buffer |
| Operator overlay | drawn on the Host PC's eye image | none — the only surface the device can draw on is the subject's screen |

The Workspace reads the experiment's `configs/calibration.yaml` with the same
loader as `--calibration-preset`. The session resolves the selected preset
into the rig's `eyetracker.calibration_target` before constructing the
tracker and snapshots the effective target settings. The shared presenter
uses those settings for calibration and validation on both backends.

Workspace Run settings dialogs edit drafts independently of the launch
form. Applying a draft for one run uses the existing task and rig snapshot
paths. A temporary calibration target is embedded in the run's rig copy.
Named task copies are YAML files under `configs/task-presets/`, keyed by
task and label, so they stay with the experiment and require no edit to
`run.py`. Task settings are validated by the task's parameter model in
the experiment's interpreter. Rig copies use the machine's config store.

Two consequences are load-bearing rather than cosmetic:

- **The buffer is drained every trial**, not once at teardown. The DATAPixx3's
  buffer is a fixed-size ring, so a session longer than the ring silently
  overwrites its own oldest samples — and looks completely normal doing it.
- **A ViewPixx run directory holds no EDF.** It holds `<base>_gaze.csv` (the
  samples, in VPixx's own format) and `<base>_gaze-messages.csv` (device
  clock, session clock, text). The second file is what the EDF gets for free:
  without it there is nothing relating the sample timestamps to anything else
  in the session.

## 5. The task layer

### 5.1 One Task per experiment task

```python
class SaccadeTask(alhazen.Task):
    name = "saccade-to-target"          # lowercase, filename-safe
    events = EventSchema(("STIM_ON", "SACCADE_ONSET", "LANDED"))
    outcomes = outcomes(CORRECT=dict(completed=True, success=True))  # ...and the rest
    params_model = SaccadeParams        # pydantic; validated before it is used
    reward = RewardPolicy(by_outcome={"CORRECT": RewardPulses(n_pulses=2)})
    mid_trial_reward = False            # True: phases may call ctx.request_reward (§5.3)

    def conditions(self, rng): ...      # default: one nameless condition
    def build_trial(self, setup): ...   # the one method every task writes
    def score(self, record): ...        # default: identity
    def instructions(self): ...         # what the subject reads first; None: nothing, on purpose

    @classmethod
    def default_params(cls): ...        # the params file when no --params is given
    @classmethod
    def params_hook(cls, params, args): ...  # params derived from the invocation
```

The declarations are checked in `__init_subclass__`, at class-definition
time: a task missing its outcomes is a programming error the author should
meet while writing the file, not with a subject waiting. `make_source` reads
a `SchedulerConfig` from the params (§5.4) unless the task overrides it, and
`build_session(task=...)` fills in name, params, events, trial builder,
scheduler, score, reward policy and the subject's instructions — while the
explicit parameters still work and still win when both are given, which is
what a test overriding one piece of a real task needs.

#### What the subject reads first

A session can be started four ways — `alhazen run --task`, an experiment's
`run.py` (`run_experiment`), `build_mode_session` and `build_session(task=...)`
— and the task is the one thing all four are handed. So the wording shown
before trial one is the task's own: `instructions()` returns the text, and
`build_session` asks for it once, after a curriculum has set the stage's
params (the text may quote them) and before the run directory exists (a
missing file fails without leaving an empty run behind). Before this, only
`run.py` was handed the wording, and a real session started with
`alhazen run` showed the subject nothing.

```mermaid
flowchart LR
    AR["alhazen run --task"] --> RS["cli dispatch<br/>(_run_session)"]
    RP["run.py<br/>run_experiment()"] --> RS
    RS --> BMS["build_mode_session(mode)"]
    OWN["an experiment's own<br/>test or script"] --> BS
    BMS --> BS["build_session(task=...)"]
    BMS -. "run mode, and the task<br/>never said" .-> W["WARNING, and a line<br/>before trial one"]
    BS --> Q{"instructions=<br/>given?"}
    Q -- "yes: run.py's own,<br/>or an example's" --> T["that text"]
    Q -- "no" --> TI["task.instructions()"]
    TI --> T
    T --> G{"_start_gate"}
    G -- "run, test:<br/>a real display" --> SP["waits for SPACE<br/>(ESC cancels)"]
    G -- "simulate:<br/>a real display" --> AU["shown for 2 s,<br/>then starts by itself"]
    G -- "a simulated display" --> LG["logged,<br/>starts at once"]
```

The method has three states, and they are told apart without calling it:

| the task | the session | `--mode run` |
|---|---|---|
| returns text | shows it | — |
| returns `None` | shows nothing: the task has declared it has none (an animal subject) | — |
| does not override it | shows nothing, as every task did before the hook existed | logs a WARNING naming `instructions()`, and prints and records `instructions: none — …` before trial one |

The third state exists so that a task that *forgot* is never mistaken for
one that *decided*. Only run mode warns — a pilot is run mode with a shorter
params file — because it is the session a subject actually sits through;
test mode rehearses whatever the task declares, and simulate has nobody to
read anything. A shared base class that returns `None` declares it for every
task under it. Returned text is checked when the session is built: a
non-string (a `Path` instead of the file's contents) is a `TypeError`, and
empty text a `ConfigError`, because shown it would be a blank screen waiting
for SPACE. A value written where the method belongs (`instructions = "..."`)
is refused when the class is defined.

An explicit `instructions=` — to `build_session`, `build_mode_session` or
`run_experiment` — still works and takes precedence over the task's, and
`instructions=""` turns the screen off whatever the task declares. What
decides the gate after the text is `session/builder.py` `_start_gate`, a
function of the display kind and `auto_start` alone, so the rule is pinned by
tests without a renderer.

#### Where a session's params come from

An installed package's entry point names the Task class and nothing else, so
`alhazen run --task` used to know nothing but the class: with no `--params`
it ran the params model's defaults — for one experiment 432 trials of a
576-trial design — and it could not start a task whose scheduler needs to
know who and which session, which only `run.py`'s `params_hook` could tell
it. Both now live on the class, as classmethods because they decide the
params the task is built with and so run before it exists
(`__init_subclass__` refuses them written as ordinary methods or as values):

- `default_params()` returns the task's params file — absolute, or relative
  to the file the method is written in, never to the working directory. A
  path that names no file is a `ConfigError` naming it, and nothing runs:
  the model's defaults are not the experiment, so they never stand in for a
  file the task declared. `None` (the default) keeps the model's defaults,
  which is what a task that declares nothing has always got.
- `params_hook(params, args)` derives params from the invocation — a
  search's state directory from the subject and the rig's data root, say.
  It runs once, between loading the params and constructing the task, and
  its result is re-validated through `params_model`. A task that does not
  override it is never called.

`cli/main.py` resolves them in `_run_session`, the dispatch both entry points
share, in this order:

```mermaid
flowchart TB
    START["alhazen run --task, or run.py"] --> P1{"--params given?<br/>(run.py's default_params<br/>is --params's default)"}
    P1 -- yes --> LOAD["load that file"]
    P1 -- no --> P2{"task.default_params()"}
    P2 -- "a path" --> EX{"is it a file?"}
    EX -- yes --> LOAD
    EX -- no --> STOP["INVALID, naming the path;<br/>nothing runs"]
    P2 -- None --> DEF["the params model's defaults<br/>(said before trial one)"]
    LOAD --> WHO["settle subject, session, initials:<br/>flags, the prompt, or simulate's sim / 1"]
    DEF --> WHO
    WHO --> H{"run.py passed<br/>params_hook?"}
    H -- yes --> HR["run.py's hook"]
    H -- no --> HT{"task declares<br/>params_hook?"}
    HT -- yes --> HK["the task's hook"]
    HT -- no --> BUILD
    HR --> VAL["re-validated through<br/>params_model"]
    HK --> VAL
    VAL --> BUILD["task_class(params)"]
```

Three details carry the weight. **Precedence**: an explicit `--params`, then
`run_experiment(default_params=...)`, then the task's own; and
`run_experiment(params_hook=...)` *replaces* the task's hook rather than
chaining with it, so a `run.py` written before the hooks does exactly what it
did. **Order**: the subject and session are settled before the hook runs
(`_settle_subject_and_session`), because deriving params from them is what a
hook is for (the subject's initials are settled there too: required in `run`
and `test`, the modes that name a real subject, prompted at a terminal and
refused without one, like the subject and session; §10 says what they are
checked against) — it used to run first, so a subject typed at the prompt reached
it as `None` and a search state was filed under `sub-None`. The params file is
still loaded and checked before anyone is asked anything. **Record**:
`args.params` is set to the file that was loaded, so the snapshot's
`sources.task` names the task's own file when that is what ran, and the line
printed before trial one says `params: <file>` — or, for a task that declares
none, that the model's defaults are running.

### 5.2 The phase library (`task/phases/`)

| Phase | Ends when | Records |
|---|---|---|
| `AcquireFixation` | gaze holds the window for `hold_s` (timer **resets** on any excursion) or times out | `acquire_latency_s`, or the name `latency_record_key` gives it |
| `HoldFixation` | the jittered duration elapses; any excursion is a break | the drawn duration, as `hold_duration_s` or the name `duration_record_key` gives it — a trial with two holds names one of them |
| `StimulusResponse` | gaze leaves the depart-region, or the deadline passes | `rt_ms`, `<depart_region>_x/y_dva` (where the eye left from — measured, never assumed to be the fixation point) |
| `LandingCheck` | gaze enters the target region, or the window times out. **Records where gaze first crossed into the region — mid-flight for any usable window — not where the saccade ended**; use `LandingSample` for landing error | `endpoint_x/y_dva`, `endpoint_error_dva`, `endpoint_in_target` |
| `LandingSample` | a fixed dwell after saccade onset (`dwell_s`), **or** saccade offset: the first *new* sample slower than `settle_speed_dva_per_s`, capped at `max_wait_s`. The region is ignored until then; the last valid sample is the endpoint, judged once. With `depart_region` (the fixation window), a sample still inside that window is never the endpoint and never settles — a blink at the cue counts as departure, and would otherwise end the trial as a miss at fixation | `endpoint_measured`, `endpoint_in_target`, `endpoint_x/y_dva`, `endpoint_error_dva`, `endpoint_latency_ms`, `endpoint_reference_x/y_dva`; `endpoint_settled` in the saccade-offset mode |
| `ResponseWindow` | a bound key is pressed, or the deadline passes. **Keys pressed before the cue was on screen are ignored**: a frame's keys are everything pressed since the previous frame's read, so they count only once that read came after the flip stamped `t_<onset_event>` — never on the phase's first frame (before the flip) or its second (the presses made while the cue waited for its flip). The deadline (`timeout_s`) also runs from the cue's flip, so the subject has all of it with the cue on screen. With `onset_event=None` keys count from the first frame, and the reaction time and the deadline run from phase entry | `response_key`, `rt_ms` (from the cue's flip; the frame-based figure unless the phase is built with `rt_source="keyboard"`), `rt_ms_frame` (cue flip to the start of the frame the key was read on), `rt_ms_keyboard` (cue flip to the press's own timestamp on the session clock; empty unless the rig reads keys with `devices.response: {backend: ptb}`), `rt_ms_timing` (`keyboard`, `unsynchronized` or `unavailable`), `rt_ms_before_onset` (`True` when the press is timed before the reference, so `rt_ms_keyboard` is negative; `False` when timed and not before; empty when not timed), `response_key_t`. Counting is still by frame, so the keyboard figure is signed and never clamped. The keyboard figure is software-timestamped at both ends: display and keyboard latency are in it and are not measured. A response key that is also an experimenter command key is refused when the trial starts |
| `AdjustmentLoop` | the commit key is pressed, or the deadline passes | `adjusted_value` (renamed by `value_record_key`), `adjustment_turns`, and `adjustment_s` at a commit (`adjustment` renamed by `record_prefix`) |
| `FrameSequence` | a compiled `FrameTimeline` finishes | `sequence_frames`, and `sequence_break_frame` when gaze leaves `hold_region` (`sequence` renamed by `record_prefix`) |
| `Blank` / `Feedback` | a fixed duration elapses | — |
| `TrialFeedback` | a fixed duration elapses; **must be the trial's last phase**, and the engine refuses it anywhere else. As the trial's *closing* phase it runs whatever the trial ended as, so a fixation break gets feedback too — but never on `PAUSED` or `ABORTED`, which are not trial results, and it cannot change an outcome the trial already had. A tracker that stops while it is on screen does not cut it short: the row is flagged `fault: tracker_stopped` and the trial keeps its outcome (§2.2) | `feedback` (`success`/`failure`) from the task's own `verdict` predicate over the record, or `failure` without asking the predicate when the trial ended with a non-completed outcome — beside the outcome, never derived from it: a saccade that missed is still a completed, scored measurement. Recolours the fixation point, emits `FEEDBACK`; the session's `FeedbackSounder` beeps, because a phase touches no hardware. Draws only the fixation point unless `keep_drawing` names other stimuli to stay on screen (the figure just saccaded to): those are updated and drawn every frame *before* the point, so the colour stays on top, and are never recoloured. A name the trial has no stimulus for fails when the phase starts, naming it; a trial that ended with a non-completed outcome keeps nothing, because what it names may never have been shown |

Every duration, timeout, dwell and blink period above is how long the thing
is on screen, to the nearest frame (§2.3): each is asked about with
`ctx.time_up` before the phase draws, after the inputs it measures, and ends
the phase through `ctx.end_undrawn`. Before 2.5 each lasted one frame longer
(`StimulusResponse` and `ResponseWindow` timeouts two). `AcquireFixation`'s
`hold_s` is a gaze criterion, measured between samples, not a time on
screen; `FrameSequence` counts frames.

**One writer per column.** A phase's columns go on `ctx.record`, the dict
that becomes the trial's row, and a write to a name another writer already
filled replaces its value without a word. That is how a trial with two
`HoldFixation`s lost its jittered foreperiod: both wrote `hold_duration_s`,
and the second won. So the four phases whose columns had fixed names —
`HoldFixation`, `AcquireFixation`, `FrameSequence`, `AdjustmentLoop` — take
an argument that renames them (in the table above), and write every column
through `task/phases/_record.record_once`. The record is built fresh for
every attempt (`session/runner.py`), phases run once each and in order, and
each of these writes a column once: a name already on the record then was
written earlier in the same attempt — by another phase, or by the
condition or `build_trial` — and is about to be lost, so the write is
refused with a `ValueError` naming the column and the argument that renames
it, leaving the first value on the record (since 3.0; from 2.6 to 2.x it was
a `FutureWarning` and the value was replaced). The new names are checked when the phase is built
(`_record.column_name`, `column_prefix`): an identifier, and none of
`TRIAL_RECORD_COLUMNS`, most of which the engine writes after the phases
run, where no check at write time could see the phase's value replaced.
The other phases' columns were renamable already (`rt_record_key`,
`record_prefix`, ...) and are written as before, unchecked.

Every constructor takes plain values — seconds, region names, stimulus keys,
Outcomes — and never a config model: resolving a `Duration` against the
measured refresh rate happens once, in `build_trial`. Every phase touches
only the `TrialContext`, which is what lets all of them be tested against a
fake clock and scripted inputs with no display, tracker or session.

Two rules recur and are load-bearing:

- the **blink rule**: an unverifiable gaze is outside every region, and the
  gaze check runs *before* the completion check, so a blink on the final
  frame of a hold is a break rather than a lucky pass;
- reaction times run from the **flip** that showed the onset event
  (`ctx.record["t_<event>"]`), not from the call that drew it.

#### Where a saccade lands: `LandingSample`

`LandingCheck` ends on the first frame gaze is inside the target region, so it
answers "did the eye pass through the target?". With a 3° window a 5° saccade
crosses in mid-flight, 2–3° short of where it comes to rest, and that crossing
is what it records. `LandingSample` records where the movement came to rest
instead: it ignores the region until the saccade is over, keeps the last
valid gaze sample on every frame, and tests that one endpoint once.

```mermaid
stateDiagram-v2
    [*] --> Waiting: on_enter reads onset from t_response_onset (missing raises ValueError)
    Waiting --> Waiting: every frame, draw and keep the last valid sample outside depart_region
    state ends <<choice>>
    Waiting --> ends
    ends --> Judge: dwell mode, now − onset ≥ dwell_s
    ends --> Judge: offset mode, a NEW sample outside depart_region slower than the threshold (settled)
    ends --> Judge: offset mode, now − onset ≥ max_wait_s (not settled)
    ends --> Waiting: none of these yet
    Judge --> Hit: endpoint within the region radius of the reference
    Judge --> Miss: outside it, or no valid sample outside depart_region (measured = False)
    Hit --> [*]: on_hit (an Outcome, or ADVANCE)
    Miss --> [*]: on_miss (an Outcome, or ADVANCE)
```

The saccade-offset rule is where the input layer matters. The rule:

- only a frame carrying a **new** sample (a `gaze_t` later than the previous
  one's, §2.1) is tested; a repeat carries no information, and a speed
  computed across it is a false zero that would end the phase mid-saccade;
- speed is the distance between two consecutive new samples, in degrees,
  over the **real** time between them — never the nominal frame period;
- a missing sample (blink, track loss) is **never settled**, and it also
  breaks the chain: the next valid sample has no honest predecessor, so it
  cannot settle either;
- a speed needs two samples, so the first new sample in the phase cannot
  settle;
- with `depart_region`, a sample still inside that window never settles
  (below).

A 30 Hz tracker behind a 60 Hz display, at 40 px per degree and a 30 °/s
threshold — every other frame repeats the previous sample:

```mermaid
sequenceDiagram
    participant T as Tracker (30 Hz)
    participant F as Display frames (60 Hz)
    participant L as LandingSample
    T->>F: sample 200 px, t=33 ms
    F->>L: frame: 200 px, gaze_t=33 ms → new, 150 °/s, moving
    F->>L: frame: 200 px, gaze_t=33 ms → repeat, skipped (not "0 °/s")
    T->>F: sample 390 px, t=67 ms
    F->>L: frame: 390 px, gaze_t=67 ms → new, 143 °/s, moving
    T->>F: sample 400 px, t=100 ms
    F->>L: frame: 400 px, gaze_t=100 ms → new, 7.5 °/s < threshold → settled
    L->>L: endpoint = 400 px, judged against the reference
```

Saccade onset is the flip-stamped `t_<onset_event>` — by default
`RESPONSE_ONSET`, which `StimulusResponse` emits when gaze leaves the
fixation window; `onset_event=None` times from the phase's own start. The
reference the error is measured from defaults to the region's centre, and may
be a callable of the `TrialContext` for a figure that moves: it is read on the
frame the landing is judged, and the verdict becomes "within the region's
radius of the reference". Either verdict may be `PhaseAction.ADVANCE`, for a
trial whose next phase (feedback, a pursuit that starts at the landing) reads
the verdict off the record. When no valid sample arrived at all,
`endpoint_measured` is False, nothing else about the endpoint is written, and
the verdict is a miss. `LandingCheck` is kept unchanged because experiments
depend on its timing and columns; its docstring says loudly what it measures.

**Waiting for the eye to leave: `depart_region`.** Under the blink rule a
blink counts as leaving the fixation window, so a blink at the cue makes
`StimulusResponse` stamp the onset while the eye is still at fixation.
Without more, the first slow sample after the blink "settles" there and the
trial ends as a miss at fixation. `depart_region="fixation"` makes the phase
wait for the real saccade: a valid sample still inside that window has not
left, so it is never the endpoint — the endpoint is the last valid sample
*outside* it — and it never settles. It does stay in the speed chain: the
speed from the last sample inside to the first one outside is the saccade's
own speed, so that first sample is judged on it rather than excused for
having no predecessor. The dwell and the cap still run from the stamped
onset, and an eye that has not left by then gives `endpoint_measured` False
(and `endpoint_settled` False, in the offset mode), a miss, and no `LANDED` —
never a landing at fixation. Where the two windows overlap, a sample in the
overlap has not left. Nonsense is refused loudly: a departure window that is
the target itself at construction; and, when the trial starts, a name the
trial has no region for (listing the ones it has), or a window that contains
the verdict's centre — the target's centre or a fixed reference — since no
landing there could ever be a hit. The default, `None`, leaves every sample
eligible, as before.

**The saccade subject mode lands with `LandingSample`.**
`response_phases(SubjectMode.SACCADE_AND_REWARD, ...)` (`task/subject_mode.py`)
builds a `StimulusResponse` followed by a `LandingSample` in its fixed-dwell
mode — not a `LandingCheck` — so its `endpoint_*` columns are where the eye
came to rest. The mode's arguments map onto it as follows:

| `response_phases` argument | `LandingSample` setting | Why |
|---|---|---|
| `target_region` | `region` | the window the landing must be in |
| `on_hit` / `on_miss` | `on_hit` / `on_miss` | unchanged meaning |
| `landing_timeout_s` (0.5 s) | `dwell_s` | still "the time the eye has, from saccade onset, to be on the target"; the landing is judged once, at that moment |
| `depart_region` (`"fixation"`) | `depart_region` | a blink at the cue stamps onset with the eye still at fixation; this keeps such a trial from recording a landing there |
| — | `onset_event="RESPONSE_ONSET"` (the phase default) | the event the mode's `StimulusResponse` emits |
| `on_timeout` | — (on `StimulusResponse`) | no saccade at all is still `on_timeout`, before the landing phase starts |

The dwell, not the saccade-offset rule: the offset rule needs a speed
threshold the mode has no argument for, and it exists for a next phase (a
pursuit) that must start at the landing. Here the landing ends the trial.
What this means for a trial's row:

- `endpoint_x/y_dva` and `endpoint_error_dva` are the last valid sample
  outside the fixation window at the end of the dwell; `endpoint_in_target`
  judges that point, so an overshoot through the target is a miss;
- `endpoint_measured`, `endpoint_latency_ms` and
  `endpoint_reference_x/y_dva` are written too (no `endpoint_settled`: a dwell
  has no settle verdict); with no valid sample outside the fixation window,
  `endpoint_measured` is False, no coordinates are written, and the trial is
  `on_miss`;
- the landing is judged on the sample read `landing_timeout_s` after the
  `RESPONSE_ONSET` flip, on a hit as on a miss; the landing phase is on
  screen for `landing_timeout_s` from the frame after that flip (§2.3), and
  `LANDED` goes out for any measured endpoint, hit or miss, stamped on the
  flip that takes the target off.

`FrameTimeline` (in `display/frames.py`) is the schedule `FrameSequence`
plays: keyframes, linear ramps, visibility spans and events, all indexed by
frame. Frames rather than milliseconds because a display can only change on a
flip — "50 ms after onset" is a wish, "frame 3" is what happens.
An event may carry a payload (`timeline.event(frame, "STIM_ON", {"item": ...})`),
which is emitted with it on that frame's flip: how a sequence of pictures
says which item each presentation showed ([Image stimuli](image-stimuli.md)).

### 5.3 Reward policy is data

```python
RewardPolicy(
    by_outcome={"CORRECT": RewardPulses(n_pulses=2)},
    on_fault=RewardPulses(n_pulses=1),  # a trial the eye tracker cut short
    on_calibration_target=RewardPulses(n_pulses=1, pulse_ms=100),
    scale=1.0,
)
```

An outcome absent from the table earns nothing, so a typo fails safe rather
than paying out on the wrong trials. `scale` multiplies the pulse *count*
only — pulse width is the pump's calibration, not a measure of how generous
this session is — and is the dial a training stage turns. `on_fault` is what
a trial pays when the eye tracker stopped before its outcome was decided
(below, "System faults"); it defaults to `None`, which pays nothing, and it
is scaled like everything else.

Policy scales must be finite and nonnegative, just like a training stage's
`reward_scale`. Loading or rescaling a policy refuses an invalid scale
before it can reach reward delivery; zero still means no reward.

The runner delivers after the trial ends and before the row is written, so
`record["rewarded"]` says what happened at the pump rather than what was
owed.

`on_calibration_target` pays between trials through the same dispenser.
The TRACKPixx3 calls the monitor's hook after a point is sampled. Alhazen's
validation calls it when a point measures within the rig's accuracy limit.
Both call it at most once per target in a walk. The runner emits a session
`REWARD` or `REWARD_FAILED` with `procedure` and the one-based `target_index`.
The juice ledger includes these deliveries in session totals and leaves the
trial count based on trial rewards.

Between monitor snapshots the runner passes only newly recorded events to a
session-owned juice ledger. It parses each reward once and retains per-trial
pulse and calibrated-volume sums, session totals and failures. An uncalibrated
delivery permanently selects pulses for that session, including earlier trials.
Rendering the complete plot still scales with the number of plotted trials,
but accounting no longer rescans the event history.

**A failed delivery is the one deliberate catch in the codebase.** Everywhere
else a device fault aborts loudly, but here the measurement already exists,
and losing a completed trial's data to report a juice-line problem would be
the worse failure. So it is logged with its traceback, recorded as
`rewarded=False`, marked with a reserved `REWARD_FAILED` event (its own
event, never a `REWARD` with a flag — they mean opposite things), shown on
screen, and handed to the pause flow so a human decides before the session
carries on rewarding nothing.

A **completed** trial that earns nothing emits the reserved `NO_REWARD`
event — again its own event rather than the absence of `REWARD`, because a
missing event is indistinguishable from one that failed to be written. An
*incomplete* trial gets neither: it earned nothing because it produced
nothing, which is a different statement.

**Reward follows the subject's response, not frame QA.** The runner pays
`pulses_for(result.response_outcome.name)`, and decides `NO_REWARD` on that
outcome's `completed` flag. On every trial but one kind this is the trial's
outcome. The exception is a trial frame QA recycled into `DROPPED_FRAMES`
(§2, step 8): the subject did that trial and was shown its feedback, so it is
paid — or marked `NO_REWARD` — as the response it was, the event payload
naming that outcome (the row's `outcome_before_frame_qa`), while the
scheduler still serves the condition again for its data. `REWARD_FAILED`
and `rewarded` behave as on any paid trial. A task cannot get this by
paying `DROPPED_FRAMES`: that would pay recycled wrong answers too.

The recycled trial is then served again, and its repeat is paid too: one
planned trial, two rewards or more. `RewardPolicy.pay_recycled_once: true`
pays a planned trial for a response once. The first attempt at it that is
paid is paid as above; any later attempt at the same planned trial that
would pay (its repeat, or a second recycled attempt) is not, and has
`reward_withheld: paid_on_recycled_attempt` on its row and the same
`reason` on its `NO_REWARD` event. The planned trial is the scheduler's
(`plan_key()`, the identity behind `plan_trial`), not the condition, so
another planned trial of the same condition is paid as usual, whatever
order the retries come in. The fault reward (`on_fault`) is outside the
rule: it is neither withheld nor counted as the trial's pay. A session
whose scheduler defines no `plan_key()` is refused with the option on. Off
by default.

The same split holds elsewhere. What describes what the subject received
or was told — feedback, its tone, the reward events and the live monitor's
reward panel built from them — follows the response. What decides the
schedule and the data — re-serving, adaptive schedulers, `alhazen report`'s
outcome counts — follows the recycle. The failure streak that pauses a
session (`max_consecutive_failures`, §10) counts a recycled trial as the
completed trial it was.

#### System faults: failures that are not the subject's

The rule: **a subject is rewarded when a trial fails through no fault of
theirs, but the trial repeats, and is logged and flagged in the data.**
Exactly two failures are the rig's rather than the subject's — the two the
engine flags in the row's `fault` (§2.2) — and a trial *lost* to one of them
(`TrialResult.lost_to_fault`) is handled like this:

| | The display dropped frames | The eye tracker stopped recording |
|---|---|---|
| Detected by | frame QA's `recycle_trial`, after the trial ran to its end (§2 step 8) | the tracker health check, while the trial was still measuring (§2 step 2; how, §4.3) |
| Row | `outcome: DROPPED_FRAMES`, the response kept as `outcome_before_frame_qa`, `fault: dropped_frames` | `outcome: ABORTED`, `abort_reason: tracker_stopped`, `fault: tracker_stopped`, and what the tracker said as `fault_detail` |
| Served again | yes: `completed=False` | yes: `completed=False` |
| Paid | for the subject's response, as on any trial — `by_outcome` of `outcome_before_frame_qa`, or `NO_REWARD` for a completed response that pays nothing | the task's `RewardPolicy.on_fault`, scaled; nothing when the task sets none. Its REWARD (or REWARD_FAILED) payload carries `fault` beside `outcome: ABORTED` |
| Failure streak | **ends it** — the subject completed the trial, and ending a streak never counts against anyone | **neither counts nor ends it**, like `PAUSED` |
| Training criteria | left out of the window | left out of the window |
| `session.log` | one WARNING: the trial, the cause, what was paid, that it is served again | the same, with the tracker's words |
| Many in a row | frame QA's `max_consecutive_recycles` aborts the run, naming the display | `eyetracker.max_consecutive_dropouts` (3) in a row stop the session at the pause screen, headed with what the tracker said; a trial the tracker records through ends the streak, a pause neither counts nor ends it, and the count starts over after its pause |

The experimenter's skip (`ABORTED`, `skipped_by_user`) and a pause are not
faults: never flagged, never paid `on_fault`, counted as they always were.

```mermaid
flowchart TB
    TRIAL["a trial ends, and its row is written"] --> Q{"what ended it?"}
    Q -->|"DROPPED_FRAMES"| DF["lost to dropped_frames<br/>paid for the response<br/>ends the failure streak"]
    Q -->|"ABORTED, abort_reason = fault"| TS["lost to tracker_stopped<br/>paid RewardPolicy.on_fault<br/>streak neither counted nor ended"]
    Q -->|"ABORTED, skipped_by_user"| SK["the experimenter's skip<br/>paid by_outcome, counted in the streak<br/>and the criteria, as before"]
    Q -->|"any other outcome"| OWN["the subject's own outcome<br/>paid, scheduled and counted by it<br/>(fault may name a closing-phase stop)"]
    DF --> LOST["served again, flagged in fault,<br/>WARNING in session.log,<br/>left out of the training window"]
    TS --> LOST
```

A trial whose tracker stopped only during its closing phase is not lost (it
kept its outcome, §2.2), so none of this applies to it: it is paid,
scheduled and counted by its own outcome, and only its row's `fault` and the
engine's WARNING say what happened. The runner and the training supervisor
ask the same function, `core.trial.lost_to_fault`, so they cannot disagree
about which trials these are.

`by_outcome` is never consulted for a tracker-stopped trial: its `ABORTED` is
the rig's, not a result the subject earned. An `ABORTED` entry in
`by_outcome` still pays the experimenter's skip. A health check added later
would be paid `on_fault` too — a failed check is always a device that
stopped.

#### Mid-trial reward

Some tasks pay *while* the trial runs — a monkey following a moving dot gets
a drop for every stretch its gaze stays in the window, through an 8 s
pursuit. A phase asks for one with `ctx.request_reward(pulses, reason)`:

```python
class Pursuit(alhazen.Task):
    ...
    mid_trial_reward = True    # declared next to `reward`


class FollowDot:               # a phase
    def on_frame(self, ctx):
        if ctx.extras["held_long_enough"]:
            ctx.request_reward(ctx.extras["drop"], "pursuit_hold")
        ...
```

The request only queues on the context — a phase still touches no hardware.
What happens to it:

```mermaid
sequenceDiagram
    participant P as Phase (on_frame)
    participant E as TrialEngine (session thread)
    participant Q as QueuedReward (worker thread)
    participant D as RewardDispenser
    participant B as EventBus
    P->>E: ctx.request_reward(pulses, reason)  (queued on ctx)
    E->>E: display.flip()  — frame n
    E->>Q: submit(request, frame=n)  returns at once, with deliveries ahead
    E->>B: REWARD {pulses, reason, frame: n, queued_behind?}  stamped with flip n
    Q->>D: deliver(pulses)  (one at a time, in order)
    Note over E: frames n+1, n+2, … keep flipping
    D-->>Q: returns (or raises)
    Q->>Q: completion onto a thread-safe queue
    E->>Q: completed()  — drained every frame
    E->>B: REWARD_DELIVERED {pulses, reason, frame: n}  or  REWARD_FAILED {…, error}
    Note over E,Q: a drop still waiting when a manual reward is asked for never reaches D:<br/>it is cancelled, and drained as REWARD_CANCELLED {…, cancelled_by: manual}
    Note over E,Q: between trials: settle_rewards() waits for idle, drains the rest,<br/>then the runner pays the outcome through the same worker
```

Which delivery goes on the valve next:

```mermaid
graph LR
    DROPS["phase drops<br/>submit()"] --> Q["queue<br/>first in, first out"]
    PAY["end-of-trial pay<br/>deliver()"] --> Q
    MAN["manual reward<br/>deliver_manual()"] --> ML["manual line<br/>first in, first out"]
    MAN -.->|"cancels every drop still waiting<br/>(never the end-of-trial pay)"| Q
    Q -.->|"each cancelled drop"| RC["REWARD_CANCELLED<br/>never delivered"]
    ML -->|"taken first"| W["worker thread"]
    Q -->|"taken when the manual line is empty"| W
    W -->|"one train at a time, never cut short"| V["dispenser.deliver(pulses)"]
```

- **Declared, and checked at build.** `mid_trial_reward` is a class
  attribute beside `reward`. `build_session` refuses such a task on a rig
  with no `devices.reward` — before a run directory or a window exists —
  rather than at the first drop. `--mode test` and `--mode simulate` stand a
  `simulated` dispenser in and say so in the setup notes, so a laptop
  rehearsal still builds; `--mode run` does not. A request from a task that
  did *not* declare it raises `RewardRequestError` at the call, as does a
  request that could not open the valve (not a `RewardPulses`, zero pulses,
  an empty reason).
- **Never blocks the frame loop.** The builder wraps the dispenser in
  `QueuedReward`, whose worker thread delivers; `submit` returns at once. An
  8 s pursuit at 120 Hz cannot absorb a 200 ms pulse train inside a frame.
- **One path, one valve, one delivery at a time.** Every delivery of such a
  session goes through the same worker: the task's drops, the manual reward
  and the end-of-trial pay. None ever overlaps another on the valve, and none
  is merged. Drops and the end-of-trial pay go in the order asked for
  (`deliver()` waits its turn and re-raises a failure on the caller's
  thread); requests that arrive while one is delivering queue up, and none is
  dropped — except by the manual reward, below, and even then each one ends
  with an event of its own. A drop requested behind others carries
  `queued_behind: <count>` on its REWARD — every delivery ahead of it when it
  was commanded, a manual reward still waiting included — so a rig whose
  pulse train is longer than the task's drop interval shows in the data that
  it delivered late. Between trials the runner calls
  `engine.settle_rewards(ctx)`, which waits for the worker to go idle, *then*
  pays the outcome — so the end-of-trial pulse train never overlaps a drop.
- **The manual reward overrides the queue.** The experimenter's reward — `r`
  during a trial, R in the pause menu or the live monitor's button, all one hook
  that the builder's `make_manual_reward` routes to
  `QueuedReward.deliver_manual` — replaces whatever drops are waiting. Every
  drop still queued is cancelled: taken out of the queue and never
  delivered, each one ended by its own `REWARD_CANCELLED {pulses, reason,
  frame, cancelled_by: "manual"}`, and all of them named in one WARNING in
  the log. The train already on the valve finishes (next bullet), and the
  manual reward is delivered once, next. Drops asked for after it queue as
  usual: the queue builds up again by itself. **The `r` key during a trial
  does not wait for the pump** (`QueuedReward.submit_manual`): the frame it
  was pressed on is flipped on time, in every session, with or without
  mid-trial reward. The cancellations are reported on that frame; the manual
  `REWARD {manual: true}` is emitted when the worker reports the train
  finished (within a frame, or at the trial's `settle_rewards`), so it is
  still emitted after the pump and events.csv still reads in the order
  things happened at the valve: the REWARD_CANCELLED events, then the drop on
  the valve's REWARD_DELIVERED, then the manual REWARD. A manual reward that
  fails at the pump is a `REWARD_FAILED {manual: true}` and takes the
  pump-failure pause once the trial is over; an uncertain one also latches
  the queue. The pause menu's Reward and the live monitor's button during an
  eye-tracker procedure, where no frame is waiting, still deliver and wait
  (`deliver_manual`). A cancellation is not a failure: it takes no pause,
  and it leaves `rewarded` alone. The end-of-trial pay is never cancelled — it is the
  trial's outcome, and it is made after `settle_rewards` has emptied the
  queue anyway. Between trials the queue is empty, so the pause menu's reward
  cancels nothing and goes straight to the valve. What a failed manual
  reward cancelled stays cancelled, and each of those drops still gets its
  REWARD_CANCELLED.
- **A train on the valve is never cut short** — neither a drop's nor
  anything else's: a manual reward cancels only what is still waiting. Pulse
  width is what sets the volume delivered (it is the pump's calibration), so
  a train stopped part-way delivers an amount nobody measured, and its
  REWARD_DELIVERED could not say what arrived. And `NidaqReward` plays a
  finite buffered waveform: an analog-output task leaves its last generated
  sample on the line when it stops — the reason every waveform ends at 0 V —
  so stopping it mid-pulse would leave the valve open until a second write
  drove the line to 0 V, and a failure of that write would flood the
  subject. Interrupting would save at most one train's wait.
- **The worker never touches the bus.** It calls the dispenser and puts a
  plain-data completion on a thread-safe queue. The engine drains that queue
  on the session thread — every frame, and in `settle_rewards` — and emits
  the events, so the bus, the recorder and the trial record keep their one
  writer.
- **Events.** `REWARD` on the flip after the request, carrying
  `{manual: false, pulses, reason, frame}` (+ `queued_behind` when anything
  was ahead of it), so events.csv and the tracker's messages stamp the frame
  the drop was commanded on — the frame an analysis masks vergence and pupil
  transients around. `frame` counts the trial's flips from 0, across phases —
  the same `frame_index` as the database's `frame_inputs` table
  ([database.md](database.md)).
  The drop's end is its own event: `REWARD_DELIVERED` (reserved for this;
  an end-of-trial or manual REWARD is already emitted after the pump),
  `REWARD_FAILED` with the request's `reason` and the `error`, or
  `REWARD_CANCELLED` with `cancelled_by` when a manual reward overrode the
  queue. All three are stamped when drained, within a frame of the pump
  finishing, and carry the same `frame` as the REWARD they complete. The
  live monitor's reward panel counts a drop at its `REWARD_DELIVERED`, not at
  its REWARD, so a cancelled drop is never counted as juice.
- **Request ids and times.** Every delivery a session asks for (the
  end-of-trial pay, a mid-trial drop, a manual reward, a calibration-target
  pay) gets a `request_id` (`rw000001`, counting up through the session,
  whatever became of it). Every event about it carries the id, and the
  trial row lists the ids of its deliveries in `reward_request_ids`
  (`;`-joined, absent when there were none). Events after the request also
  carry `timing`, on the session clock:

  | key | what it is |
  |---|---|
  | `requested` | the phase called `request_reward`, or the pay or manual reward was asked for |
  | `queued` | it joined the reward worker's line; `null` if it was refused before that |
  | `dispatched`, `returned` | the worker called the dispenser, and the call came back; `null` if it never reached the device |
  | `hardware_start` | `{not_before, not_after, source}`: the output was commanded between these two reads; `null` when unknown |
  | `hardware_end` | `{not_before, not_after, source}`: the device's output ended between these; `null` when unknown |
  | `hardware_timing_note` | why a hardware time is unknown when the dispenser's own timing was unusable; otherwise `null` |

  The hardware times are of the output command: the device call that
  starts the train on the reward line, and the device's report that the
  train's output ended. They are not of the pump moving or of fluid at the
  spout. And no backend alhazen drives latches that onset in hardware, so
  they are intervals between software clock reads, and `source` says so.
  The NI-DAQ and DATAPixx backends read the clock just before and just
  after the call that starts the train; the end is no earlier than that
  start plus the train's own length and no later than the read at which
  the device reported its output finished. Both are `null`, unknown, for
  the simulated dispenser (it has no line) and for any dispenser that
  reports no such reads: that `deliver()` returned is recorded as
  `dispatched` and `returned`, and is not evidence of when an output
  started or that one completed. They are also `null` for a delivery that
  never reached the device (cancelled, refused by the latch, zero width)
  or failed before anything was played; an uncertain failure keeps a
  `hardware_start` the backend reported and has no `hardware_end`. A dispenser's
  timing is optional and only read: reads that are missing, not finite
  numbers, out of order (an end before the train could have ended
  included), or that raise when read, are unknown times with a short
  `hardware_timing_note`. They never change the delivery's result, its
  uncertain fault or the latch, and nothing is sent to the line again.
  `queued`
  is `null` for a request refused before it joined the line. `request_id`
  and `timing` are added keys: nothing an older reader used has changed.
- **A zero-width reward is never recorded as paid.** A train with
  `pulse_ms: 0` (or no pulses) opens nothing. It is not sent to the device.
  At the end of a trial it is a `NO_REWARD {outcome, reason: "zero_width",
  pulses}`, `rewarded` is left as it was, and `pay_recycled_once` does not
  count it. A zero-width manual reward or calibration-target pay is a
  `REWARD_CANCELLED {cancelled_by: "zero_width"}`, never a `REWARD`.
  (`request_reward` already refuses one.)
- **Accounting.** A task that declares `mid_trial_reward` writes
  `n_mid_trial_rewards` (delivered), `n_mid_trial_reward_failures` and
  `n_mid_trial_rewards_cancelled` on every row — 0, never empty, on a trial
  with no drops. Together they account for every drop commanded: delivered +
  failed + cancelled is the number of the trial's drop REWARDs. `rewarded`
  means *juice reached the subject this trial*: True once any drop or the
  end-of-trial pay is delivered, False when deliveries were attempted and
  none arrived, absent when none was attempted — which, for a task that does
  not ask for mid-trial reward, is exactly what it always meant. A cancelled
  drop leaves it alone, since no delivery of it was attempted, and the manual
  reward counts as it always has: by its own REWARD, not in `rewarded`. On a
  trial lost to a system fault the drops delivered before it stay delivered
  and counted, and a tracker-stopped trial's `on_fault` is paid after them,
  through the same worker; the fault's WARNING line says how many drops came
  first.
- **`NO_REWARD`** still means "a completed trial that earned nothing". A
  trial whose phases asked for a drop earned it, so it gets no `NO_REWARD`
  even when its outcome pays nothing at the end — whether the pump then
  delivered it, failed, or a manual reward cancelled it (a failed drop is a
  `REWARD_FAILED` and a cancelled one a `REWARD_CANCELLED`, never a
  `NO_REWARD`).
- **A failed drop does not stop the trial.** The measurement is still being
  made. The failure is logged with its traceback, counted, and marked with
  `REWARD_FAILED`; once the trial is over and its row written, the runner
  hands it to the same pause flow an end-of-trial failure takes ("REWARD
  FAILURE — check the pump"), so a human looks at the pump before the session
  carries on. A cancelled drop is not a failure and takes no such pause.
- **An uncertain failure latches the reward queue.** A delivery that fails
  after its train may have started (`RewardUncertainError`, from any backend;
  `REWARD_FAILED` with `"uncertain": true` and the commanded `pulses`) leaves
  the valve line in a state nobody knows. Every session's dispenser is behind
  `QueuedReward`, which then latches: every delivery still waiting is
  cancelled (`REWARD_CANCELLED` with `cancelled_by: "reward line faulted"`),
  every new one is refused without touching the hardware, and the session
  records `REWARD_FAULT_LATCHED`. A health check ends the running trial on
  its next frame; the row carries `fault: reward_line_faulted` (a system
  fault, not the subject's outcome) and is written before the pause "REWARD
  LINE FAULTED". No trial runs until the operator, having inspected the valve
  and line, presses the pause menu's reward row, which is the reset while the
  latch is set (`QueuedReward.reset_fault`, recorded as
  `REWARD_FAULT_RESET`; it delivers nothing). An unattended run has nobody to
  reset it and ends there with its data saved. A failure before anything was
  played (a plain `RewardError`) does not latch. The NI-DAQ backend commands
  0 V in a fresh task after any fault and at close, but that is software: a
  killed process, a lost USB link or a power failure runs none of it, so the
  valve driver needs its own hardware cut-off (watchdog or interlock).
- **A request with no flip to stamp it** — queued in a phase's `on_enter`,
  then the trial skipped or aborted before the next flip — was never
  commanded; `settle_rewards` logs it by reason at WARNING and delivers
  nothing.

### 5.4 Schedulers (`paradigms/`)

| Scheduler | Serves | Summary (`*_paradigm.csv`) |
|---|---|---|
| `SimpleSequence` | a fixed list, shuffled | none |
| `ConstantStimuli` | full factorial × `n_per_condition` | per-cell attempts and completions |
| `UpDownStaircase` / `InterleavedStaircases` | transformed up-down, one or many interleaved | final value, reversals, the threshold and how many reversals it averages, clamped steps, the convergence point |
| `QuestPlus` | the most informative intensity, per interleaved level | posterior mean and SD of each parameter, entropy, the prior, the number of alternatives |
| `AdjustmentTrials` | one condition per setting to be made | completed / remaining |
| `BlockPlan` | any of the above, in blocks | completed trials per block |

All of them: draw randomness only from the injected Generator, hear about
**every** outcome, and re-serve any condition whose outcome was not
`completed`. Schedulers read `TrialResult.outcome` and never the record — a
scheduler reaching into measurements is how a scheduler and an analysis end
up disagreeing about what "correct" meant. The adaptive ones —
`UpDownStaircase` (so each of `InterleavedStaircases`) and `QuestPlus` —
take a `score: Callable[[TrialResult], bool]` for tasks titrating something
other than accuracy, and `make_scheduler` builds every adaptive kind with the
task's `score_trial` (default: `outcome.success`). The scorer is asked about
completed trials only; an attempt with no measurement is re-served, never
scored. Its answer must be a `bool` (numpy's included): anything else — the
`None` of a `score_trial` that lost its `return`, or a 0/1 int that may be a
count — raises `TypeError` naming the scorer, instead of being read as
truthy on every trial.

**Trial order.** These options of `SchedulerConfig` are opt-in so
that a seed gives the order it always gave:

- `retry: random_later` (queue-based kinds). A trial that did not complete
  goes back at a position drawn among the trials still queued, with at
  least `retry_min_distance` (2) other trials before it, fewer only when
  fewer are left. The default, `end`, puts it after everything still queued,
  so a session's retries gather at its end.
- `balance_over_time: true` (queue-based kinds). Each repeat of the
  conditions is shuffled on its own, so every condition is served once
  before any comes again. Off, the whole plan is one shuffle and a
  condition's repeats can bunch early or late.
- `item_keys` with `min_item_distance` (sequence and constant stimuli).
  Shared item IDs must be spaced apart in served trials, including
  across repeats, retries and blocks. See [item scheduling](item-scheduling.md)
  for the spacing semantics, record columns, and balanced partner helper.
- `balance_other_factors: true` (staircase and QUEST+). An adaptive kind
  takes its parameter from its own block and reads the task's conditions
  only for the levels it interleaves over; the task's other factors (which
  side, which colour) are otherwise not in the trial's condition at all.
  On, `BalancedFactors` serves each combination of them once per shuffled
  pass, within each interleaved level, and a trial that did not complete
  keeps its combination for the retry.
- an `adjustment:` block (`start_parameter`, `start_min`, `start_max`) for
  the method of adjustment. Each trial gets a start drawn uniformly from the
  range as that condition parameter, which the task reads to place the
  stimulus and which is on the trial's row. Unset, the start is the task's
  own.

**What a scheduler writes on each row.** A scheduler may define
`row_state()`, and the runner writes what it returns on the trial's row,
under the condition's and the task's own columns. Every scheduler here
writes `plan_trial`, the planned trial's number in the scheduler's plan,
which a retry keeps wherever it is served, and `plan_attempt`: 1 for that
planned trial's first presentation, one more for each retry. (`attempt`
counts every serving of a condition, its planned repeats included, so it
cannot tell a retry from a repeat.) Under blocks the number is the one in
its block's plan. An adaptive kind has no plan written in advance, so its
planned trial is defined as the next completed trial of its staircase or
QUEST+ level: `plan_trial` equals `staircase_trial` or `quest_trial`. The adaptive
kinds also write their state before the trial, so a row says what the
method knew when it chose the value: `staircase_trial`,
`staircase_n_reversals`, `staircase_direction`, `staircase_successes` and
`staircase_failures`; `quest_trial`, `quest_threshold_mean`,
`quest_threshold_sd` and `quest_entropy` (`core.trial.SCHEDULER_RECORD_COLUMNS`).

**A reference observer.** `alhazen.testing.observer.ReferenceObserver` is a
simulated subject with a known psychometric function, the Weibull QUEST+
fits: a threshold, a slope, a guess rate (required, as QUEST+'s is) and a
lapse rate, answering from an injected Generator. `run_observer` runs any
scheduler to its end against it. `intensity_for(p)` is the intensity where
the observer succeeds with probability `p`, the true value an up-down
staircase is held against at its convergence point. The suite uses it to
show recovery within a stated tolerance over 20 seeded sessions
(`tests/unit/test_training_balance_and_observer.py`): the mean estimate
within 0.02 of a threshold of 0.30, and every session within 0.06, for
QUEST+ (200 trials), 2-down-1-up and weighted 1-down-1-up (44 reversals).

The three queue-based schedulers share one queue: `AdjustmentTrials` is a
`SimpleSequence` with its own defaults, and `ConstantStimuli` builds its
factorial plan and hands it to one, so the re-serve rule lives in one place.
A queue-based source reports the planned trials it still has queued through
an optional `remaining()`, which `BlockPlan` checks its bound against (below).

`SchedulerConfig` (+ `StaircaseConfig`, `QuestConfig`, `BlockConfig`) is the
config surface, so moving from constant stimuli to a staircase is a YAML edit
rather than a code edit. The scheduler's summary, when it has one, is written
to `<base>_paradigm.csv` at teardown; no file means the paradigm had nothing
to say.

QUEST+ is implemented here in numpy — posterior over a (threshold, slope,
lower asymptote, lapse rate) grid, min-entropy stimulus selection, updates in
log space — rather than delegating to a renderer's staircase class. It is
arithmetic, and a scheduler that dragged in the display stack would make
adaptive experiments impossible to run, or test, on a machine with no
renderer. Its test simulates an observer with a known threshold and checks
the estimate converges.

What a `staircase` block may say beyond its rule, step and stopping rule:

- **The threshold** (`threshold` in the summary) is the mean of the
  reversals left after three rules, and `n_reversals_used` says how many
  that was. The first `discard_reversals` (4 by default) are left out: they
  are the approach from the start value. A reversal at `min_value` or
  `max_value` is left out: the bound turned the staircase, not the subject
  (`n_reversals_at_bound`). Of what remains an even count is kept, the
  earliest dropped. `n_reversals` still stops the staircase on every
  reversal, so `n_reversals: 8` leaves at most 4 for the estimate.
  `reversal_mean` is the older figure and is unchanged: the last even
  number of all reversals.
- **Clamping is counted**: `n_clamped_low` and `n_clamped_high` are the
  steps a bound cut short. More than a few mean the range is too narrow
  for this subject.
- **Weighted steps**: `step_up` and `step_down` replace `step` in one
  direction. The staircase converges where the expected move is zero:
  `(step_up / (step_up + step_down)) ** (1 / n_down)` for n-down-1-up.
  2-down-1-up with equal steps converges on 70.7% correct, 3-down-1-up on
  79.4%, and 1-down-1-up with a step up three times the step down on 75%.
  The summary gives it (`converges_on`; empty when `n_up` and `n_down` are
  both above 1, which has no such formula).
- **A start for each interleaved staircase**: `starts: {easy: 0.9, hard:
  0.1}` names levels of `interleave_by`; a level not named starts at
  `start`. A name that is not a level is refused.

What a `quest` block must and may say:

- **The guess rate has no default.** Give `n_alternatives` (the lower
  asymptote is then 1/n: 0.5 for two alternatives) or `lower_asymptotes`
  (a task with no forced choice, such as `[0.0]` for yes/no detection).
  A block with neither is refused, and so is one where the two disagree.
  Older versions assumed 0.05, which puts the threshold of a
  two-alternative observer too low; a file that relied on it reads as
  before with `lower_asymptotes: [0.05]`. The derived rate is filled into
  the block, so the run's saved config states it.
- **The prior is uniform over the grid**: every combination of the listed
  thresholds, slopes, lower asymptotes and lapse rates starts equally
  likely. The spacing of a grid is part of the prior (log-spaced thresholds
  are a prior flat in log threshold), and a value not on a grid cannot be
  estimated. The summary names it (`prior: uniform_over_grid`).
- **The summary gives the posterior SD beside each mean** (`threshold`,
  `threshold_sd`, and the same for `slope`, `lower_asymptote` and
  `lapse_rate`), in the grid's own units. The SD is 0 for a parameter whose
  grid has one value: it was fixed, not estimated.
- **`lapse_grid: monkey`** replaces `lapse_rates` with 0, 2, 5, 10 and 20%
  (`questplus.LAPSE_GRIDS`). The default stays `lapse_rates: [0.02]`. A
  named grid beside different `lapse_rates` is refused.
- **Interleaved levels are drawn at random** from the scheduler's rng among
  the levels with trials left, so the next level cannot be told from the
  last. `interleave_order: round_robin` keeps the fixed cycle of earlier
  versions. One level draws nothing from the rng, so its seeded sessions
  are unchanged.

Two composition rules fall out of blocks and are worth stating:

- A **queue-based** scheduler gets one instance per block; an **adaptive**
  one is shared across blocks. Sharing a queue re-queues a failed condition
  at the end of the *whole* queue, so its retry lands in the last block
  rather than its own. An adaptive scheduler cannot be split that way — its
  estimate has to carry across the boundary, which is why it needs
  `trials_per_block`.
- End-of-block recycling needs no `recycle` parameter: a block is bounded by
  *completed* trials, so the inner scheduler's own re-queue already lands the
  retry inside the same block. A second queue in the wrapper could
  double-serve a condition.
- `trials_per_block` is an adaptive kind's block length. A queue-based
  kind's block already ends when its plan (cells × `n_per_condition`) is
  done — the completed count reaches the plan exactly as the queue empties —
  so `make_scheduler` refuses a `trials_per_block` below that plan with a
  `ConfigError` giving both numbers: it could only end the block with
  planned trials still queued, the retries at the tail first, and leave the
  cells uneven. A bound at or above the plan is accepted; it cuts nothing.
  A `BlockPlan` built by hand is held to the same rule for every source that
  reports `remaining()` (a source shared by several blocks against all their
  bounds together); a source that does not report one is not checked.
- For an adaptive kind, `n_blocks × trials_per_block` must cover the
  estimator's `n_trials` (times the number of interleaved staircases or
  QUEST+ levels). `make_scheduler` refuses a smaller total with a
  `ConfigError`: the last block would end the session with the estimate
  unfinished. A staircase stopped by `n_reversals` alone is not checked — its
  trial count cannot be known in advance.
- `validate_after_break` (off by default) ends every break with a validation
  of the eye tracker ([eye tracker](eye-tracker.md#validation-at-block-breaks)).
  `BlockConfig` refuses it without `breaks`. `make_scheduler` hands it to the
  `BlockPlan`, which only carries it (`BlockPlan.validate_after_break`): a
  scheduler knows where blocks end and nothing about eye trackers. The runner
  reads it once and refuses a session with no eye tracker to validate, and
  `build_session` refuses a task whose own `make_source` built a plan without
  it while its params ask for it (`validate_after_break_paths` finds the
  request by type).

### 5.5 Live analysis (`task/live.py`)

Some tasks need computation that watches the session as it runs and could
never fit a live monitor panel's trial-record columns — a receptive-field map
accumulating over a spike stream, a running PSTH. The seam is one optional
hook, `Task.live_analysis(wiring)`, returning a `LiveAnalysis`, with three
rules that keep it safe:

- **the builder wires it like a device**: the hook receives the spike
  source the *rig config* built (or None), so task code never constructs
  hardware and the same task runs on a rig with no `spikes:` entry —
  saying so on its panel rather than crashing or staying quiet;
- **never inside the frame loop**: the optional `on_event` bus subscriber
  may only take notes; the work happens in `on_trial`, which the runner
  calls between trials, after the scored row is written and before the
  live monitor publish — so the panels in that publish already include the
  trial;
- **`finish(run_dir)` runs in teardown before the manifest is written**
  (and before the spike source closes, so it can drain one last time), so
  whatever it saves is hashed with everything else the run produced.

Its `panels()` return finished payloads in the live monitor's own wire shapes
(§9), appended after the spec's panels under their own sidebar section.
The worked example is the
[rf-mapping](https://github.com/sh4r11f/rf-mapping) experiment, whose
`LiveRFMap` turns the spike stream into receptive-field heat maps between
trials; [live-spikes.md](live-spikes.md) documents the seam and the spike
source together.

## 6. Training

Shaping an animal means running the same task at a difficulty it can actually
do, and moving that difficulty as it learns. A curriculum makes that *data*:
a config file an experimenter reads and edits, rather than a schedule buried
in task code.

```mermaid
graph TB
    CUR["curriculum.yaml<br/>stages · overrides · ramps · criteria"] --> SUP
    ST["training_state.yaml<br/>(the subject's, kept between sessions)"] --> SUP
    SUP["TrainingSupervisor"]
    SUP -->|"apply_stage → params_model"| TASK["task.params<br/>(rebuilt between trials)"]
    SUP -->|"× reward_scale"| RP["task.reward"]
    SUP -->|"stage · ramped values"| REC["every trials.csv row"]
    RUN["SessionRunner"] -->|"observe(outcome, record)"| SUP
    RUN -->|"between trials: transition()"| SUP
    KEYS["experimenter keys<br/>bracketright · bracketleft · h"] --> ENG["engine: on_session_command"] --> RUN
    SUP -->|"STAGE_CHANGED"| BUS["EventBus → events.csv"]
```

When a session runs under a curriculum, the config snapshot is built *after*
the supervisor has applied stage 1 — so it records the parameters the session
actually ran at, not the file values the stage overrode.

### 6.1 A curriculum

```yaml
stages:
  - name: any-look
    overrides: {fix_window_dva: 8.0, hold_duration: {ms: 50}}
    reward_scale: 2.0
    criteria: {window: 20, min_trials: 10, promote_when: {completed_rate: 0.8}}
  - name: tighten
    ramps: [{param: fix_window_dva, start: 8.0, end: 3.0, over_completed_trials: 40}]
    criteria: {promote_when: {success_rate: 0.75}, demote_when: {completed_rate: 0.3}}
  - name: real-task      # no overrides: the task's own parameters
```

Overrides are dotted paths into the task's params model, re-validated through
that model — a stage that asks for something the task cannot express fails at
**session build**, naming the stage and the path, rather than running a
session at a difficulty nobody chose. Each stage's overrides apply to the
task's original parameters, never to the previous stage's output, so a
demoted subject genuinely goes back. Ramps move a parameter linearly with
*completed* trials in the stage (an unengaged hour earns no progress) and
never overshoot their end value.

### 6.2 Criteria

Metrics run over a sliding window of recent **attempts**, carried across
sessions — a criterion over the last 100 trials means the last 100 trials,
not "the last 100 of today", or a subject could be promoted twice on one good
afternoon. Built in: `completed_rate` (engagement — completed ÷ all
attempts), `success_rate` (accuracy among *completed* trials only, since a
broken fixation is not a wrong answer), `mean_rt_ms`. `register_metric` adds
more.

The attempts are the *subject's*. Neither a paused attempt nor one lost to a
system fault (§5.3 — frame QA recycled it, or the eye tracker stopped before
its outcome was decided) ever enters the window, so no metric, no
`min_trials` count and no ramp sees it. Counted, a display dropping frames
would pull `completed_rate` down and demote a subject for the rig's failure.
A trial whose tracker stopped only during its closing phase kept its own
outcome, and counts like any other.

Nothing is decided until the window holds `min_trials` attempts. Demotion is
checked first and any single demote criterion fires it; promotion needs all
of them. A transition clears the window, so the new stage is judged on trials
run at that stage.

**Balance and bias.** A success rate says nothing about how the trials were
spread or how the subject answered: a window that held mostly one side, or
a subject that always answers left, can reach a high rate without having
learned the task. A `balance` block in a stage's criteria makes a promotion
also need, over the completed trials in the window (`BalanceCheck`,
`criteria.balance_report`):

```yaml
criteria:
  promote_when: {success_rate: 0.8}
  balance:
    keys: [side, colour]      # trial-record fields: the side, condition factors
    max_imbalance: 0.2        # most frequent share minus least frequent share
    min_success_rate: 0.7     # on every value of every key (optional)
    response_key: answer      # what the subject chose (optional)
    max_response_bias: 0.2    # chosen share minus shown share, per value
    response_labels: {L: left, R: right}   # only if answers are not in side's values
    min_coverage: 1.0             # share of completed trials recording every key
    min_response_coverage: 1.0    # share recording both the answer and the side
```

Each key must take at least two values in the window. A missing value fails
the check rather than shrinking it: by default every completed trial must
record every key, and with `response_key` both the answer and what was
shown, so a window of 100 with two usable rows is not read as balanced.
Where a completed trial may rightly have no answer, lower
`min_response_coverage` to the share that must still have one; the bias is
then taken over those trials, and the report gives the counts (`completed`,
`coverage`, `response`). An answer that is not one of the shown values,
after `response_labels`, fails the check too. Values are compared as text
with numbers normalised (1, 1.0 and "1.0" are one value), so the live window
and one rebuilt from `trials.csv` judge alike. The block never
demotes and never stops a demotion: an unbalanced window is a reason to
wait. The window keeps the named fields, as it keeps `record_fields`. A
ladder's recommendation (`training/history.py`) waits the same way and reports the check.
Unset, nothing is checked, as before.

**Correction trials** (`paradigm.correction_trials: {max_repeats: 3}`, off by
default) serve a missed trial again, straight away, until it is answered
correctly or `max_repeats` corrections have been given
(`paradigms/correction.py`). They are extra: the scheduler underneath never
hears of them, so they use up no planned trial, move no staircase and count
toward no block. Each has `correction_trial: true` and `correction_repeat`
on its row, and the criteria window leaves them out. What is repeated is the
trial's condition, so a side the task draws for itself in `build_trial`,
rather than taking from its conditions, is drawn again. A correction belongs
to the training stage its missed trial ran at: when the stage changes before
it is served (criteria or the operator's stage keys), it is dropped.

Every metric a curriculum names is checked against the registry when the
supervisor is built, alongside the stage-override check. A typo'd metric name
that raised the first time a window filled would mean an hour into a session
with an animal already working.

The window is fed the **scored** record: the same dict written to
`trials.csv`, after the task's `score` hook ran. A derived measure computed
there exists nowhere else, so a criterion could otherwise never gate on one.

The window keeps only part of each record, because it is saved in the
subject's hand-editable state file: the outcome, `completed`, `success`, the
stage, and `rt_ms` — the RT, read from the record field the curriculum's
`rt_key` names (default `rt_ms`; set it when the task's phases write the RT
under another `rt_record_key`). An experiment's own metric reads those plus
any record fields the curriculum lists in `record_fields` (plain values only;
a numpy scalar is kept as the number it is). A stage gating on `mean_rt_ms`
whose session has run `min_trials` completed trials without one RT under
`rt_key` logs a WARNING once: the metric is NaN there, and the criterion can
never be met.

Promotion past the last stage finishes the curriculum. Like any move it is
carried out between trials — the promote key at the last stage only queues
it — and it is logged once; afterwards the last stage's promotion criteria
are no longer judged, but its demotion criteria still are.

### 6.3 What persists, and what a row says

`<data_root>/sub-<ID>/training_state.yaml` holds the stage, completed counts
per stage, the window, and every transition with its timestamp and session.
It sits at the unversioned data root, beside `participants.tsv`, not under a
`v<version>/` folder: an animal's training spans versions of the protocol.
Each transition names its run with the version in front
(`v0.5.0/ses-001_run-01`), because the same numbers can name one run per
version.
Plain YAML on purpose: an experimenter who needs to put an animal back a
stage on a Monday morning should be able to do it with a text editor. A
missing file is a first session, which starts at the curriculum's first stage.
A file that exists but cannot be read (a YAML error, no `stage`, a wrong type,
bytes that are not UTF-8) is refused: `build_session` raises a `ConfigError`
naming the file and the parse error, before a run folder exists or a window
opens, and the file is left exactly as it was. Starting over instead would
give a trained animal a first-stage session because of one typo in a hand
edit — weeks of shaping wasted, and read as a behavioral regression. The
message gives the two ways forward: fix the file and start again, or — to
start the subject over at the first stage on purpose — rename it in the same
folder (for example to `training_state.unreadable.yaml`) and start again.

The saved stage must be text, completed counts must be nonnegative integers
(not booleans), and the window and history must be lists of mappings. These
types are checked on load rather than coerced or left to fail mid-session;
custom fields inside window and history entries are retained.

Every trial row carries `stage`, `stage_completed_trials`, `reward_scale` and
each ramped parameter's current value (`ramp_<path>`) — which is what makes a
training session's data analysable on its own, rather than only in the
company of the curriculum file that produced it.

### 6.4 Runtime control

Transitions happen **between trials only**; a stage change mid-trial would
record one row at a difficulty that was true for part of it. The
experimenter's keys — `bracketright` promote, `bracketleft` demote, `h` hold
automatic transitions — reach the runner through an engine hook
(`on_session_command`) that passes on any command the frame loop has no
opinion about, so the engine stays ignorant of what a curriculum is. Each
transition emits the reserved `STAGE_CHANGED` event.

`SessionRunner._apply_stage_transition` is the single choke point every
transition flows through, and it re-reads `supervisor.reward_policy` there: a
stage rebinds `task.reward` to a scaled copy, and the runner's reward payer
(`session/reward_payer.py`) pays from its own reference, so without the
refresh the pump keeps delivering the previous stage's amount while every row
stamps the new scale.

Teardown calls `supervisor.restore_base()`, putting the task's `params` and
`reward` back as handed over — a `Task` instance can outlive one session, and
stages are applied by mutating it in place.

## 7. Multi-device data

A session is only half the record when there is a neural recording beside it.
This is the other half: making the two findable, alignable, and checkable.

```mermaid
graph TB
    subgraph during["during the session"]
        REC["RecordingSystem.annotate_session()"] --> PTR["recording_pointer.yaml<br/>(in the run dir, hashed by the manifest)"]
        SYNC["TTL sync lines"] --> NEURAL["the recorder's own files"]
    end
    subgraph after["afterwards"]
        RUN["run dir<br/>trials · events · frames · snapshot · manifest"] --> LOAD["load_run()"]
        LOAD -->|"line map read from the snapshot"| FIT["fit_alignment()"]
        NEURAL --> NIDQ["io/spikeglx: digital-word edges"] --> FIT
        FIT --> ART["alignment_spikeglx.yaml"]
        FIT --> PD["photodiode: measured display latency"]
        LOAD --> REP["alhazen report → report.yaml"]
        FIT --> REP
        PD --> REP
    end
```

### 7.1 The pointer, written before trial 1

Most acquisition software cannot be annotated programmatically, so alhazen
records what it *can*: a `recording_pointer.yaml` in the run directory naming
the system and where its files are expected. It is written before trial 1 —
by `SessionRunner.run()`, right after the snapshot — so a crashed session
still says what it was recording against, and the manifest hashes it like
everything else. It used to be written by the builder, and a build refused
after it (a tracker that would not connect) left the file behind in a folder
that was never a run; now the build writes no file at all, and a refused one
removes its folder (§10). `load_run` reads a blank trials table as an empty
DataFrame when the session ended before recording a trial; its events and
manifest verification remain available. Other CSV parsing errors still raise.
`check-rig` covers the recorder
too — the failure that actually happens is an acquisition host's share that
did not mount, and it should be found on an empty rig.

### 7.1a Is it saving? (`recording.verify`)

A reachable data folder is not a recording: SpikeGLX can be acquiring with
saving off, or saving under yesterday's run name. With
`devices.recording.verify` set, its command server is asked, with the SDK's
documented calls:

| Call | What it says |
|---|---|
| `isRunning` | "currently acquiring data" |
| `isSaving` | "currently running AND saving data" |
| `getRunName` | the run's base name |
| `getLastGT` | the gate and trigger in use; `{-1,-1}` if no file is written yet |
| `getDataDir` | the recorder's data directory, as its own machine names it |

The answer (`RecordingStatus`) is one of `saving`, `acquiring_not_saving`,
`not_acquiring` or `unavailable`. It is **verified** only when every call
answered with what that call returns, and the answers say this session is
being saved:

- acquiring and saving;
- a run name that is not empty or blank, and a data directory likewise;
- a gate and trigger that have a file (not `-1`);
- what the rig file declares: `expected_run` if it names one, and
  `run_glob`, which the run's folder `<run>_g<gate>` must match (the
  default `*_g0` therefore expects gate 0);
- once a session has started, the run, gate and reported directory it
  started on. The trigger may move on: a triggered run writes a file per
  trigger. The directory is compared with the recorder's own earlier
  reply, never with this machine's name for the share (`D:/SGL_DATA` there
  is `/mnt/acq/SGL_DATA` here): the same run name reported somewhere else
  is another recording, and is a `RECORDING_STATUS` change.

`unavailable`, which is never a pass, is everything that is not an answer:
a call that fails or raises anything at all, bindings that are not
installed or are older than a call (`getLastGT` missing from a legacy
wrapper), a server that does not answer, a reply of the wrong kind (`None`
for a name, a gate that is not an integer), `isSaving` without
`isRunning`. None of these escapes as an error: `record` writes it and
runs, `require` refuses with the reason.

The calls are sequential, so the recorder can change between them.
All five are therefore asked a second time; if any answer differs the
query is made once more, and a recorder still changing is `unavailable`. Answers from two
moments are never put together.

**What verified does not say.** It is the recorder's word. The file base
and directory are what SpikeGLX reports, not a file this machine saw. What
it did see is written beside it, as `files_on_share`, and kept apart:

- `data_dir` is taken to be this machine's view of the recorder's data
  directory. It is optional evidence: a share that is absent or unreadable
  is said (`run_folder_found: false`, or `looked: false`) and changes
  nothing.
- Only SpikeGLX's own files for the named trigger count:
  `<run>_g<N>_t<M>.` followed by `nidq`, `imec<K>.ap`, `imec<K>.lf` or
  `obx<K>.obx`. `binaries` lists each `.bin` with its place inside the
  run folder and its size (two probes' folders may hold the same name;
  both are listed); `metadata` counts the `.meta` files. A notes file or a
  sorter's output with the same beginning is not the recording.
- `growing`, from the second look on, compares a binary with itself only:
  the same place in the run folder, the same device and inode, not
  smaller, and still beginning with the bytes it began with (the first
  64). A file that was moved, replaced or rewritten is another file and is
  not compared. `growing` is true when a file so compared is larger,
  false when none is, and absent when continuity could be shown for no
  file (or the filesystem gives no inode). It is given only for the same
  reported recording (run, gate, trigger and directory).
- The device, inode and first bytes are held in memory for the comparison
  and written nowhere; nothing above the run folder is written.
- None of it changes `verified`: "the server says it is saving" and "a
  file was seen to grow here" are two statements.

| `verify` | At session start | Between trials |
|---|---|---|
| `off` (default) | nothing asked, as before | nothing |
| `record` | asked, written, nothing refused | read, changes written |
| `require` | asked; not verified: the session does not start | read, changes written |

- **The pass belongs to the run.** It is taken in `annotate_session`, for
  this subject, session and run, and written into that run's
  `recording_pointer.yaml` (`verification`: state, run name, gate, trigger,
  the file base `<run>_g<N>_t<M>`, when it was asked and for which run).
  `check-rig` reports the same status as evidence, marked rig-level: it is
  bound to no session.
  The two are separate questions: `check-rig` says the recorder was saving
  when the rig was checked, the pointer says it was saving when this run
  began, and neither stands in for the other. This answers the finding
  that "the check only confirms that a folder exists, and the session
  records a wildcard, not the actual run": the pointer keeps the wildcard
  (`expected`) and now also the run SpikeGLX named.
- **Between trials nothing waits.** A `RecordingMonitor` thread owns the
  connection and asks every `poll_s`. The session reads the stored answer
  after each trial. An answer not renewed for three poll periods (and at
  least 5 s) reads as `unavailable`.
- **A change is written, and the session carries on.** A different answer
  than the last one reported becomes a `RECORDING_STATUS` event and a log
  line, a warning when unverified. `session.json` gets `recording`: the
  start and end status, the reads, how many found it unverified, the
  changes. Stopping a session with an animal in the chair is the operator's
  decision; `require` refuses only before trial 1.

### 7.2 Alignment

Two machines, two crystals, two ideas of what a second is. The TTL pulses put
the same events in both records; `fit_alignment` fits
`recording_time = offset + scale × session_time` and reports how well.

Three rules:

- **The line map comes from the run's own snapshot**
  (`RunData.sync_event_lines`), never from a caller's idea of the rig — a
  notebook that re-declares the channel map will one day be wrong about a
  session it was not written for.
- **Unmatched pulses are counted, never absorbed.** The fit seeds from an
  exhaustive search over endpoint pairings, refines by alternating
  nearest-pulse matching with refitting, and *refuses* when too few events
  match: two records of different sessions would otherwise produce a
  confident-looking transform. It refits offset and scale on the **final**
  match set, since a loop that stops on its iteration cap holds a match set
  one round newer than its last fit.
- **The seed search reaches past a late start.** A seed pairs one of the
  first few events with one of the first 8 pulses, and one of the last few
  events with one of the last 8; each double pairing fixes offset and scale
  exactly, and a scale outside 0.99–1.01 is discarded. Anchoring only the
  very first and last event, as it once did, refused any recording that
  started late or stopped early: that event has no pulse, so every seed tied
  it to another event's. How many events is set by the matched threshold —
  with 80% of 500 required, up to 100 may go unmatched, so events 0–100 are
  tried at each end; any later start is refused whatever the seed — and
  capped at `MAX_SEED_EVENTS` (128). Both refusals say how many events and
  pulses were compared at each end, so a late start is recognisable, and the
  matched-fraction refusal writes the fraction with as many decimals as it
  takes to be visibly below the threshold — "79.8% < 80%", never
  "80% < 80%" (the rule frame QA uses too, §10.2).
- **Cost stays bounded.** Seeds that draw the same line (event *i* with pulse
  *a* and event *i+1* with pulse *a+1*) are scored once; every seed is
  screened against 64 events spread over the session, and only the best 256
  are scored against all of them. A 500-event session aligns in about a
  tenth of a second; a 5000-event one missing its first 120 in a few.
- **A tie is refused, not broken by luck.** On a perfectly regular train
  with an end pulse missing, pulses 0–4 fit events 1–5 exactly as well as
  events 0–4. When a second map that places events more than a tolerance
  away explains as many events, and the winner does not fit at least twice
  as closely, the fit refuses and says the events are too evenly spaced.
  Real sessions vary from trial to trial; ±20 ms of variation against 0.1 ms
  of clock noise is already decisive. Ranking by closeness is also what
  keeps a stray pulse one trial-gap before the session from moving the whole
  map by a trial: both maps then explain every event, and only the right one
  fits to the clock noise.

```mermaid
graph LR
    EV["first / last N events<br/>(N = unmatched budget + 1, ≤ 128)"] --> SEED["every pairing with the<br/>first / last 8 pulses<br/>scale within 0.99–1.01"]
    PU["first / last 8 pulses"] --> SEED
    SEED --> DEDUP["one seed per distinct line"]
    DEDUP --> SCREEN["screen on 64 spread events<br/>keep the best 256"]
    SCREEN --> SCORE["score on every event<br/>most matched, then closest"]
    SCORE --> REFINE["match ↔ refit, then final refit"]
    REFINE -->|"matched < threshold"| R1["refused: too few matched"]
    REFINE -->|"an equally good different map"| R2["refused: too evenly spaced"]
    REFINE --> OK["AlignmentFit"]
```
- **The fit is an artifact.** `alignment_<system>.yaml` beside the data,
  because an alignment recomputed next year with a different tolerance is a
  different alignment.
- **Acceptance limits are the caller's.** `AcceptanceLimits` (rms residual,
  largest residual, drift in ppm; `--max-residual-ms`,
  `--max-residual-peak-ms`, `--max-drift-ppm`) refuse a fit past them. With
  none given nothing more is refused, as before they existed; the artifact
  then says `limits: null`, and a fit past 1 ms rms or 500 ppm carries a
  warning. A session fit and a probe's map take the same limits.
- **Which bit an event reached** (`recorded_bit_map`) is read from the run's
  snapshot: `sync.event_lines` (an NI line or a `DATAPIXX3/dout<N>`) and the
  latched word's `sync.visual_trigger.event_bits`. The recorder input an
  output is wired to is, in order, `--sync-bit EVENT=BIT`, the run's
  `sync.recorded_bits`, and failing both the output's own number. The
  artifact records the bit and which of the three said so.
- **The digital word is located from the meta's own layout**
  (`spikeglx.stream_layout`), never taken to be the last channel. SpikeGLX
  can acquire the word and save only analog channels, and the last channel
  is then a voltage whose bits would be read as sync lines. The saved counts
  (`snsMnMaXaDw`; `snsApLfSy` on a probe; `snsXaDwSy` on a OneBox), the
  acquired counts (`acq...`), `snsSaveChanSubset` and `nSavedChans` must
  agree with each other. A word is asked for by its place in the *acquired*
  stream and found through the saved subset; one that was not saved is
  refused, not replaced by the next. A field that is present and damaged is
  refused, never read as absent. A meta with only acquired counts (an old or
  hand-written file) is accepted when they add up to `nSavedChans`.

### 7.2a Each probe's own clock

The session fit ends at the NI stream. Spike times are in a probe's seconds,
and each probe runs on its own clock, so `analysis/streams.py` gives every
probe a `StreamMap` to NI time from the one signal all streams record: the
run's sync square wave. Where the wave is comes from each stream's meta
(`spikeglx.sync_source`), following SpikeGLX's own use of the fields
(Metadata_Help; `Sync.cpp`, `ConfigCtl.cpp`, `CniCfg::vToInt16`):

| Stream | Where the wave is |
|---|---|
| probe, OneBox | bit 6 of its SY word |
| NI, `syncNiChanType=0` | acquired digital line `syncNiChan`: word `// 16`, bit `% 16` |
| NI, `syncNiChanType=1` | acquired channel `syncNiChan` (an MA or XA channel), rising through `syncNiThresh` volts |

The analog threshold is converted to counts as SpikeGLX does
(`counts = V * gain * niMaxInt / niAiRangeMax`, gain `niMAGain` on an MA
channel and 1 on XA). Without `syncNiThresh`, the range or the gain the wave
is not read: the trace's midpoint is not SpikeGLX's threshold. Three sources,
one result:

| Source | Flag | What is read |
|---|---|---|
| edges | `--probes` | the wave's rising edges in each binary |
| CatGT | `--catgt DIR` | CatGT's extracted edge files (`*.xd_<word>_<bit>_<ms>.txt`, `*.xa_<word>_<ms>.txt`) |
| TPrime | `--tprime imec0=IN,OUT` | a file of times in the probe's clock and TPrime's output for it |

Edges are paired one to one, within a quarter period. The map is piecewise
linear through the pairs, as TPrime's is; the straight line through them
gives the drift and residuals the limits apply to. With both `--probes` and
`--tprime`, the edge map is kept and the report says how far TPrime's
conversion is from it. Each map is written as
`alignment_<system>_<stream>.yaml` with the paired times beside it
(`..._edges.csv`), both listed in the manifest.
`StreamMap.stream_to_session(fit, spike_times)` takes a probe's times to
session time through both maps.

A pulse width alone does not make a CatGT file the sync wave. Per stream,
the file is the one the caller names (`--catgt-edges nidq=FILE`), else the
one CatGT's fyi file names (`sync_imec0=...`), else the one whose name puts
it on the wave's channel: bit 6 of the SY word, whose column comes from the
probe's or OneBox's own meta (bit 6 of some other word is not evidence), and
for NI the word and bit (or analog channel) the NI meta gives. None or two of these is
refused, as is a pulse width that is not half `syncSourcePeriod`.

Files whose names say they come from different runs, gates or triggers
(`<run>_g<N>_t<M>`) are refused, for binaries and CatGT files alike.

**Which clock a map refers to.** The session fit is made against the raw NI
binary, and records which one (`recording`). A recording is identified by
`spikeglx.RecordingIdentity`, never by its name and length, since two
recordings can share both.

It is a digest of the exact file as it is on this machine (resolved path,
device, inode, size, modification time), joined with the metadata that
defines the sample clock (rate, channel count, sample count, `firstSample`).
Nothing is read from the binary. The base name is kept beside it for
display (`recording_name`); only the digest is written, so no directory
reaches an artifact.

The key matches only the same unmodified file. **A copy, a move or a
rewrite is a different recording**: a session fit made from one copy and a
probe map made from another do not chain, and a map saved before the files
were moved does not match a fit made after. Make the fit and the maps from
the same files in one `alhazen report` call. That is the conservative
direction; the other is spikes assigned to the wrong session.

The meta's `fileSHA1` is not used for this. It is what the sidecar says the
checksum is; a copied or stale meta beside a different binary of the same
size says the same, and checking it would mean reading the whole binary. It
is kept on the identity as `stated_sha1`, advisory only.

A probe map is chained with that fit (`stream_to_session`,
`session_to_stream`) only when its reference times are *shown* to be in
that same binary's seconds:

| Map from | Reference clock |
|---|---|
| the binaries | the NI binary itself: verified |
| CatGT | verified when CatGT's NI edges are the raw binary's own: the same count, each within two samples |
| TPrime | verified when the edge file TPrime was given as `-tostream` (`--tprime-tostream FILE`) passes that same check |

Concatenated or re-extracted output is not assumed to keep the raw file's
time origin, even under the same run name. A map that fails the check, or
has nothing to be checked against, is kept and saved as a map of its own
(`reference_clock: {verified: false}`), reported as standalone, and refused
by every chaining call.

The input side is recorded the same way and separately (`input_clock`):
which probe binary's seconds the map takes. It is known for a map read from
the binaries, and for CatGT's or TPrime's probe edges only when they are
that binary's own sync edges. A verified NI reference says nothing about
it. Two maps are compared (`disagreement_ms`) only when they are maps of
the same stream and both sides of both are verified and equal. Chaining
does not check the input side: that the spike times handed over are in the
map's input clock is for whoever sorted them to know. Files that name a different run or
gate than the raw NI binary are refused outright. For TPrime the check shows
that the named file is the raw NI clock; that TPrime was run with it is the
caller's word.

A pairing shifted by whole periods cannot be seen: the wave is periodic, and
the pairing assumes the streams of one run started within a quarter period
of each other, which SpikeGLX arranges. Every map says so
(`not_detectable` in its yaml, "cannot be detected" in the report), however
good its fit.

### 7.3 Measured display latency

The patch turned white on exactly the flip carrying an event; the diode
recorded when the screen really changed. Mapping the event's software time
through the alignment and taking the first edge at or after it gives display
latency — measured, not assumed. Reported as a median with a
median-absolute deviation, so one mismatched edge cannot double the apparent
jitter, and never matched backwards, since the screen cannot change before
the flip that changed it. An edge is given to the earliest event that can
claim it and to no other: two armed events on neighbouring flips light the
patch once, and the second measured against the first one's edge would read
a frame short.

Beside it the report gives **photodiode minus TTL** for each armed event
whose TTL is in the recording (`diode_against_ttl`): both edge trains from
the NI stream, so no clock fit and no software time, paired by the signed,
bounded, one-to-one rule (`pair_edges`). A diode edge before its TTL is a
negative number, not a missing match.

Before measuring anything, the loop checks that the channel is plausibly the
diode's: the patch flashes once per armed event, so a channel carrying more
than a few rising edges per armed event is refused by name. An unconnected
analog input is noise, its own min/max puts the auto threshold in the middle
of that noise, and a crossing lands just after every event — producing a
confident near-zero display latency that an analysis would then subtract from
every timestamp.

Sync-line numbers are read with an **end-anchored** pattern
(`line\s*(\d+)\s*$`). Unanchored, any earlier `line<digits>` wins, so a device
path under a directory called `baseline5` resolves to bit 5 — a confident
answer about a wire nobody chose.

### 7.4 `alhazen report`

```
alhazen report --run <run_dir> [--neural <spikeglx_run_dir>]
               [--max-residual-ms MS] [--max-residual-peak-ms MS] [--max-drift-ppm PPM]
               [--sync-bit EVENT=BIT] [--probes] [--catgt DIR] [--catgt-edges STREAM=FILE]
               [--tprime STREAM=IN,OUT] [--tprime-tostream FILE]
```

Prints and writes `report.yaml`: identity and seed, trial counts per outcome,
frame QA (dropped count, rate, worst interval, **and drops per trial** — a
session's total says nothing about whether they were spread evenly or all
landed in one trial's stimulus), the manifest verdict, and — with `--neural`
— the alignment summary, the measured display latency, and **events emitted
against pulses recorded for every mapped sync line**, not only the one the
alignment fitted on. A line that was wired but never pulsed is a rig fault
the busiest line's fit cannot reveal.

A frame table without `interval_s` still contributes frame and drop counts;
with no measured intervals, its reported worst interval is 0, as for an
empty table.

`completed_rate` reads the row's own `completed` column, which the engine
stamps in `_finalize`. Counting every row whose outcome was neither `PAUSED`
nor `ABORTED` is wrong for any experiment whose incomplete outcomes have
their own names — a broken fixation writes a row, so a shaping session's
engagement rate would read as 100% however the animal did.

Exits non-zero when the manifest failed or an alignment was refused, so it
can gate a pipeline. Every number is printed, including the good ones: "0
dropped frames" belongs in the record, not merely in the absence of a
warning.

**Anything written into a run directory is recorded in its manifest — and
only that.** `verify_manifest` reports an unlisted file as a problem, so
`AlignmentFit.save` and `SessionReport.save` both call `add_to_manifest`
with the file they wrote. Otherwise the first report leaves an unlisted file
behind and every later report — and every `load_run` — comes back not-ok,
i.e. the tool breaks the thing it exists to check.

They do not call `write_manifest`, which hashes the whole directory. That is
for the session's teardown, when every file there is the session's own.
Called by a report, it recorded a file damaged since the session under its
damaged hash: the report said "hash mismatch" once, and every check after it
said "verified". `add_to_manifest` replaces only the entries of the files it
is given, so the damage stays detectable. A run with no manifest (its session
never finished teardown) is not given one after the fact; the report still
writes its file, and a warning says it went unrecorded.

### 7.5 Results bundles

An analysis that writes a CSV and nothing else cannot be reproduced — not
because the code is gone, but because *which inputs, which parameters and
which version produced that particular file* is gone.

`ResultsBundle(out_dir, parameters=…)` is an output directory plus a
`manifest.json` recording exactly that: every input with its sha256 and size
(a directory input — a recording — is recorded by name and contents instead,
since hashing gigabytes to identify it costs more than it is worth), every
table written, the parameters, and the alhazen version that produced them. An
empty result still writes its file: nothing on disk is indistinguishable from
the analysis never having run, which is the question the bundle exists to
answer. Inputs are hashed by the same function the run manifest uses
(`data.manifest.sha256_file`), so the two can be compared.

An `out_dir` that already holds files is reused — a report re-run into its
own `analysis/` directory is the normal case — but not silently: opening the
bundle logs a warning listing them, and the manifest's `preexisting` lists
every one this bundle did not rewrite, so an earlier run's leftover output
cannot pass for this run's.

### 7.6 Readers

`analysis/io/` holds the file formats: `spikeglx` (meta, memory-mapped
binary, digital-word bit extraction, analog channels), `kilosort` (spike
times, clusters, curation labels), `eyelink`/`asc` (EDF→ASC conversion with
an error that names the Developer's Kit, and a parser where a blink is NaN
rather than a position at the origin, and sample lines are read only
between a block's `START` and `END`, so the bare coefficient lines after a
calibration's `!CAL` messages are not samples), `viewpixx` (a TRACKPixx3 run's
`*_gaze.csv` and `*_gaze-messages.csv`: an affine device→session clock
**fit** from the two-clock message pairs that refuses a residual worse than a
sample period, a sample table in degrees where a lost eye or a blink flag is
a NaN row rather than a missing one, `event_times` and `trial_spans` from the
messages, and `gaze_frame` as an explicit setting, defaulting to the centred,
y-up frame a TRACKPixx3 this backend calibrated reports — measured on the rig,
and guarded by a check that refuses a run whose tracked gaze mostly falls off
the panel, which is what the wrong frame looks like. `read_run_binocular`
reads the same file keeping both eyes, for an experiment whose measurement is
the relation between them: one eye is not a reduced version of a vergence
measurement but none of it, and each eye carries its own `tracked` flag so
that one eye lost while the other tracks stays visible and usable. The
file's `Left` and `Right` are VPixx's, the sides of the camera image:
`read_run` reads the side a run's `EYE_USED` mark names and reports the
subject's eye it is, and `read_run_binocular` names its columns by the
subject's eyes when the run's `SUBJECT_EYES` marks, or the caller's
`camera_left_is=`, say which side is which. The rig file states it
(`eyetracker.camera_left_is`) and `devices/eyetracker/eye_naming.py` is the
one place the two namings are converted; a run recorded before 2.2.1, whose
`EYE_USED` named VPixx's eyes the other way round, is read through its mark
— see [Which eye is which
on a TRACKPixx3](eye-tracker.md#which-eye-is-which-on-a-trackpixx3)), and `session` (a run directory, manifest-verified, returned as
typed pandas DataFrames — a `csv.DictReader` row hands back
`row["success"] == "False"`, and `"False"` is truthy). All are tested against
synthetic files written by `tests/fixtures_neural.py`, so each test can say
what should come out rather than only that nothing crashed — and the viewpixx
reader also against `tests/fixtures/trackpixx3/`, the header and messages of
a real recording, because its column names are the device's (`Timestamp`,
`Left Screen X`, VPixx's own `Right Fixaion`) and a fixture written in the
names the reader wanted once let it ship unable to open a real file.

An experiment's own analysis composes them: the
[rf-mapping](https://github.com/sh4r11f/rf-mapping) experiment, for one,
rebuilds its probe grid from the run's **own snapshot**, takes flash
onsets from the flip-stamped events, spikes from `io/kilosort`, and the
clock map from `sync` — recomputing offline what its live map estimated
during the session.

## 8. Scenes

Stimuli designed in
[illusion-studio](https://github.com/sh4r11f/illusion-studio) and run
unchanged in experiments. A scene is JSON — shapes, gratings, dot fields, and
expressions that animate them — and the same file produces the same picture
in the studio and in a trial.

The full treatment, including the subset table, the language's
JavaScript-not-Python semantics, and the measured pixel tolerances, is in
[`scenes.md`](scenes.md). Four things are worth knowing here:

- **The primary renderer is headless.** `headless_render(scene, params, time,
  width, height, dt)` returns a numpy array with no display, no window and no
  renderer, and the display path blits it. So what an experiment shows is
  exactly what a test inspects, on a machine with nothing installed.
- **Scene time follows the measured flips.** `SceneStimulus` adds up the `dt`
  its phase passes, which is the measured duration of each frame shown. A
  dropped frame moves the scene on by the time it actually took, and the
  picture due in between is never drawn. The same scene, params, `time` and
  `dt` always give the same pixels, but two runs of a trial show the same
  frames only if their flips took the same times. A sequence that must
  repeat exactly needs a schedule indexed by frame (`FrameTimeline`, §5.2);
  see [`scenes.md`](scenes.md#what-a-run-shows).
- **Expressions are parsed, never `eval`'d**, and are pinned to the studio's
  own TypeScript by a fixture generated from it — including where the
  language is deliberately not Python (`round(2.5)` is 3, `-2 ** 2` is 4).
- **Out-of-subset scenes are refused by name and path.** A renderer that
  silently skipped a text layer would produce a stimulus that looks almost
  right, which in a psychophysics experiment is worse than one that refused.

Against the studio's own Skia-rendered reference images: everything computed
per pixel rather than per edge — gratings, Gabors, noise, stripes, dashes, a
translated block — is **pixel-identical**, and shapes differ only on their
anti-aliased rims (0.2–1.4% of pixels). Every reference PNG in the fixtures
directory is in the comparison set; a committed reference nobody compares
against is a file, not a test. The rules that parity depends on — nonzero
polygon winding, centred strokes, arc-length dashes, replacing (not
multiplying) layer opacity, and the dot field's stream-per-dot seeding and
index-ordered signal set — are enumerated in [`scenes.md`](scenes.md).

## 9. The database and the live monitor

Both are *mirrors*: the run directory stays the record, and neither is
allowed to become one.

**`session/database.py`** mirrors each run into one SQLite file per
experiment (`data_root/experiment.sqlite3`, at the unversioned root, holding
every version's runs — each carries its `experiment_version`, which leads its
`run_id`), so a question about a whole season is a query rather than a
directory walk. It lives under `session/`
rather than `data/` because it speaks a session's whole vocabulary —
`SessionConfig`, `InputFrame`, `FrameRecord` — and those sit above `data/`,
which is pure disk and knows nothing about trials. Schema, run-id shape and
size policy: [`database.md`](database.md).

**`live_monitor/`** runs a small HTTP server in a **child process** and pushes a
snapshot between trials. Three properties constrain the runner, and the rest
of the page is described in [`live_monitor.md`](live_monitor.md):

- **It never blocks a session.** The queue holds one unread snapshot; a slow
  or closed browser loses updates rather than stalling a trial.
- **It is read-only until the experimenter pauses from the keyboard**,
  enforced by the server against its own authoritative status rather than by
  the disabled buttons on the page. On entering a pause the runner discards
  whatever is already queued, so a command accepted just before a resume
  cannot fire at the *next* pause.
- **How a trial is answered is the plan's to say, and decided once.**
  `session/runner.py`'s `_response_by(plan)` reads it off the `TrialPlan`: the
  columns a key press is recorded in, and whether the trial is answered by
  eye alone (a phase marked `response_by_gaze`, as `StimulusResponse`,
  `LandingCheck` and `LandingSample` are, and no key column or key `Choice`).
  Two things on the page follow from that one answer: the trial's result line
  (`task/choices.py` `default_line`: "Saccade · correct · 212 ms", never "No
  response"), and, while every trial planned so far is of that kind
  (`SessionRunner._answered_by_gaze`, handed to `live_monitor_state`), what
  an empty Responses panel says. Neither changes what a trial records.
- **The browser draws; it does not analyse.** `live_monitor/panels.py` computes
  every mark in Python, over the whole session and thinned to a bounded
  number of points — so each snapshot costs the same on trial 4000 as on
  trial 40, and no statistic lives in page JavaScript. A live
  analysis (§5.5) obeys the same division: its `panels()` are finished
  payloads (a receptive-field map travels as a `heatmap` form the page
  only renders, checked on its way out by `live_monitor/heatmap.py`'s
  `check_heatmap` — a malformed one is drawn as an error card and logged
  once, never allowed to end the session; its axes, scales, units and
  colour range are in live_monitor.md, "The heatmap form"), appended after
  the spec's own panels. So does the
  session's eye-tracker monitor (`session/eyetracker.py`), whose
  calibration, validation and drift-correction results and camera image
  make up the *Eye tracker* group. The camera's controls are described by
  one vocabulary for every tracker (`devices/eyetracker/camera_setup.py`:
  numbers, choices, actions, measurements and rectangles, each with its
  effect, scope, phases, evidence and disabled reason), filled in by the
  backend (`trackpixx_camera.py`, `eyelink_camera.py`) and checked and
  recorded by the session, which stays the tracker's only owner
  (`session/camera_setup.py`; [Camera setup](camera_setup.md)) — and the runner's own *Frame intervals*
  panel (`panels.frame_intervals_panel`), a histogram of every flip-to-flip
  interval from the `FrameMonitor` in eighths of a frame period: the one
  panel drawn from the frame log rather than the trials, because the
  *shape* is what tells a vsync miss from a flip that never waited for
  vsync (frames under half a period, impossible on a locked panel), and no
  dropped-frame count can. Bins extend through 2.5 periods, including that
  final edge in the last bin; only longer intervals count in the off-axis
  note.

The child starts before the display opens, inside a guard that covers the
whole remainder of `build_session` — otherwise a tracker that will not connect
leaves an orphaned server holding the port. The guard is an `ExitStack`, and
it covers more than the child: everything the build acquires registers its
release as soon as it is held — the child, the window, the tracker once it
has connected (`shutdown(None)`: no recording is wanted from a session that
never began), the sync output, the reward dispenser (or the `QueuedReward`
wrapped around it), the spike source — whether the rig config built the
device or the caller handed it in, because the runner's teardown releases
either. A failure anywhere, or a Ctrl-C, runs those releases in reverse
order; each is attempted even when another fails, and a release that fails is
logged with its traceback rather than raised, so the build's own error is
what propagates. A build that succeeds drops them unrun, and the runner's
teardown takes over.

`devices/automated.py` supplies a scripted subject — gaze that moves from
fixation to a target on `STIM_ON`, alternating key answers after a response
cue — so an unattended machine can run a *visible* demonstration of a real
task through the real engine. It is a device, so it obeys the device
invariants: `get_gaze()` stamps from the **session clock**, received through
`configure(screen, clock)`. That clock is part of the protocol method for
every backend precisely so a backend cannot quietly reach for
`time.monotonic()` and put a second clock in the run.

## 10. Sessions, data, reproducibility

`build_session(...)` wires everything. Before it opens anything it settles
**which experiment and version** the run is filed under
(`config/experiment.py` `session_experiment`: the one a mode found, a version
given explicitly, or the `pyproject.toml` above the task's class — and a
session with none of them is refused), reads the rig and params files the
session was started from for their byte copies (`session/identity.py`
`source_file`), and checks the experiment database's schema
(`ExperimentDatabase.check_schema`): one from an older schema is moved aside
and a new one started, one from a newer alhazen refused. The run folder is then made under
`<data_root>/v<version>/` ([data on disk](data.md)), and released like every
device the build acquires after it: a build refused once the folder exists —
the window refused for its size, a refresh rate that disagrees, a tracker
that will not connect, a scheduler that raises — removes the folders it made
(`SessionPaths.discard_unused`: only those `create` made, only while they hold
nothing it did not make, deepest first), after the window and the devices are
released, so the data root is as it was and the run number is not spent
([rigs](rigs.md) §5). The build writes no file into the folder. `SessionRunner.run()`
then:

1. writes the run's record of itself **before trial 1**, all or none
   (`session/identity.py` `write_run_identity`): byte copies of the rig and
   params files (`rig.yaml`, `params.yaml`), the compact identity card
   `session.json`, and last `config_snapshot.yaml` (a crashed session still
   documents itself) — merged config + seed + the experiment and version
   (`experiment_name`, `experiment_version`, `experiment_version_source`) +
   versions + an environment digest (sha256 over installed distributions) +
   both git trees, the experiment's (`experiment_git_sha`) and alhazen's own
   (`alhazen_git_describe`). One reading of that provenance serves both the
   snapshot and `session.json`. The experiment's tree is the one holding the
   task class's source file (or, with no task, the trial builder's), not
   the folder the session was started from. Both are read with
   `git describe --always --dirty`, so a session run from uncommitted changes to tracked files says
   `-dirty` rather than naming a commit that would not reproduce it; where
   there is no answer they read `not a source checkout` (not in a git
   repository) or `unknown` (git absent or not answering). Every trial row
   is stamped with `experiment_version`, and so are the manifest and the
   database row;
2. registers the subject in `participants.tsv`, at the unversioned data root,
   with the subject's initials when the session was given them (`--initials`;
   required in `run` and `test`). The first session that names a subject's
   initials records them; one that gives the same subject id with other
   initials is refused by `build_session` before anything is written
   (`data/participants.py` `check_participant`: "sub-01 is recorded as HD;
   this session says XY — check the subject number"), and a row from before
   2.0 with no initials has them filled in. Initials are recorded — in the
   snapshot (`config.info.initials`), `session.json` and the registry — and
   never put in a file or folder name;
3. loops: `source.next()` → build → engine → `source.record()` for **every**
   outcome (schedulers own re-queueing) → recorder row for every outcome
   except `PAUSED` (which produced no measurement — its events still land in
   the events table, so the two tables deliberately do not join 1:1). A
   task's params may name `max_consecutive_failures`: after that many
   non-completed trials back to back the runner stops at the pause screen
   with the count and the last outcome as its heading, because a subject
   who is not seeing the stimulus — a calibration that passed but sits at
   the edge of the fixation window — otherwise looks like a session that
   is simply running. The streak is the subject's: a completed trial ends
   it, and so does a `DROPPED_FRAMES` trial (the subject completed it); a
   `PAUSED` trial and a trial the eye tracker cut short neither count nor
   end it; the experimenter's skip counts (§5.3, "System faults"). The
   tracker's dropouts have a streak of their own, the rig's rather than the
   subject's: after `eyetracker.max_consecutive_dropouts` of them in a row
   the pause screen leads with `THE EYE TRACKER DROPPED OUT ON 3 TRIALS IN A
   ROW` and what the tracker said, because each of those trials is served
   again and the session would otherwise loop on a dead tracker. A
   `BlockPlan` leaves a break when a block ends and
   another follows (`take_block_break`), and the runner takes it before
   the next block's first trial: the pause screen headed `BLOCK 3 OF 6
   COMPLETE — REST`, in its own colour, until SPACE — a rest is never the
   screen a fault puts up. Under `validate_after_break` that SPACE first runs
   the V key's validation, inside the same PAUSED … RESUMED, and the break
   ends once it passes or the experimenter resumes on one that did not
   ([eye tracker](eye-tracker.md#validation-at-block-breaks));
4. teardown attempts every step regardless of earlier failures (recorder →
   frame log → device and display closure → close log file → manifest → database),
   re-raising the first teardown error only if nothing else is propagating.
   A Ctrl-C during a step
   abandons that step only: the rest still run, the run is recorded as
   `failed`, and the `KeyboardInterrupt` is raised at the end; a second
   Ctrl-C abandons the rest of teardown, so one hung on a device can still be
   escaped. The recorder attempts both table writes even if one fails, logs
   each error and raises the first, so a trials-file failure cannot discard
   the event stream. The live monitor's final state is built while the devices
   are held
   and saved once they are released, so a step that fails in between (a
   tracker whose shutdown cannot retrieve its recording) is in the saved
   status as it is in the database's: `failed`. It runs however the
   session ends, including in a step before the loop — attaching
   `session.log`, registering the subject, the first live monitor publish —
   because by then the builder has opened the window, connected the tracker
   and started the reward, sync and spike devices and the live monitor's child
   process. A session whose snapshot could not be written never started: a
   run directory without one is not an analysable run, so teardown releases
   every device (the tracker without a destination for its recording),
   writes nothing into it — no data files, manifest, saved live monitor,
   database row or training state — and, last, removes the folders the
   build made for it, as a refused build does. The same holds for a session
   refused by the registry check at the start of `run()`.

The runner itself keeps the trial loop and the session's lifecycle (setup,
live monitor publishing, the session log's structure, teardown). Three
decisions it used to hold in shared fields and long methods live in
module-private collaborators it builds from its own constructor arguments,
so the constructor `build_session` calls is unchanged:

- `session/streaks.py` — `StreakMonitor`, which trials count toward the
  subject's failure streak and the device's dropout streak, and when either
  stops the session. Decisions only, no I/O: it returns the streak that
  reached its limit, and the runner writes the WARNING and raises the pause.
- `session/reward_payer.py` — `RewardPayer`, the pay rule (`earned`), its
  delivery at the end of a trial, and the words a fault trial's log line uses
  for what was paid. The runner rebinds its `policy` on every stage change.
- `session/pause_control.py` — `PauseController`, every pause from raised to
  resumed or quit: the unattended, keyboard and live monitor loops, a rest that
  resumes by itself, the menu's procedures, manual reward and stage keys, a
  resume that owes a validation first (a block break under
  `validate_after_break`), and the RESUMED event.

```mermaid
flowchart LR
    RUN["SessionRunner<br/>trial loop · lifecycle · live monitor · session log · teardown"]
    RUN -->|"count_failure / count_dropout<br/>(outcome, fault, row)"| SM["StreakMonitor<br/>pure decisions"]
    SM -->|"FailureStreak / DropoutStreak<br/>(heading) or None"| RUN
    RUN -->|"deliver(ctx, outcome, fault)"| RP["RewardPayer<br/>pay rule + delivery"]
    RP -->|"REWARD / NO_REWARD / REWARD_FAILED<br/>through the runner's emitter"| RUN
    RUN -->|"handle(record, fault, rest,<br/>validate_before_resuming)"| PC["PauseController<br/>both pause loops + menu actions<br/>+ a break's owed validation"]
    PC -->|"publish · emit · stage commands<br/>through the runner's hooks"| RUN
```

The collaborators log under the runner's logger name
(`alhazen.session.runner`), so `session.log` reads as it always has.

`session.log` (UTF-8, attached at the root logger at INFO) is meant to be
read as the record of the session's *structure*, so what it carries at INFO
is exactly that: `session start` (identity and seed), a `devices:` line naming
each device's backend, one `setup:` line per thing the mode decided before
trial 1 (`ModeSession.describe()` — reductions, stood-down devices, a
run-mode task that never declared its instructions; the terminal is not part
of the run directory), `block N of M starts/ends` from
`BlockPlan`, every calibration / validation (with per-target errors) / drift
correction verdict, one line per trial (`trial 12 attempt 1: CORRECT`, with
the abort or frame-QA reason where there is one, or the fault a closing
phase flagged), one line per trial that dropped frames (per-frame drops are
DEBUG; the frame log holds every interval), one WARNING per trial lost to a
system fault (the cause — for a tracker dropout, in the tracker's own words —
what the subject was paid, or that the task sets no `on_fault`, and that the
trial will be served again), one WARNING when a run of dropouts pauses the
session, and a
`session end:` line with the status and outcome counts —
or `session end: FAILED … <exception>` at ERROR, so a log that merely stops is
a crash and one that ends is a session. That line is the first thing teardown
does, before any step can fail, so it says how the *session* ended. When a
teardown step then fails, the run is `failed` in the database, and a second
line at ERROR — `session end: FAILED in teardown`, naming each step that did
not finish — is written just before the log closes, so the log's last
verdict agrees with the database. Only the steps after the log closes (the
manifest, the database row) cannot be reported in it.

On-disk layout per run (see `data/paths.py`; a run folder that already
holds any file is refused; [data on disk](data.md) says what each file is
for, how the version is found and when to bump it):

```
<data_root>/participants.tsv          every subject, across versions
<data_root>/experiment.sqlite3        the mirror of every run of every version
<data_root>/sub-<ID>/training_state.yaml
<data_root>/v<version>/sub-<ID>/ses-<NNN>/run-<NN>_task-<name>/
  ├── session.json   config_snapshot.yaml   rig.yaml   params.yaml
  ├── sub-.._ses-.._run-.._task-.._<YYYYMMDD>_{trials,events,frames}.csv
  ├── session.log   manifest.yaml   figures/
```

The version level is alhazen 2.0's: data recorded by two versions of an
experiment's protocol never share a folder, and run numbers count within a
version (`modes.session.next_run`). What spans versions — the subject
registry, the database, training state — stays at the unversioned root.
Runs recorded before 2.0 sit directly under the root and are still read:
`data.paths.find_runs` lists both layouts, and every reader handed a run
folder (`load_run`, `alhazen report`) is unchanged.

Randomness: one resolved seed → `SeedSequence.spawn` into named streams
(`core/rng.STREAMS`, append-only) — scheduler and task never share bits;
module-level `np.random` is never used.

Durations: `Duration(ms=…)` or `Duration(frames=…)`, with finite, nonnegative
values, resolved once against
the **measured** refresh rate (warm-up flips at build time; `resolve_refresh`
errors loudly if measured and nominal disagree).

### 10.1 Messages are prose unless they say otherwise

`show_message(text, *, reflow=True)` is how the session talks to the subject
— the instructions, `stage: 2`, `REWARD FAILURE — check the pump`. The text a
caller writes is usually hard-wrapped (an `instructions.md` at 80 columns),
and the display wraps it again at its own measure, the smaller of 80% of the
screen's width and 34 letter heights. Left as given, every source line longer
than that measure became a full line and a stub: ragged text, orphaned words,
and a block tall enough to trip the shrink-to-fit that keeps a message on the
screen. So each backend first passes the text through `display.text.reflow`,
a pure function with no renderer behind it:

```mermaid
flowchart LR
    SRC["instructions.md<br/>(hard-wrapped)"] --> RUN["SessionRunner"]
    RUN -->|"show_message(text)"| BE["display backend"]
    RW["REWARD FAILURE — check the pump"] -->|"show_message(text)"| BE
    BE -->|"reflow=True"| RF["display.text.reflow<br/>(pure string work)"]
    RF --> LAY["layout: wrap at the measure,<br/>size the box, shrink if too tall"]
    BE -->|"reflow=False"| LAY
```

The rule, after `\r\n` and `\r` become `\n`:

- a blank (or whitespace-only) line separates paragraphs; a run of them is one
  break, and blank lines at either end are dropped;
- inside a paragraph a line joins the one before it with a single space —
  unless it starts with whitespace or a list marker (`-`, `*`, `+`, `•`,
  `1.`, `1)`, then a space), in which case it keeps its break and its text
  exactly, so an indented key list or a Markdown list survives;
- trailing whitespace goes; spaces inside a line stay, because they align
  columns.

The rule looks at each line alone, which keeps it predictable: a plain line
after an indented one joins it, just as a list item's wrapped text joins the
item. It is idempotent, so a caller that already reflowed loses nothing.

Reflow is on by default because nearly every message is prose. Text whose
every break is meaningful can pass `reflow=False` and is drawn exactly as
given. **Framework code never passes `reflow=` to a backend it did not build
itself**, so a display backend written before the argument existed, taking
the text alone, keeps working. The message with deliberate breaks gets
them another way: the TRACKPixx3's calibration-failed notice is two
paragraphs (what happened, then what to do), which reflow keeps apart. The
pause menu, whose unindented key rows reflow would run together, goes
through `show_menu`, which never reflows.
The built-in backends take the argument the same way — keyword-only, default
`True` — and the ones with no screen keep it: `SimulatedDisplay` and
`testing.FakeDisplay` record `(text, reflow)` in `message_calls`, and the
simulated display logs the text as it would have been drawn.

### 10.2 A percent reads on the side of its threshold

Some messages print a measured fraction, a threshold, or both, beside a
verdict about which side of the threshold the fraction fell on:

| Message | Where it lands | The comparison |
|---|---|---|
| frame QA's recycle reason | the trial row's `frame_qa_reason`, `session.log`, `FrameQAError` | dropped fraction > `max_dropped_fraction` |
| the per-trial dropped-frames line | `session.log` | the same fraction, over or within the same budget |
| the failure-streak pause | the pause heading, `session.log` | the budget alone ("dropped over 10% of their frames") |
| the matched-fraction refusal | `DataError` from `fit_alignment` | matched fraction < `min_matched_fraction` |

Printed with a fixed number of decimals, each could state the opposite of
its own verdict. At the shipped 10% budget, 21 of 209 frames read "(10.0%),
over the 10% budget". A 7.5% budget read "8%". 399 of 500 matched events
read "(80% < 80%)". So all of them write their numbers through
`data/percents.py`:

- `threshold_percent` writes a threshold with the fewest decimals that
  state it: 0.1 is "10%", 0.075 is "7.5%".
- `compared_percents(value, relation, threshold, min_places=...)` writes the
  threshold the same way. It writes the value with the fewest decimals (at
  least `min_places`) whose printed text stands in `relation` to the
  threshold's. `relation` is the caller's own test: `>` for a recycled
  trial, `<=` for a trial within its budget (equal is within), `<` for the
  refusal. Frame QA asks for at least one decimal, the format its lines have
  always had, so "(15.0%)" is unchanged and only a fraction that would round
  onto the budget gains a decimal: "(10.05%)".

Each printed number is a correctly rounded value of its own number; nothing
is nudged across the line. If no number of percent decimals can separate the
two (a threshold within a float rounding error of the value), both are
printed in full as plain fractions, which still reads true. Asking for a
relation the numbers do not satisfy raises `ValueError`, rather than letting
the message state something false.

```mermaid
flowchart LR
    FM["display/frames.py<br/>FrameMonitor.end_trial"] -->|"fraction over or within the budget,<br/>at least one decimal"| P["data/percents.py<br/>threshold_percent<br/>compared_percents"]
    RN["session/runner.py<br/>failure-streak pause"] -->|"the budget alone"| P
    SY["analysis/sync.py<br/>fit_alignment"] -->|"matched fraction below the threshold"| P
    FM --> O1["trial row frame_qa_reason<br/>session.log, FrameQAError"]
    RN --> O2["pause heading<br/>session.log"]
    SY --> O3["DataError<br/>(alignment refused)"]
```

The rule lives in `data` because three layers need it: display, session and
analysis. `config | data` is the lowest line of the layering contract, so
every layer above it, those three included, may import from it. Of the two
packages on that line, `data` is the one kept ignorant of everything above
it; `config` holds the configuration models and their loader.

## 11. Extending

Step-by-step recipes for each seam — stimulus, phase, paradigm, device
backend, display backend, training stage or metric — are in
[`how-to.md`](how-to.md). Four rules apply to all of them:

- **Satisfy the protocol structurally.** Every seam is a `Protocol`, not a
  base class; there is nothing to inherit from.
- **Import the vendor SDK inside the method that needs it**, and raise the
  typed error naming the extra or the installer. If you must subclass one of
  the SDK's classes, do it inside a factory, as `calibration.py` does.
- **Register the name in that seam's `make_*` factory**, which is the single
  place a config name resolves and what both `build_session` and `check-rig`
  call. Give it a config model with a `backend` literal.
- **Ship a simulated sibling in the same change**, so the default test suite
  keeps running with nothing installed.

## 12. The command line

Each command does one thing an experimenter needs, and does it through the
same code a session would — a tool whose "OK" comes from a parallel
implementation is a tool whose OK means nothing.

| | |
|---|---|
| `alhazen new <name>` | scaffold an experiment package: a Task, two rig configs, a task config, tests and a runner. Its tests pass and its session runs before anything is edited |
| `alhazen run --task ...` | run one session of an installed task, found through the `alhazen.tasks` entry-point group; picks the next free run number (within the experiment's version), prompts for subject, session and — in `run` and `test` — the subject's initials if omitted, runs the task's own params file when `--params` is not given, applies its params hook, and shows the subject its instructions (§5.1). An experiment's `run.py` starts the same session through the same dispatch |
| `alhazen validate --rig` | is this config file well-formed? |
| `alhazen rigs` | which rigs can `--rig` name from here, whose is each, and what does each extend? |
| `alhazen rig init` / `rig list` / `rig show` | add a rig config to this machine (the dashboard's sessions run on one of them), list them, or show one ([Rigs §10](rigs.md#10-in-the-dashboard-this-machines-rig-configs)) |
| `alhazen preview --rig --out` | draw every stimulus the experiment declares (`[tool.alhazen] stimuli`) as PNGs at the rig's pixel scale, with an index; no task and no parameter file, because neither changes what the experiment shows. The workspace's Preview images runs it |
| `alhazen stimuli prepare <sources> --out <set-dir>` / `stimuli check <set-dir> [--rig]` | prepare local pictures into an image set with a target mean and RMS contrast and no clipping; measure a set's files again, print the table and the spread, fail on an item outside tolerance, and with `--rig` say whether the set's statistics are luminance on that rig ([Image stimuli](image-stimuli.md)) |
| `alhazen check-rig --rig` | is this rig actually wired? Constructs the real backends; `--pulse` fires the pump and the sync lines |
| `alhazen sim-sorter` | publish the sorted-spike wire contract, so `check-rig` can be rehearsed with no sorter and no probe; `--fault` publishes a named non-conformance instead |
| `alhazen calibrate ruler\|gamma` | draw a bar of a known angular size on the rig's own display and say what it should measure; fit and store a gamma curve from photometer readings |
| `alhazen figures --run` | draw a finished run's section figures (PDF, SVG, PNG) again from its saved live monitor; `--format` and `--out` choose what and where |
| `alhazen report --run` | what happened, and does the data check out? With `--neural`, aligns the clocks and measures display latency |

**Figures.** `alhazen.plotting` draws a run's figures with matplotlib, to
journal rules (89 mm and 183 mm widths, 5 to 7 pt sans-serif, 0.5 pt axes,
the Okabe-Ito palette, editable text in PDF and SVG, 600 dpi PNG). It sits on
the lowest line of the layering contract and imports nothing else from
Alhazen: it is handed the live monitor's panel payloads as plain data, so a
figure and the page show the same numbers and cannot disagree. The session
runner calls it at teardown, after the live monitor is saved and before the
manifest is written, and a failure to draw is logged and never fails the run.
See [figures](plotting.md).

The scaffold is vendored as files under `_scaffold/template/` and rendered
with stdlib `string.Template` — a scaffold needing a dependency to run would
be one more thing between a new user and their first session. Its task names
its own params file (`default_params`, found from the task's own file) and
its instructions (§5.1), so its `run.py` passes only the task and a default
rig, and `alhazen run --task` starts the same session: a new experiment
starts with its two entry points agreeing rather than inheriting a gap
between them. The default rig is the name `"laptop"` (the owner's choice,
2026-10-04; it was the scaffolded `rig-mac.yaml`, by path), resolved as
`--rig laptop` is: the experiment's own `configs/rig-laptop.yaml` once it has
one, else alhazen's shared laptop — the same default the lab's experiments
pass. The shared laptop says `real_data: false`, so a run-mode command that
leaves `--rig` out is refused by `_run_session` as soon as the rig is read —
before the params, the prompts, the params hook and `build_session` — by
`alhazen.modes.real_data_refusal`, which `build_mode_session` and the
workspace's launch call too ([rigs](rigs.md) §5). `run_experiment` fills in
the default rig after parsing, not as the flag's default, so the refusal can
say that no `--rig` was given; the rigs it offers instead are
`config.rigs.collecting_rigs`.

**Every session names its task** (the owner's rule, 2026-10-02). `alhazen
run` always needed `--task`; `run_experiment` now puts `--task` on run.py's
parser in both forms — the table's keys for `tasks=`, the one task's `name`
for `task_class=` — and every command the scaffold prints passes it.
Refusing a command that used to work is a MAJOR change (versioning.md §1,
§4), so from 2.5 to 2.x a run.py command without `--task` still ran what it
ran (`default_task=`, else the first declared; the one task) with a
`FutureWarning` naming that task, and `default_task=` was deprecated with it.
3.0 removed both: the command is a usage error (`parser.error`, exit status
2) naming the `--task` to pass, before anything loads, and `default_task=`
is a `TypeError` saying to delete it. Measure mode runs no task, and training
takes its task from `--stage`; neither needs one named. The workspace sends
`--task` on every mode launch: the Task menu's choice, or for a one-task
project on alhazen 2.5 or later the name its parameter schema reports (`x-alhazen-task`, written by
`cli/workspace_schema.py`), which a launch that cannot read refuses.

```mermaid
flowchart LR
    CMD["run.py command"] --> HAS{"--task given?"}
    HAS -- "yes" --> RUN["that task runs"]
    HAS -- "no, mode measure" --> MEAS["no task runs;<br/>the experiment's folder only"]
    HAS -- "no, mode training" --> STAGE["the --stage's task runs"]
    HAS -- "no, any other mode" --> REFUSE["usage error naming the --task to pass<br/>(2.5–2.x: FutureWarning, then the first task ran)"]
```

The acceptance test **installs** the rendered package (`pip --target`, in a
subprocess), then lists its entry point, runs its tests and runs a session
through `alhazen run` — because packaging is what breaks between a working
checkout and a rig, and injecting `src/` into `PYTHONPATH` exercises none of
it. Marked `slow`; runs in CI.

Every rendered config is **loaded through its real loader** in the scaffold's
tests. Checking that a file exists is not checking that it works: a
`devices:` key followed only by comments is YAML for `devices: null`, which
the non-Optional field rejects.

**The gamma loop closes.** `alhazen calibrate gamma` writes the fit beside
the rig config (`<rig>_gamma.yaml`), and `build_session` applies it through
`display.set_gamma` when the display opens — when the rig arrived as a path,
since a hand-built `RigConfig` has no file for one to sit beside. The path
helpers live in `config/gamma.py` rather than in the CLI, because the builder
sits below the CLI and must not import upward. A measurement made and never
applied leaves every "50% contrast" at 50% of code value rather than of
luminance — an afternoon with a photometer, wasted.

**The monitor is registered, not just described.** A rig config describes a
panel in alhazen's terms; PsychoPy keeps its own per-machine database of
monitors, and that is where Monitor Center writes, where a window looks up a
stored calibration, and what every other PsychoPy script on the rig reads.
`alhazen monitor register` writes one into the other (`display/monitors.py`),
under `monitor.name`, carrying the measured gamma if there is one — and then
looks the record up again and refuses if PsychoPy hands back different
numbers from the ones just written, so a stale file under the same name is
found at registration rather than by the next window. `monitor.name` is the
rig file's stem unless the file says otherwise (`load_rig`): a rig file is
one machine, and two files sharing PsychoPy's one default name would
overwrite each other's geometry. For a file that extends a shared rig the stem
is the experiment file's: it names the machine.

**A rig is named, not pathed.** alhazen ships the machines several
experiments share (`alhazen/rigs/`), and `--rig lab` — like `run_experiment`'s
`default_rig="lab"` — finds the experiment's own `configs/**/rig-lab.yaml`
first and alhazen's shared one otherwise; `alhazen/lab` is always the shared
one, and a path is still that file ([Rigs](rigs.md)). The lookup is one
function in the config layer, `config/rigs.resolve_rig`, which every command
calls, because a second implementation in the workspace or a mode would be a
second answer to "which file is lab". "The experiment" is the task's: the
folder holding its `pyproject.toml` (`config/experiment.find_experiment`),
found only when a name needs it, so a `--rig` path keeps working for a task
with none; without a task it is the current folder.

An experiment rig may say `extends: <shared name>` and only what differs;
`load_rig` merges it over the shared file (sections key by key, anything else
replaced) and validates the result as one rig, so everything below the loader
sees a whole `RigConfig` and nothing else needs to know. Only shared rigs can
be extended and they extend nothing: what a rig builds on is one file, the
same wherever alhazen is installed. A shared rig names no events, because a
session refuses a rig naming an event its task does not declare; each
experiment adds its own. And what is measured on a shared rig's machine — a
gamma fit, measure mode's reports — is kept where the experiment's own file of
that name would be, not inside alhazen's installation, which a reinstall
replaces.

The two then have one rule each. **The config owns the geometry**: every
degree goes through `Screen`, which reads the config, so a registration that
disagrees about width, distance or pixel size is stale and
`display.monitors.resolve` refuses to open a window against it — the
alternative is a session whose deg/px model differs from the one that placed
its stimuli, which nothing downstream could detect. **The registration owns
the calibration**: gamma, luminance grids and colour matrices stay on it, and
re-registering geometry never overwrites them. `check-rig` reports the
comparison, which makes it the one part of the display that can be verified
without opening a window.

**Documentation is checked, not just written.** Every ` ```python ` block
under `docs/` is compiled by a test — the landing page's own example carried
a `SyntaxError` for a whole release, because the docs were prose to every
tool in the repo. `docs/reference.md` is generated from the docstrings by
mkdocstrings, and the site builds under `--strict`.

### Compatibility

The public API is everything exported from `alhazen` and the members
`docs/reference.md` lists for each documented module; any other name is
internal, whether or not it starts with `_`. A deprecated name keeps working,
and warns, until the next major version removes it (`alhazen._deprecation`);
the warning names that version and the replacement.

Three contracts outlast any version because they live on disk:
`core.rng.STREAMS` is append-only, `RESERVED_EVENTS` only ever gains names,
and the run-directory layout changes only in a major version with a
documented migration.

## 13. Testing

`pytest` runs the whole suite with no display, no hardware, no renderer, no
pylink and no nidaqmx installed — fakes live in the public `alhazen.testing`,
and the device doubles (`ScriptedTracker`, `SimulatedReward`, `SimulatedSync`)
in `alhazen.devices` alongside the real backends. `tests/support.py`'s
`SessionHarness` wires a full session to them, reusing the builder's own
closures so there stays exactly one gaze coordinate conversion in the
codebase.

A test that builds a whole session through `build_session` passes it the
session clock (`clock=`), and builds any tracker it hands in on that same
clock. A `FakeClock` there runs the session in simulated time:

```mermaid
graph LR
    FC["FakeClock<br/>(moves only when advanced)"]
    SD["SimulatedDisplay.flip()"] -->|"advance(one frame)"| FC
    RW["runner wait<br/>(ITI, timed rest polls)"] -->|"advance(seconds)"| FC
    FC -->|"now()"| EN["engine: flip stamps, events, t_* columns"]
    FC -->|"now()"| TR["tracker handed in: gaze t"]
```

Every flip is then exactly one frame long, however long the host took to draw
it, so a phase timed in frames always spans the same flips and every recorded
time repeats run to run. Only the simulated display advances such a clock;
`build_session` refuses one on a real display, where the first timed phase
would never end. Left unset, the clock is a `MonotonicClock` made by the
builder, as a real session needs.

Markers: `display` (excluded by default) is reserved for real-window
smoke tests. CI (3 OSes × py3.10/3.12) runs ruff (lint+format), mypy, pytest,
and the import-layering contract.

Four examples double as acceptance tests, each a `Task` subclass:
`minimal_fixation` (a duration-based trial, no devices), `gaze_fixation` (a
gaze-contingent trial driven by `ScriptedTracker` in the default suite, by
`mouse_sim` with a real PsychoPy window, and by nothing at all on the headless rig —
where every trial simply times out), `saccade_to_target` (the four-phase
saccade trial, built from library phases only), and `staircase_detection`
(key responses on interleaved staircases — this one needs a subject, so its
headless equivalent is the test suite).

One test is a probe rather than a regression test: a complete gaze-contingent
trial state machine — four phases, five outcomes — composed from
`alhazen.task.phases` with nothing hand-written, each outcome shown to be
reachable. While that keeps passing, bringing an existing experiment onto the
framework is a matter of its stimuli and its analysis, not its trial logic.
