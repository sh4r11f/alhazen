# Calibrating, validating and drift-correcting the eye tracker

A calibration fits the tracker's gaze model. It says nothing about how good
the fit is, and it does not survive a headrest settling or a camera being
nudged. This page is about the three procedures a session runs on a tracker,
who drives them, where their results go, and what the subject and the
experimenter see while they run.

| Procedure | What it does | How long | Key while paused | LiveMonitor button |
|---|---|---|---|---|
| **Calibration** | fits the gaze model over a target grid | minutes | `C` | Calibrate |
| **Validation** | shows the same targets again and measures the error at each, in degrees | ~1 s per target | `V` | Validate |
| **Drift correction** | one target at the centre; the measured offset is applied to every gaze position from then on | ~1 s | `D` | Drift correct |

All three run **between trials, from the pause screen**, on the session's
clock, and each one goes on the record as an event (`CALIBRATION`,
`VALIDATION`, `DRIFT_CORRECTION`, all reserved names) whose payload carries
the outcome — so an analysis can tell which trials sit between which
calibration and how good it was. A design can also ask for the validation
to run **at the end of every break between blocks**
([below](#validation-at-block-breaks)).

## Who does what

```mermaid
flowchart LR
  subgraph exp["experimenter"]
    K["pause screen<br/>C · V · D"]
    W["live monitor<br/>Calibrate · Validate · Drift correct"]
  end
  K --> M["session/eyetracker.py<br/><b>EyeTrackerMonitor</b><br/>results · GazeCorrection · panels"]
  W --> M
  M -->|"calibrate()"| T["EyeTracker backend<br/>eyelink · viewpixx · mouse_sim"]
  M -->|"validate() / drift_correct()"| P["devices/eyetracker/procedures.py<br/>generic walk over targets"]
  P -->|"get_gaze()"| T
  T -.->|"progress hook"| M
  M -->|"correction.apply()"| I["input provider<br/>(centered px, every frame)"]
  M -->|"CALIBRATION · VALIDATION<br/>DRIFT_CORRECTION"| B["event bus → events.csv"]
  M -->|"Eye tracker section"| D["live monitor panels<br/>Camera · Calibration · Validation · Drift correction"]
```

- **The backend owns the calibration**, because the two real trackers
  calibrate differently: the EyeLink collects and fits while alhazen draws
  its targets and steps it through (`eyelink.py`, `eyelink_drive.py`); the
  TRACKPixx3 is walked target by target (`viewpixx.py`). The experimenter
  sees one procedure with the same controls. Both return a
  `CalibrationResult` — `ok`, layout, target count, which eye, advance mode,
  a note in the device's own words.
- **Validation and drift correction are generic** (`procedures.py`). They use
  the `EyeTracker` protocol's `get_gaze()`, the display, the screen and a key
  source, nothing else — so they run identically on an EyeLink, a TRACKPixx3,
  the mouse and a scripted replay, and are tested on the last of those.
- **The monitor** (`session/eyetracker.py`) is the session's one view of all
  of it: it runs the procedures, keeps the latest result of each, owns the
  `GazeCorrection` the input provider applies, publishes progress to the
  live monitor while a procedure runs, emits the events, and produces the
  live monitor's *Eye tracker* section.

## The calibration guide

During a calibration the subject display shows **nothing but the targets**:
no guide panel, no status line, no heading, no key hints, no result message
(user decision, 2026-10-15). The same holds for validation and drift
correction, and on every tracker path: the TRACKPixx3 walk, the EyeLink's
calibration, and the mouse stand-in's walk.
When C is pressed the screen is cleared to the background, and the first
thing the subject sees is the first target.

**The EyeLink camera image is never on the subject's screen** either (user
decision, 2026-10-15, round 5). When the experimenter opens it (**Show
camera** in the live monitor's Camera setup, during a calibration),
alhazen's calibration graphics assemble the image the tracker sends
(`draw_image_line`), draw the tracker's overlays into it, and hand it to the
live monitor instead of the subject's window, which stays empty. The
experimenter sees it on the live monitor:

- the **Eye tracker → Camera** panel streams it while it is open (8-bit
  grey, the channel the TRACKPixx3's image uses; the tracker's crosshairs,
  pupil box and search limits are drawn white, since the channel carries
  grey only); before the first image of the session the panel says how to
  get one;
- the **Trial view**'s camera box keeps the last image with its age, as it
  does for the TRACKPixx3's last frame;
- the procedure line says `camera image: <the tracker's caption> · shown on
  the live monitor` while it arrives.

What the experimenter needs goes where the experimenter looks instead:

- **The session log** (and the console the session runs in) gets the guide
  once per calibration, headed `CALIBRATION` (TRACKPixx3 and the mouse
  stand-in; an EyeLink calibration starts at once and logs one line):

```
CALIBRATION
tracker   TRACKPixx3
eye       LEFT eye read by the session; both eyes are calibrated
targets   HV5 — 5 targets over 60% of the screen, centre first
advance   MANUAL — press SPACE when the subject is fixating each target

keys
SPACE       accept this target (refused while no eye is in the image)
BACKSPACE   go back one target
S           skip this target: not accepted, not paid; it comes back after the others
N           another picture on this target (picture targets only)
P or ESC    stop and go back to the pause menu — here the previous calibration is kept; once the first target is up it has been cleared

eyes: both tracked

press SPACE to start, P or ESC to go back to the pause menu
```

- **The live monitor**'s procedure guide, a panel at the top of its page,
  says what the wait is for in large type, with the live eye line on the
  TRACKPixx3 — *Calibration* · *Press Space to start, P or Esc to go back to
  the pause menu* · `eyes: both tracked` — then *Target 3 of 5* and the eye
  line at every target, and what failed and what to check if the calibration
  did not take ([live_monitor.md](live_monitor.md), *The procedure guide*).
  The status line it was built from (`calibration guide: eyes: both tracked ·
  press SPACE to start, …`, `calibrating: target 3 of 5 · eyes: left only`)
  is still the state's message. A new stage's first line and each new target
  are published at once, whatever the progress throttle.
  On the TRACKPixx3 the eye line is also logged once per target and whenever
  it changes, and the Camera panel streams the eye image as before.
- **The pause menu** that follows a calibration the tracker did not take is
  headed with the result's note (*CALIBRATION FAILED — the device reports NO
  calibration after the walk — check the camera sees the eyes (position,
  focus, LED), then calibrate again*); it is no longer shown on the subject's
  screen first.

The guide's lines are facts from the rig config and the device, composed by
each backend from `devices/eyetracker/guide.py`:

- **eye** — the TRACKPixx3 fits both eyes and the session reads
  `eyetracker.eye`; the EyeLink's eye is set on its Host PC and the session
  reads whichever the tracker reports. With `eyetracker.monocular: true` it
  is one eye on both trackers, and the guide says so (`RIGHT eye only
  (monocular)`; see [Tracking one eye](#tracking-one-eye-monocular)).
- **targets** — the layout (`calibration_type`) and how many targets it
  stands for, over what fraction of the screen (`calibration_area`), centre
  first.
- **advance** — `eyetracker.calibration_advance`: `manual` (the default; the
  experimenter presses SPACE for each target) or `auto` (the tracker accepts
  a target once the subject holds it — the EyeLink's own automatic
  calibration, alhazen's walk for the TRACKPixx3). Manual is the default
  because a target accepted while the subject looked elsewhere fits the
  model to the wrong point and every sample in the session inherits it.
  The rig's value is where a session starts. The live monitor's
  **Calibration routine** buttons (Manual, Automated) switch it for the rest
  of the session, while paused or in the middle of a calibration; a walk
  that is running follows the choice at once. In the automated routine the
  next target appears once the eye has stayed on the current one for
  `calibration_auto_fixation_ms` (500 ms by default), counted from
  `calibration_auto_settle_ms` after the target appeared. These two are set
  in the rig config only; the page shows them. On the TRACKPixx3, "stayed on
  the target" means the camera kept the eye in view, since there is no gaze
  estimate before a calibration; in a validation or drift correction it
  means gaze held still for that long. The EyeLink takes each fixation
  itself in the automated routine, and is given the sum of the two times per
  target. The fixation time may be 100 to 5000 ms and the settle time
  0 to 2000 ms. Every key
  works as in the manual walk: SPACE takes the target now, BACKSPACE goes
  back one target, and P or ESC stops. Each choice is recorded as a
  `CALIBRATION_ROUTINE` event.
- **Reward** — on a rig with a reward line, the live monitor's Reward
  button delivers one manual reward during a calibration, validation or
  drift correction, in either routine. The target on screen is neither
  accepted nor stepped back, and the reward is recorded as a `REWARD` event
  with `manual: true` (`REWARD_FAILED` if the pump fails). The walk waits
  for the pump, so the target holds still for the length of the pulse train;
  in the automated routine that time counts toward the fixation.
- **eyes: …** — the live line, reread ten times a second on the TRACKPixx3:
  *both tracked*, *left only*, *right only*, or *NO EYE IN THE CAMERA
  IMAGE — check position, focus and LED (accept is refused)*. An eye is
  *tracked* when the device has its pupil and its corneal reflection. When
  an eye has a pupil and no reflection the line names each eye: *eyes: left
  pupil but no corneal reflection, right tracked*
  ([What a TRACKPixx3 calibration measured](#what-a-trackpixx3-calibration-measured)).
  The EyeLink has no live line.

During the TRACKPixx3 walk SPACE is refused while no eye is in the image — a
target accepted blind is the one mistake a calibration cannot recover from —
and each refusal is logged with the target it was on.

One press of SPACE is enough. A key pressed while the walk is busy between
two refreshes (reading the eye status, drawing, updating the live monitor) is
kept, not thrown away, and the keyboard is cleared once when each target
appears, so a press meant for the previous target never accepts the next.
P, the session's pause key, stops the walk just as ESC does: the previous
calibration is kept and the pause menu comes back, where C starts again from
the first target.

## Calibrating an EyeLink

An EyeLink is calibrated the way every tracker is: **Calibrate** (C in the
pause menu, ENTER or C at the request before trial 1, or the button on the
live monitor) starts it, and nothing else has to be started, accepted or
closed. alhazen runs the procedure; the EyeLink collects the fixations and
fits the model. Nothing is typed at the tracker's own computer and no key is
needed in the subject's window.

1. **Calibrate.** alhazen opens the tracker's camera image first
   (`calibration_opens_camera`, on by default): the live monitor shows the
   eye while the subject's screen stays at the background, so the eye and
   thresholds can be checked before any target. **Resume** (or SPACE)
   starts the targets. With `calibration_opens_camera: false` the first
   target appears at once, as before.
2. **Targets.** The tracker chooses the order; alhazen draws each target and
   the live monitor shows *Target i of n* and the positions as they come.
   With `calibration_advance: auto` the tracker takes each fixation by
   itself, giving each target `calibration_auto_settle_ms` +
   `calibration_auto_fixation_ms` (sent as `automatic_calibration_pacing`).
   With `manual`, **Resume** on the page or SPACE takes the target, and
   **Back** or BACKSPACE goes back one. Either works in both routines.
   The tracker takes a target only while it sees a steady eye and gives no
   reply when it does not, so Resume is acknowledged as *SPACE sent*, never
   as a target taken: the target number is what moves. A target still up
   1.5 s after Resume is shown as *not taken*; check the eye in **Camera**,
   then Resume again. A Resume clicked before the target now up was there
   never takes it: the first target takes one such click, a later target
   none, and the others are answered on the page as *dropped: clicked
   before this target was up*. Click Resume once per target, when the
   subject is looking at it.
3. **The fit.** When the last target is taken alhazen accepts the fit and
   leaves the tracker's calibration itself.
4. **Validation.** alhazen's own validation waits for **Validate** (V, or
   the button on the live monitor; `validation_on_command`, on by default),
   then runs with the routine in force: with **Automatically** its targets
   advance by themselves. It is the quality gate, exactly as after a
   TRACKPixx3 calibration: `accuracy_max_deg`, the worst target and no
   missed target. At the request before trial 1 the trials start once it
   passes (`validate_after_calibration`); if it fails, calibrate again or
   validate again. With `validation_on_command: false` it starts by itself
   right after the fit, as before. The tracker's own validation is not
   used.

**Abandoning.** **Pause** on the page, P or ESC stops the calibration at any
point before the fit is accepted. No fit is made, nothing is validated, and
the pause menu or the request comes back.

**What counts as calibrated.** alhazen drove the procedure, so it knows what
happened: every target was taken, it accepted the fit, and the tracker left
its calibration. That is a calibration, and the validation then measures it.
The tracker's result code and its text are recorded beside it as evidence
(`host_calibration` in the `CALIBRATION` event and the ledger: `code`,
`message`, `no_reply`), read apart so one that cannot be read does not lose
the other:

| The tracker says | Result |
|---|---|
| code 0 | calibrated; "the tracker confirms it" |
| no code (`NO_REPLY`, 1000), any text or none | calibrated; the code's absence and the text are in the note |
| a code other than 0 after the last target | NOT calibrated: "the tracker reports the calibration failed (result code n)"; the fit is discarded |
| no code, and a new text `calibration_result: <n>` with n not 0 | NOT calibrated, the same way, quoting the text |

A text is never read as a success or as a code. An EyeLink 1000 CL 4.594
with PyLink 2.2.596 gives no code at all (its EDF says "NO Reply is disabled
for function eyelink_cal_result") and `calibration_result: 0` as text after
a good fit; alhazen waits one second for a code after the last target, once,
and goes on. SR's reference does not document that text, which is why only a
non-zero value in it is acted on, in the direction that cannot pass a bad
fit.

**What is not a calibration**, each said in these words on the page and in
the log, none of them followed by a validation:

- *abandoned at target i of n* / *abandoned after i of n targets*: stopped
  by the experimenter.
- *the tracker did not enter its calibration*: asked three times over 9 s.
  Check the tracker is on and idle, then calibrate again.
- *the tracker left its calibration after i of n targets*: something at the
  tracker ended it.
- *the tracker did not leave its calibration when the fit was accepted*.
- *the link to the tracker was lost after i of n targets*: check the tracker
  and its cable.

**Camera** (optional). The camera is worked from the live monitor's
**Camera setup** panel ([camera_setup.md](camera_setup.md)), the same panel
as on a TRACKPixx3, and from nowhere else on the page. During a calibration,
until its last target is taken, *Show camera* puts the calibration aside and
shows the tracker's camera image on the live monitor (never on the subject's
screen); *View ▶*, *Auto* and the pupil and CR threshold steps then act on
it. **Resume** then calibrates from the first target and **Pause** leaves
without calibrating. A calibration needs none of it. Camera actions are
taken only while that camera section is open: one clicked while targets are
shown, while a fit is being accepted, in a validation or after the
calibration ended is refused and sends nothing. The other Host keys of the
panel stay grey until the rig opts in (`eyetracker.camera_bench_actions`).
The eye and the tracking mode come from the rig file (`eye`, `monocular`),
not from the page.

**Drift correct** (D, or the button) is alhazen's own single-target check
and correction, the same on every tracker
([Validation and drift correction](#validation-and-drift-correction)).

How it is driven: `doTrackerSetup()` is pylink's loop, and at every
`get_input_key()` alhazen's `CalibrationDrive`
(`devices/eyetracker/eyelink_drive.py`) decides the one key the tracker is
sent next (start, take, back, accept the fit, leave) from the tracker's mode
and the targets it has drawn. Keys pressed at the keyboard and the page's
buttons are read as accept / back / abandon and never reach the tracker as
themselves. No operating-system key is injected and no second connection or
thread is used.

### EyeLink hardware checks

None of this has been run against an EyeLink by its author: the tests hold
it against a simulated tracker. On a rig, from the live monitor only:

1. Start a session and click **Calibrate** once. The first target appears
   with no other key or click.
2. `calibration_advance: auto`: the targets advance by themselves. `manual`:
   **Resume** takes each one; **Back** returns to the previous one.
3. After the last target the page goes to *Validation* by itself, and the
   log has `EyeLink calibration: n of n targets taken, fit accepted; …` with
   the tracker's code and text.
4. The validation's result decides: pass and the trials start (or A).
5. Calibrate again and press **Pause** at the third target: the request or
   pause menu returns, nothing is validated.
6. Calibrate, then in **Camera setup** click *Show camera*, *Auto* and each
   threshold step, then **Resume**: the image shows on the page, each
   button does what it says, and the calibration starts from target 1.
7. Run one trial: the tracker's own screen shows the trial's overlay and the
   events have `TRIAL_START`.

What a rig has to confirm, because only SR's key reference says so: that the
tracker starts its calibration on C from its setup menu, accepts the fit on
ENTER, leaves on ESC, goes back a target on BACKSPACE, and that it erases
the last target when it has taken it (which is how alhazen knows the walk is
over). If one of these does not hold, the result says which step the tracker
did not follow.

## Validation and drift correction

Both walk targets the same way: the target appears, the first `settle_s`
(0.5 s) are ignored as the saccade to it, then a `sample_s` (0.3 s) window
of gaze is averaged into the measurement. The window is chosen by the
advance mode:

- **manual** — SPACE when the subject is on the target. In a validation the
  window is the 0.3 s *before* the press, and the press is taken only when
  that window is a stable fixation (full, measured, within `stable_deg`):
  otherwise it takes nothing, the target stays up and the progress line
  says `ACCEPT NOT TAKEN` with the reason
  ([Paying for targets](#paying-for-targets)). In a drift correction the
  window is the 0.3 s that follow the press. A blink inside either is
  dropped, not failed.
- **auto** — the newest 0.3 s of gaze is watched; the first window in which
  every sample is within `stable_deg` (1°) of its mean is taken. A target
  with no stable fixation in `timeout_s` (10 s) is recorded as **missed** —
  a fact about the subject, reported as such, never a guess.

SPACE accepts in either mode, BACKSPACE steps back a target, ESC abandons the
procedure: the same three keys as the calibration walk, so the experimenter
learns one set. S skips the target on screen and N puts another picture on a
picture target ([the walk's keys](#the-walks-keys-skip-and-a-new-picture)).
On a simulated display (`--mode simulate`, tests) the walk advances
automatically.

**The target is the calibration's** (user decision, 2026-10-15):
`eyetracker.calibration_target` — the standard disc with a hole or a
picture, still or pulsating, at the same size and pulse — drawn by the same
presenter the calibration uses, on every tracker (a ring motion included). On an EyeLink and a
TRACKPixx3 it is the tracker's own target, so its picture deck carries on
from the calibration (a chosen set goes on in its order; a random one goes
on dealing from the session seed's `calibration_target` stream, never the
same picture twice in a row). The mouse stand-in (`mouse_sim`) has the
setting too and hands over its own target in the same way, so its
validation carries on its calibration's deck; the scripted replay has none,
and its validation draws the standard target, still. A point shown again
(BACKSPACE in a validation) is a new target with the next picture; a drift
correction measured again keeps its picture and pulse. Nothing else is
drawn. The VALIDATION and DRIFT_CORRECTION events record `target_style` and
`targets_shown` (ordinal, position, picture, time), in the CALIBRATION
event's shape; a simulated display draws nothing, and its events carry
neither. Up to alhazen 2.16 these procedures drew a 0.5° white disc.

**Validation** shows the calibration's own targets (centre first). It
*passes* when the **mean** target error is at most `accuracy_max_deg`
(1.0° by default; VPixx calls a calibration under 1° good), the **worst**
target is at most `accuracy_worst_max_deg` (twice `accuracy_max_deg` when
left out) and no target was missed. The worst target keeps a limit because
one corner the model gets wrong is one region of the screen the whole
session gets wrong. Each target's gaze is the median of its sample window.

Every VALIDATION event says which limits it was held to:
`mean_threshold_deg`, `worst_threshold_deg` and `limit_rule`, which is
`accuracy_max_deg/accuracy_worst_max_deg` when the rig file states the worst
limit and `default 2x` when it does not. The calibration ledger keeps the
same three under `accuracy_limits`.

**A stricter worst-target rule (scientific review, finding B1-07).** The
default lets one target be up to twice the mean limit. A lab that wants no
target over the limit, whatever the mean, sets `accuracy_worst_max_deg`
equal to `accuracy_max_deg`; that was the rule until 3.17. alhazen does not
pick it: which rule a study needs is the lab's decision, and the record
says which one each validation passed under.

Every trial row of a session with an eye tracker says which validation its
gaze was read under: `validation_status` (`passed`, `failed`, `aborted`,
`fault`, `none`, or `unknown` when it could not be read), `validation_t`
(session clock) and `validation_mean_error_deg` / `validation_max_error_deg`.

**Reusing a calibration.** The request before trial 1 offers R only when
this rig's newest ledger record took, is for this subject and setup, and is
of the same `eye`, `monocular`, `species`, `tracking_mode`, `device_id` and
tracker version (the EyeLink reports its own; `tracking_mode` and
`device_id` are what the rig file states, free text). What neither side
states is listed beside the request as not comparable.
`calibration_reuse_max_age_h` refuses an older record; left out, the age is
shown and the operator decides. A record from before these were kept is not
offered. R then runs a validation (`validate_reused_calibration`); if it
does not pass, trials wait for a new calibration or for A, which records
`reused previous without a passed validation` with the numbers.

**EyeLink results.** A calibration's `ok` is what alhazen saw it do; the
tracker's own result code and text are kept beside it as `host_calibration`
([Calibrating an EyeLink](#calibrating-an-eyelink)).

**Only new samples are measurements.** The walk reads the tracker's newest
sample once per display frame, and a read is not proof that a sample
arrived: a link that stalled goes on handing back its last position. Each
sample is told from the one before by its own identity (the EyeLink's sample
time, which a repeated read keeps; on the TRACKPixx3 a report number that
advances only when the report's DATAPixx time moved on and its eight gaze
values changed, so a device that still answers on USB while its camera or
its tracking has stopped is a repeat too), and a repeat is not counted. A target counts as
measured only with

- at least `validation_min_unique_samples` new samples in its window (5 by
  default), and
- a position in at least `validation_min_valid_fraction` of the window's
  reads (0.8 by default; a blink of a frame or two is still dropped, a window
  that is mostly missing is not a fixation).

Short of either the target is **missed**, with the reason, and a missed
target fails the validation. The defaults are conservative for a 60 Hz
display and a 300 ms window (18 reads): raise the count on a faster display,
lower the fraction only for a subject whose eye is often lost. Every target
in the VALIDATION event carries `n_unique_samples`, `valid_fraction`,
`sample_t_span` (first and last sample time, session clock) and
`miss_reason`; the DRIFT_CORRECTION event carries the first three for its
one fixation.

**Which points a validation measures** is `eyetracker.validation_targets`
(scientific review 2.2):

| Value | Points | What the error says |
|---|---|---|
| `calibration` (default, the rule before the key) | the calibration's own grid | the fit where it was fitted |
| `held_out` | eight points no HV5, HV9 or HV13 calibration uses: half eccentricity on the axes, three quarters on the diagonals, all inside `calibration_area` | the fit between its points; the same eight whatever the calibration layout |
| `HV5`, `HV9`, `HV13` | that layout | depends on which points the calibration shared |

`validation_extra_points_deg` adds points in degrees from the screen centre
(x right, y up), and a task adds its own by overriding
`Task.validation_points_deg()`; both are measured after the set above, and
a task's are checked before the session starts. The accuracy limits are held
to whichever points were walked, so a rig that moves from `calibration` to
`held_out` should expect larger errors against the same limits. The
VALIDATION event's `target_set` names the set (`held_out+extra+task`), and
each target carries `source` and `in_calibration` (null on an EyeLink, whose
Host PC lays out its own calibration grid).

**Each target's error is given as two angles.** `error_deg` is the nominal
one, pixels over the screen's px-per-degree, the model that placed the
stimuli and the one the limits are held to. `physical_error_deg` is the
angle between the lines of sight to the target and to the gaze, for an eye
on the screen's normal through its centre. They agree at the centre; at 20°
a nominal degree is about 0.88 physical degrees. The event carries the mean
and worst of both.

**Each target also has its precision and data loss** (`quality`), over its
measurement window: `rms_s2s_deg` (RMS of the sample-to-sample distances,
counted only between two neighbouring samples that both hold a position;
`rms_s2s_physical_deg` is the same as angles at the eye), `sd_deg` (square
root of the summed x and y population variances) and `data_loss` (of the
`n_expected` samples, the share that never arrived or held no position).
`sample_source` says which samples: on a TRACKPixx3 recording through the
schedule with device sample time, the recording's own 2 kHz frames
(`trackpixx_schedule`, read once after the walk); otherwise the walk's
once-per-frame reads (`frame_reads`), which are at the display's rate and
are not comparable with a native-rate figure. An EyeLink's native samples
are in its EDF only, so its live figures are `frame_reads`. If the native
read fails the validation stands and `quality_note` says why.

**The session's data-quality summary** is `<base>_data-quality.json`, written
at teardown by a session that ran at least one validation: every validation
in order, with both angles, the points' sources, and precision and data loss
per target.

**A tracker that stops delivering ends the procedure as a tracker fault.**
Every frame of a validation or drift correction asks what a trial's health
check asks (is a recording open, and the backend's own dropout check), and a
sample handed back unchanged for longer than `max_sample_gap_ms` is a
stalled stream. The walk stops there: the event's `fault` says what
happened, what was measured before it is kept, there is no verdict, and the
pause menu comes back headed *VALIDATION STOPPED BY A TRACKER FAULT*. A
drift correction is never applied from one.

A validation
runs by itself after every calibration that was
not aborted and that the tracker did not itself call bad — there is nothing
to measure against a calibration that did not take — unless
`validate_after_calibration: false`.

**Before trial 1, that validation decides whether trials start.** A
calibration the tracker reports as good, followed by a validation that
failed, was aborted, was stopped by a tracker fault or did not run, brings
the *CALIBRATE BEFORE TRIALS* request back with what the validation
measured. ENTER calibrates again; **A** accepts the calibration as it is.
That acceptance is recorded: the `CALIBRATION_CHOICE` event says
`accepted without a passed validation`, with the `reason` in words and the
failed numbers under `on_failed_validation` (mean, worst, limits, targets
missed, abort, fault), the record RESUMED carries when a paused session
resumes on a failed validation. No trial starts before one or the other.

### Paying for targets

Monkey tasks can set [`reward.on_calibration_target`](how-to.md#run-a-task-for-humans-and-for-monkeys)
to pay for each calibration target, and each target of alhazen's
validation. `reward.on_validation_target` gives validation targets their own
amount; without it they pay the calibration amount. A target is paid once in
a walk, by its number: a redo (BACKSPACE) can earn the first reward for its
target, never a second. **A drift correction's target is not paid**: it
shows the same target and takes the same keys, and a reward there is the
experimenter's own (R, or the live monitor's Reward), as it was before 3.24.

**When an accept the experimenter gives is paid is the task's choice:
`reward.accept_pays`.** SPACE (or ENTER) at the rig, or the live monitor's
Resume, accepts the target in a calibration and a validation, on the
EyeLink, the TRACKPixx3 and the mouse stand-in.

| `accept_pays` | An accepted target is paid |
|---|---|
| `press` | at the press, in the same moment as the accept, so the reward is tied to the instant the experimenter judged the animal to be looking |
| `measured` | not at the press: once the device or the walk has sampled or measured the target, as it was before 3.24 |

If the session has a reward dispenser and either target amount is set
(`on_calibration_target` or `on_validation_target`), it defaults to `press`.
Otherwise it keeps `measured`, including scoring manual validation on the
gaze window after the press. An explicit `accept_pays` overrides the default.

```yaml
reward:
  on_calibration_target: {n_pulses: 1, pulse_ms: 100, inter_pulse_ms: 0}
  accept_pays: press               # press · measured
```

On the dashboard it is **Calibration accept pays** (At the press / When
measured) among a parameter set's reward fields. Nothing else turns it on: no
subject kind, rig or stage does. The mode changes only when a manual accept
is paid. **A target the automated routine takes** is paid when it is taken
in both, and in both a target is paid once, a skipped, missed or refused one
never, and a drift correction's never. The skip and new-picture keys, the
ring motions and the rule for what an accept in a validation is taken on are
the same in both. Each payment is a `REWARD` event with `procedure`
(`calibration`, `validation`), `target_index` (from 1), `accept_pays` (the
mode the session ran under) and `accepted`:

| `accepted` | What it says |
|---|---|
| `manual` | the experimenter accepted the target, and the walk took it: the TRACKPixx3 or mouse stand-in calibration went on to sample it, a validation measured its fixation, or (EyeLink, `measured`) the Host PC's progress then showed it taken |
| `manual_sent` | EyeLink calibration under `press` only: the experimenter's SPACE was sent to the Host PC while the target was up. It records the experimenter's judgement and nothing about the Host PC, which does not say whether it took the target |
| `auto` | the walk took the target with no accept from the experimenter: the automated routine, or on an EyeLink the Host PC's progress showing it taken |

| Walk | A manual accept, `measured` | A manual accept, `press` | An automatic accept (both) |
|---|---|---|---|
| TRACKPixx3 calibration | after the device has sampled the target (`manual`) | at the press, when the eye is in the camera image; before the wait for a steady fixation and the device's sample | after the device has sampled the target |
| mouse stand-in calibration | not paid: nothing is sampled there, and it paid no accept before 3.24 | at the press | when the fixation time has passed |
| EyeLink calibration | when the Host PC's progress shows the target taken (below), as `manual`; an accept the Host PC does not act on pays nothing | when alhazen has sent the accept to the Host PC with a target up (`manual_sent`); not if the key could not be sent or no target is up | when the Host PC's progress shows the target taken (below) |
| validation (every tracker) | when the window of gaze after the press has been measured (`sample_s` later); a window that comes out missed pays nothing | at the press: the stable fixation before it is the measurement | when the target has been measured |

In every row an accept that is refused (TRACKPixx3: no eye or no corneal
reflection in the image; validation: no stable fixation before the press)
takes and pays nothing.

**Validation pays for the fixation, not the error.** A target is paid when
the subject gave a stable fixation on it: when it is *measured* rather than
*missed*, by the criteria that already decide that
(`validation_min_unique_samples`, `validation_min_valid_fraction`) and held
still within `stable_deg`, whatever its error. A poor fit therefore does not
withhold the reward from an animal that looked where it was asked to. The
error limits decide pass and fail exactly as before. A missed target and a
skipped one are never paid, and no target is paid before its fixation has
been measured.

**A manual accept in a validation is taken only on a stable fixation
before the press.** While a target is up, the walk keeps the newest window
of gaze (`sample_s`, after the settle time), and SPACE is taken only when
that window is a stable fixation. Under `accept_pays: press` that window is
the target's measurement and is paid in the same moment: there is no second
key, no wait after the press and, under `fixation`, no check of the error,
so a stable fixation far from the target is paid (and still fails the
validation by its error). Under `measured` the accept starts the
measurement instead: the `sample_s` of gaze after the press is the target's
window, and the target is paid when that window has been measured (under
`validation_pays`), or recorded as missed and not paid. That window is held
to the measured-or-missed criteria only, as before 3.24, not to
`stable_deg` again. When the window
before the press is not a fixation (not yet full,
no eye, too few new samples, or the eye moved more than `stable_deg`), the
press takes nothing and pays nothing: the target stays up, the log and the
progress line say `ACCEPT NOT TAKEN` with the reason, and the experimenter
presses again when the animal is looking, or S to record the target as
missed. In the automated routine a SPACE is held to the same rule under
`fixation`: it takes the window only when that window is a stable
fixation. R and the live monitor's Reward are separate from all of this:
they pay by hand and accept nothing.

`reward.validation_pays: within_limit` restores the earlier rule: a
measured target is paid only when its error is within the worst-target
limit (`accuracy_worst_limit_deg`), however it was accepted. A manual
accept still needs the stable fixation before the press; in the automated
routine a SPACE takes the window as it stands, as before 3.24, and its
error decides the payment. The default is `fixation`.

```yaml
reward:
  on_calibration_target: {n_pulses: 1, pulse_ms: 100, inter_pulse_ms: 0}
  on_validation_target: {n_pulses: 1, pulse_ms: 60, inter_pulse_ms: 0}   # optional
  validation_pays: fixation        # fixation · within_limit
  accept_pays: press               # press · measured
```

The validation reward is decided target by target, even if another target
fails. A reward that fails or is refused ends the walk and stops the
session, in every procedure (`REWARD_FAILED` / `REWARD_CANCELLED`).

**EyeLink calibration: paid at the accept alhazen sends with `press`, or
on inferred acceptance with `measured`.** Under `accept_pays: measured` the SPACE alhazen
sends pays nothing itself; its target is paid when the Host PC is inferred
to have taken it (the table below), as `accepted: manual`, and a SPACE the
Host PC does not act on is never paid. Under `press`, with manual advance,
the target on screen is paid when alhazen has sent its SPACE to the Host
PC: once for a target, only while a target
is up, and not when the key could not be sent. The Host PC acknowledges no
key, so this payment is the experimenter's judgement that the animal was
looking and not evidence that the Host PC took the target: if the Host PC
did not (no steady eye), the target has still been paid, and a second SPACE
on it pays nothing more. The event says `accepted: manual_sent`, and the
log line is `accept sent for target n ... the tracker has not been seen to
take the target`; what the Host PC then does is logged apart, as `target n
counted as taken (inferred ...)`, and pays nothing for a target already
paid: one payment per target number in a walk, whichever came first. A
target the Host PC takes without
an accept from alhazen (its automated routine, or a key pressed on the Host
PC itself) is paid on inferred acceptance, as follows. PyLink has
no call or callback that says the Host PC accepted one target. Its custom
display is told to draw and erase (`draw_cal_target`, `erase_cal_target`,
`clear_cal_display`), `getTargetPositionAndState()` gives the target's
position and visibility, and `getCalibrationResult()` /
`getCalibrationMessage()` give one result for the whole calibration (SR
Research, *PyLink API*: `EyeLinkCustomDisplay`, `EyeLink`; the loop that
calls them is `target_mode_display` in `eyelink_core`, read in PyLink
2.2.596.0). So alhazen counts a calibration target as taken, once in a walk
and by its order of first appearance (from 1), only when:

| What the Host PC did | Counted |
|---|---|
| showed a position it had not shown in this walk | the target that was up before it |
| gave a good result for the whole calibration: code 0, or no code (`NO_REPLY`, 1000) and a new text `calibration_result: 0` | the last target, when it is the only one not counted and every position was shown |
| gave no new result, and the fit was made: every target shown and taken down, the fit accepted with ENTER, the tracker out of its calibration, PyLink's setup returned without an error, and no failure code or text | the last target, on the same condition, if not counted already |

Each is paid at PyLink's next key poll, while the next target is up, through
the session's reward policy, as `REWARD` with `procedure: calibration`,
`target_index` and `accepted: auto`. The last is paid before the tracker leaves its calibration
when its result is new, and otherwise as soon as the setup has returned,
once either way. The third row is what alhazen already records a
calibration on ([what counts as calibrated](#calibrating-an-eyelink)); it is
there because an EyeLink 1000 CL 4.594 gives no code and leaves the same
`calibration_result: 0` after every good fit, so a recalibration has no new
result to read. Nothing else is read as a
target taken: a target erased or the display cleared, SPACE or Resume sent,
a beep, time passing, a position shown again (BACKSPACE, a repeated first
point), the walk being paused, discarded or put aside for the camera, the
tracker leaving its calibration. A display cleared between two targets, a
failure or abort code, or a text `calibration_result: <n>` with n not 0
leaves the target in question unpaid.

Limits:

- A manual accept is paid as it is sent, not when the Host PC takes the
  target. The Host PC takes a target only while it sees a steady eye and
  gives no reply when it does not, so a SPACE it refuses has still been
  paid; a second SPACE on the same target pays nothing more.
- The Host PC has no command that leaves a calibration point without
  accepting it, so **skip (S) is not offered in an EyeLink calibration**;
  BACKSPACE (back one target) and P or ESC are what it has. Skip works in
  alhazen's validation and drift correction on an EyeLink.
- Inferred acceptance is an inference from the Host PC's progress, not its confirmation of a
  fixation. A Host PC that moved to a new point without taking the one
  before would be paid for. This has been tested against a stand-in for
  the Host PC, not yet on a rig.
- With no new result to read (a recalibration on a CL 4.594, or no code and
  no text at all) the last target rests on alhazen's own account of the
  walk, not on anything the tracker said of it, and is paid after the
  tracker has left its calibration rather than before.
- A walk that did not end in an accepted fit (abandoned, discarded, the
  tracker leaving early, the link lost), an abort or failure code, or a new
  text `calibration_result: <n>` with n not 0, pays no last target.
- The last target is paid on the result, before the session's validation:
  a fit the validation later rejects has paid for its targets.
- A reward that fails or is refused ends the calibration (the tracker is
  taken out of it), pays no further target, is not tried again, and stops
  the session as it does on a TRACKPixx3 (`REWARD_FAILED` /
  `REWARD_CANCELLED`).

EyeLink Host PC validation is outside this per-target reward path; alhazen's
own validation pays as above.

### The walk's keys: skip and a new picture

| Key | Live monitor | What it does |
|---|---|---|
| SPACE, ENTER | Resume | accept the target on screen (and pay it, above) |
| BACKSPACE | Back | go back one target |
| S | Skip target | leave the target on screen without accepting or paying it |
| N | New picture | another picture on the target, where it is |
| P or ESC | Pause | stop the walk (ESC only in a validation or drift correction) |

**Skip (S)** moves on from the target without accepting it and without
paying for it. The target is recorded with `skipped: true` in
`targets_shown`.

- In a **validation** the skipped target counts as missed (`skipped: true`
  beside its `missed_reason` in the VALIDATION event), so the validation is
  incomplete.
- In a **drift correction** nothing is measured and no correction is made
  (`skipped: true` in the DRIFT_CORRECTION event).
- In a **TRACKPixx3** or **mouse stand-in calibration** the target is left
  unsampled and comes back after the others: the device fits only a walk in
  which every target was sampled, so a skip postpones a target, it does not
  drop it.
- In an **EyeLink calibration** there is no skip (the Host PC cannot leave
  a point unaccepted); the live monitor does not show the button there.

**New picture (N)** applies when the target is a picture (`appearance:
images` or `random_images`). The picture on the current target is replaced
by the deck's next one. The target does not move, is not accepted and is not
paid, and its pulse or ring carries on. The picture comes from the same deck
as every other (the chosen order, or the session seed's `calibration_target`
stream), so the seed still decides it, and it is recorded in `targets_shown`
as a further entry at the same position with `new_picture: true`. On a
standard target the key does nothing. It works on every tracker, the EyeLink
calibration included (nothing is sent to the Host PC).

S and N are not keys of the pause menu or of any walk. On the live monitor
both buttons are with the walk's controls beside Reward, shown only where
the walk offers them.

A validation that does not pass is a **warning**, not a stop. The pause menu
comes back headed, in amber, with how it fell short (*VALIDATION ABOVE THE 1°
LIMIT — worst 1.32°*, or *INCOMPLETE* with the targets missed) and both ways
on: SPACE resumes on it, C recalibrates. Whether a calibration is good enough
for this subject today is the experimenter's call. Whatever it is, it is on
the record: the VALIDATION event carries every target's error whether the
validation passed or not, the log lists them, and resuming on a validation
that did not pass logs a WARNING and puts its numbers in the RESUMED event
(`on_failed_validation`).

**Drift correction** shows one target at the centre and measures the offset
between it and the reported gaze (target minus gaze). If the offset is
within the drift limit it is *applied*: the `GazeCorrection` shifts by it,
and the input provider adds it to every gaze position from the next frame
on — inside phases, fixation windows, gaze contingency, everything.
Corrections accumulate across the session and reset when a calibration
reports success (or a TRACKPixx3 calibration is stopped after it cleared the
device). An offset past the limit is **refused**, and the refusal says to
recalibrate (`over the 1° drift limit — recalibrate (C)`): that is a
calibration that no longer applies, and shifting the whole gaze model by it
would only hide that.

The limit is `drift_max_deg` when the rig writes one. Left out, it is the
accuracy limit, `accuracy_max_deg` (1.0° by default): an offset a validation
would not have accepted is not absorbed by a drift correction either. Until
scientific review 2.3 the default was 3.0°; a rig that wants that rule
writes `drift_max_deg: 3.0`. Every `DRIFT_CORRECTION` event records the
limit (`max_deg`), where it came from (`limit_rule`: `drift_max_deg` or
`default accuracy_max_deg`), the whole correction in force afterwards
(`correction_px`) and the session time it took effect (`t_result`); a
`CALIBRATION` that dropped the corrections says so (`correction_reset`,
`t_result`).

**The tracker's own recording is not corrected.** The EDF and the
TRACKPixx3's `_gaze.csv` hold what the device reported; only the session's
own records (`_frames`' gaze columns, with `correction_dx_px`/
`correction_dy_px`) hold what it acted on. The offline readers put the two
together (`alhazen.analysis.io.drift`):

- `viewpixx.read_run(run_dir)` adds the correction in force at each sample:
  `x_dva`/`y_dva` are the corrected positions, `x_dva_raw`/`y_dva_raw` the
  device's, and `drift_x_dva`/`drift_y_dva` what was added on that row.
  `drift="raw"` returns the device's positions in `x_dva`/`y_dva`, as before
  2.3. `recording.drift` is the corrections' timeline. Read with an eye
  other than the one the session tracked, nothing is added; neither is it
  by `read_run_binocular`, whose columns stay the device's.
- `EyeLinkRecording.drift_corrected(load_run(run_dir).events)` returns the
  same for an EDF (`x`, `y`, `x_raw`, `y_raw`, `offset_x_px`, `offset_y_px`,
  in the EDF's screen pixels), placing each correction on the tracker clock
  by the `drift_correction`/`calibration` message its event wrote.
  `gaze_x`/`gaze_y` stay the EDF's own.

A run recorded before 2.3 is read the same way from the events it has: its
applied offsets are added up from each event's own time. The shift is applied only from a fixation that was measured (enough
new samples and enough of the window, as for a validation target); a missed
fixation, an abort or a tracker fault leaves the correction as it was, and
the event's `note` says why.

The measured frame is the one the trial logic sees: gaze is converted from
screen px to centered px and corrected exactly as `make_input_provider`
does, so a validation error of 0.5° is the error a fixation window will
experience.

## From the pause screen and the live monitor

Press **P** on the experimenter keyboard, and the pause screen lists what
this session can do — with a tracker wired, `C` recalibrate, `V` validate
and `D` drift-correct, in that order. Each one runs, redraws the menu when
it is done (the session stays paused), and logs its summary:

```
validation passed: mean 0.41°, worst 0.62° (limit 1°)
drift correction applied: offset 0.48° (limit 1°)
```

With the live monitor on, the same three are buttons, live only while the
session is paused. While a procedure runs the live monitor's status turns to
**calibrating**, the buttons go inert, and the procedure guide at the top of
the page follows the walk — the instruction, *Target 2 of 5*, the eye line —
published at most twice a second (a new target at once) so the walk never
waits on the browser. When it ends, the guide goes (or, after a failure,
stays with what to check until the session resumes), the notice shows the
result line and the panels update.

The **Eye tracker** section of the panels holds:

- **Camera** (TRACKPixx3 only) — the eye image the tracker sees, live while
  the session is paused or calibrating (about fifteen frames a second while
  paused, ten through a calibration), with the *eyes:* status and the
  expected iris size beside it. The EyeLink's camera is on its Host PC.
  `eyetracker.camera_image: false` turns it off, and the panel says so rather
  than showing nothing. The copy saved to `figures/` at teardown leaves the
  pixels out: a photograph of the subject does not belong in the run
  directory.

  **A green circle is drawn on each eye the tracker has found.** It is
  centred on the pupil the device fitted, with a small cross on that centre
  and **L** or **R** beside it, and its diameter is the expected iris size,
  so it should sit on the edge of the iris. An eye with no circle is an eye
  the device is not tracking. The circles come with each frame, so they
  follow the picture. When the device finds no eye at all, the *eyes* value
  reads **none** in red and the sentence saying so appears in a red bar
  under the iris size control. It is under the image and the control, not
  above them, so both stay where they are while an eye drops in and out.

  ```mermaid
  flowchart LR
    I["TPxGetImagePtr<br/>the camera image"] --> F
    P["TPxGetPupilCoordinatesInPixels<br/>each pupil's centre"] --> F
    S["TPxGetPupilSize<br/>which eyes have a pupil"] --> F
    R["TPxGetIrisExpectedSize<br/>the circle's diameter"] --> F
    F["one CameraFrame:<br/>pixels + eyes"] --> D["camera panel:<br/>picture, a circle per found eye"]
  ```

  Where the circle is drawn rests on one thing **not yet checked on a rig**:
  that the device gives each pupil's centre in camera px from the image's
  top-left corner. VPixx's documentation does not say. The check is to look:
  with a subject in the camera, each circle should sit on its pupil and
  follow it. If the circles are mirrored, upside down or off to one side,
  report it. A centre the device puts outside its own image gets no circle
  and one warning in `session.log`, which names the place.

  Under the image, **Iris size** sets the diameter, in camera px, that the
  TRACKPixx3 searches its image for when it fits each pupil: the setting
  LabMaestro adjusts from its camera view. When an eye keeps dropping out of
  tracking, step it with − and + (2 px at a time) or type a value, while
  paused or during a calibration, and watch the circle and the *eyes* value:
  the circle changes size with the setting, and is there only while the eye
  is found. The session
  reads the device back and shows what it holds. Every change is logged and
  recorded as a TRACKER_SETTING event with the value and the one before it.
  Set `eyetracker.iris_size_px` to start every session from a known size;
  left unset, the session logs the size the device holds.

  Two more settings sit under it, changed the same way and recorded the same
  way:

  - **IR intensity** (1-8; 1-15 only for a `subject_kind: monkey` session on a rig with `species: nhp`), the infrared illuminator. VPixx: leave it at
    its default, 8 for people, and set the brightness of the image with the
    lens aperture ring; against extra reflections on the eye (glasses, hard
    contact lenses) use search limits. Under 8 on a rig whose species is not
    `nhp`, the panel says *VPixx: leave the illuminator at 8 and set the
    brightness with the lens aperture ring.* and changes nothing. The session
    reads the device back. `eyetracker.led_intensity` sets it at the start.
  - **Black threshold** (`pupil_threshold`), LabMaestro's *pupil black level threshold*: the
    grey level under which the camera image may be pupil. **auto** (0) lets
    the tracker choose, which is the device's default. Raise it when the
    pupil is lost because it looks too light (light irises, a reflective
    pupil); lower it when lashes, lid shadow or a dark iris rim are taken for
    pupil. A fixed value is read back; automatic cannot be, because the device
    does not report which mode it is in, so the panel shows only what this
    session set. `eyetracker.pupil_threshold` sets it at the start (0 =
    automatic). VPixx documents no upper limit for it; alhazen allows up to
    255, the top of an 8-bit camera image. pypixxlib 1.9 has no Python
    wrapper for it, so alhazen calls the libdpx exports
    (`TPxSetFixedPupilThreshold`, `TPxGetFixedPupilThreshold`,
    `TPxDisableFixedPupilThreshold`) through the library pypixxlib loaded; a
    library without them says to update VPixx Software Tools.

    Beside it the panel shows the **grey levels** of the camera image, per
    found eye and for the whole image: *left pupil 12 · iris 70   right
    pupil 14 · iris 66   image mean 92*. They are on the camera's own scale,
    0 (black) to 255 (white): the median inside each pupil, the median of the
    ring between the pupil and the iris circle, and the mean of the image.
    A pupil is separable when its level is well under its iris's. VPixx does
    not state the scale the pupil threshold is on, and the panel says so; see
    [Grey levels of the camera image](#grey-levels-of-the-camera-image).

  Each setting changes what the tracker measures, so recalibrate after
  changing one.
- **Calibration** — the verdict (calibrated / NOT calibrated / aborted, or
  *result unknown* when the tracker reported nothing either way — an EyeLink
  Host PC that never ran one, or the scripted tracker in tests), layout,
  target count, advance mode, eye, time, and the backend's note. After a
  TRACKPixx3 calibration that took, it is a **plot** like the validation's:
  each target, and where the fitted gaze model puts each eye's fixation on it,
  with each eye's mean and worst error. Under it, **each calibrated eye side
  by side**, the one the session reads and the one it does not: targets
  measured, mean and worst fitted error with the worst target, and the share
  of the walk's eye looks in which the eye had a pupil, and a pupil with a
  reflection. When the eye the session does not read fitted better by a
  clear margin, one line says so
  ([Both eyes after a calibration](#both-eyes-after-a-calibration)). The session keeps the raw eye vectors
  the device measured at each target and evaluates the polynomial the device
  fitted on them, in VPixx's own form (pypixxlib's calibration example), so it
  is the plot LabMaestro shows. A calibration is a fit to those very
  fixations, so its errors flatter it; the validation measures the fit on
  fresh ones. The CALIBRATION event carries the same per-target numbers.
- **Validation** — targets and measured gaze positions on a degree grid at
  equal aspect, with mean and worst error, misses, and the verdict; the
  per-target errors under the plot.
- **Drift correction** — the offset applied or refused, the total correction
  now in force, and the limit.

## Validation at block breaks

A design that validates the calibration between blocks says so in its
params, beside `breaks`:

```yaml
paradigm:
  kind: constant
  blocks:
    n_blocks: 4
    breaks: true                 # the rest between blocks (the default)
    validate_after_break: true   # ...ends with a validation (default: false)
```

Every break then ends with the same validation the pause menu's **V** runs,
before the next block's first trial:

```mermaid
flowchart TD
  R["BLOCK 1 OF 4 COMPLETE — REST<br/>SPACE: validate the calibration, then resume"] -->|"SPACE or Resume"| O{"validated during<br/>this break?"}
  O -->|yes| G["RESUMED → block 2"]
  O -->|no| V["the V key's validation<br/>(targets, VALIDATION event, log, panel)"]
  V -->|passed| G
  V -->|"did not pass"| W["amber heading: VALIDATION ABOVE THE 1° LIMIT …<br/>SPACE resumes on it, C recalibrates"]
  V -->|"ESC"| R
  W -->|"C or V (passes)"| R
  W -->|"SPACE"| F["RESUMED, with on_failed_validation → block 2"]
```

- **SPACE (or the live monitor's Resume) validates first.** The rest
  screen's SPACE row says *validate the calibration, then resume*, and the
  live monitor's notice says the same, because what follows is a walk of
  targets, not a trial. The walk advances as the rig's
  `calibration_advance` says, exactly as V's does.
- **A validation that passes** starts the next block at once.
- **One that does not pass** is the failed-validation pause every
  validation has: the menu comes back headed in amber with how it fell short,
  and nothing starts until the experimenter decides. C recalibrates, V
  validates again, and SPACE resumes on it, which is recorded as for any
  validation: a WARNING in the log and `on_failed_validation` in the RESUMED
  event. A second click of a double-clicked Resume is discarded, so it can
  never resume on a failure nobody has read.
- **ESC during the walk** abandons it and brings the rest screen back; the
  next SPACE validates again.
- **A validation already run during the break counts.** One from V, or the
  one that follows C (`validate_after_calibration`), whatever its verdict, so
  SPACE does not walk the targets twice. A calibration that takes replaces the
  model any earlier validation measured, so that one no longer counts: with
  `validate_after_calibration: false`, SPACE after C validates the new model.

Everything goes where every validation's result goes: the VALIDATION event
(inside the break's PAUSED … RESUMED), the live monitor's Validation panel
and notice, and `session.log`, whose line for the break says the calibration
is validated before the next block:

```
block 1 of 4 complete: taking the break; the eye tracker's calibration is validated before the next block
validating the eye tracker's calibration before resuming (validate_after_break)
validation FAILED: mean 1.42°, worst 2.10° (limit 1°)
resumed on a validation that did not pass, as the experimenter chose: validation FAILED: ...
```

**Rehearsals.** It runs in every mode, against whatever gaze the session has,
as the rest of the calibration flow does: the rig's tracker in `run`, the
mouse cursor in `test` on a machine with no tracker, the task's autopilot in
`simulate`. A break that nobody can answer never waits. With no keyboard
wired (`--headless`), and in a simulation whose rest resumes by itself after
10 s, the validation advances by itself whatever the rig says, and a result
that does not pass is resumed on at once. The log says that nobody was there
to decide. If somebody at a simulation's rig pressed a key, the break waits
for them as usual.

**Refusals.** Each fails before anything is written:

- `validate_after_break: true` with `breaks: false` fails when the params
  load, because there is no break to validate after.
- A session with no eye tracker at all is refused
  (`CANNOT RUN: … no eye tracker to validate`). Examples: a rig without one
  in `run`, or `test` on a rig whose display is simulated, where no mouse can
  stand in.
- A task whose own `make_source` builds a `BlockPlan` without passing the
  setting on is refused, naming the params field. The default `make_source`
  passes it; a task that orders its blocks itself writes
  `BlockPlan(..., breaks=blocks.breaks, validate_after_break=blocks.validate_after_break)`.

A session with one block has no break, and so no validation from this
setting.

## How the TRACKPixx3 walk follows VPixx's calibration

The walk is alhazen's, but each step is the one VPixx's Python calibration
demo and the TrackPixxToolbox take:

- **The device is cleared first** (`TPxClearDeviceCalibration`) when the
  first target goes up. A walk stopped after that leaves the device with no
  calibration; one stopped at the guide keeps the previous one.
- **A target is sampled only once the eye rests on it.** VPixx documents the
  per-target call for no sooner than about 500 ms after the target appears
  (their demo waits 950 ms). The walk waits `calibration_auto_settle_ms`,
  then for the raw eye vector to hold still for 300 ms within
  `calibration_fixation_tolerance_deg`. SPACE pressed earlier is kept until
  then, for up to 2 s; after that the log says the eye did not hold still
  and SPACE has to be pressed again. The tolerance is in degrees from the
  third target on: the raw vector has no documented scale, so the walk takes
  one from the targets it has sampled. `calibration_fixation_check: false`
  samples the instant the key is pressed, as before.
- **The pupil-size calibration is cleared with it**
  (`TPxPpSizeCalibrationClear`, in the same register write), as VPixx's
  example does before a new calibration.
- **The eye the session reads must be in the camera image** for a target to
  be accepted, whether or not the other eye is calibrated too.
- **A target the device did not measure is sampled again.** The per-target
  call (`TPxGetEyePositionDuringCalib_returnsRaw`) returns the raw eye
  vectors it measured; an eye it did not measure comes back as an exact
  (0, 0) or a value that is not finite.
- **A pulsating target is sampled at its minimum size.** VPixx's
  calibration shrinks each target before it takes the sample, so the eye is
  on the centre. Once a target is accepted (SPACE or the automatic advance)
  and every check has passed, a pulsating standard target is drawn through
  to the next minimum of its pulse, held there, and only then is the
  per-target call made. The wait is the time to that minimum, under one
  pulse period. The target stays at its minimum size until the walk moves on
  or the sample is refused; refused, it pulsates again. A still target and a
  picture are sampled as they are, with no wait.
- **Live gaze reads refresh the register cache** (`DPxUpdateRegCache`)
  before each `TPxBestPolyGetEyePosition`.
- **The eye line refreshes the register cache itself.** The line on the
  guide and during the walk (pupil and reflection per eye) is read from a
  cache refreshed for it, under the device lock, at most once per screen
  refresh, so it follows the eyes with the camera stream off. The walk's raw
  vector reads in the same pass use that refresh and make none of their own.
  The gaze reader is paused for the whole walk.

The live gaze is one unfiltered sample of the device's 2 kHz stream. A lost
corneal reflection or a half blink reads as no eye for a frame, and
`HoldFixation` waits out one or two such frames by default
(`missing_grace_s=None`, 1.5 frame periods) and ends the hold on the third.

**Migration.** This default is new, and it is the only default the gaze
phases changed. Before it, `HoldFixation` ended the hold as `on_break` on
the first frame with no sample, and `AcquireFixation` restarted a hold
already started. An experiment that upgrades without passing
`missing_grace_s` stops doing both on a 1-2 frame dropout, so it records
fewer fixation breaks and shorter acquisition latencies on the same eye.
Pass `missing_grace_s=0` to `HoldFixation` and `AcquireFixation` for the
old rule. `StimulusResponse`, `LandingCheck` and `LandingSample` behave as
before unless given one of the arguments below.

A task for this tracker gives its holds `missing_grace_s=0.1`: a missing
sample is waited out for that long, a real blink still ends the hold, and a
gaze measured outside the window breaks at once. `on_track_lost` gives that
ending its own outcome instead of `on_break`, and `<prefix>_status`,
`<prefix>_n_gaps`, `<prefix>_gap_max_ms` and `<prefix>_gap_total_ms` say
what happened on every trial.

`StimulusResponse` reads a missing sample as the eye leaving fixation unless
it is given `on_track_lost`; then the sample is unknown for the same grace
and the trial ends as that outcome, never as a response. `rt_ms_status`
tells the two apart in either mode (`sample_missing` is a response that was
a frame with no sample). These gap times are frame read times on the session
clock, not tracker sample times.

## What a TRACKPixx3 calibration measured

The TRACKPixx3 computes gaze from the vector between the pupil and the
corneal reflection of its infrared illuminator. The device finds both in
every camera frame. An eye is **tracked** when it has both.

### The three states of an eye

The calibration screen's eye line, the live monitor's *eyes* tile and the
Camera panel say one of three things for each eye, in the subject's names
when `camera_left_is` is set and as *camera's left* and *camera's right*
when it is not:

| State | The device has | Eye line | Camera panel |
|---|---|---|---|
| tracked | a pupil and a corneal reflection | `eyes: both tracked`, `eye: left tracked (monocular)` | solid iris circle, a small diamond on the reflection |
| pupil but no corneal reflection | a pupil only | `eyes: left pupil but no corneal reflection, right tracked` | dashed iris circle, no diamond |
| no eye | neither | `eyes: right only`, `NO EYE IN THE CAMERA IMAGE …` | no circle |

With a pypixxlib that has no `TPxGetCRCoordinatesInPixels` the reflection is
not read: the log says so once, and every line and panel is
about the pupil alone.

### The eyes a walk requires

A walk **requires** the eye the session reads: the rig's `eye`, both eyes
for `eye: average`, and on a monocular rig that eye alone. The other eye of
a binocular rig is calibrated by the device and never decides the result;
its unmeasured targets are in the result's targets and on the plot.

### What makes a target a calibration point

A target is a calibration point when the per-target call returned a raw eye
vector for every required eye. When it did not, the target is not taken:

- The walk stays on the target. The log and the live monitor's status line
  say `not measured: the tracker had a pupil but returned no measurement for
  the left eye (most often the corneal reflection)`.
- With manual advance, press SPACE again once the reflection is back,
  BACKSPACE to step back, or P or ESC to stop.
- With automatic advance the walk samples again once the eye has held the
  target for the fixation time. After 3 samples of one target without a
  measurement the walk ends as failed, and the device holds no calibration.

With `calibration_requires_reflection: true` a required eye that has a pupil
and no corneal reflection also refuses the accept, before the device is
asked, the way a missing pupil does. The field is off by default (see
[What is not yet measured on hardware](#what-is-not-yet-measured-on-hardware)).

### What makes a calibration pass or fail

| The device after the walk | Required eyes, every target's last sample | `calibration_max_fit_error_deg` | `ok` | What the session does |
|---|---|---|---|---|
| holds a calibration | all measured | unset, or no required eye's worst fitted error over it | `true` | validates (when the rig asks) and carries on |
| holds a calibration | all measured | set, and a required eye's worst fitted error is over it or not a number | `false` | failed: the note names the eye, the target and the error |
| holds a calibration | a target not measured | either | `false` | failed: the note names the eye and the targets |
| holds a calibration | could not be checked (this pypixxlib returns no raw vectors) | not applied | `true` | as a calibrated walk; the note says the targets were NOT verified |
| holds no calibration | either | either | `false` | failed: the device reports no calibration |
| the walk was stopped (P, ESC) | | | `null` | aborted |

A failed calibration is handled in one way whatever failed it. The log has
an ERROR with the note. The live monitor's procedure guide and its
*calibration* tile say it failed and why. At the request before trial 1 the
session returns to the decision screen with the note; mid-session the pause
menu is headed by it. It is not validated, the drift corrections are
dropped, and the calibration ledger records it with `ok: false`, so it is
never offered for reuse. The device's calibration is not cleared to enforce
this: after a walk that failed on an unmeasured target or on the fit-error
limit the device still holds the fit and still reports gaze from it.
**Calibrate again**; check the corneal reflection in the Camera panel first.

The fitted error of a target is the distance between the target and where
the fitted polynomial puts the raw vector measured there. VPixx's guideline
for it: under 1° good, under 0.5° great, under 0.2° excellent.

### What the record holds

The `CALIBRATION` event and the ledger entry of a TRACKPixx3 walk carry:

| Field | Meaning |
|---|---|
| `required_eyes` | one entry per required eye, under the shown name (`eye_naming` says whose): `eye`, `required` (`true`), `n_measured`, `unmeasured_targets` (target numbers from 1), `worst_error_deg` with `worst_target`, `mean_error_deg`, `reflection_at_accept` (per target: whether the device reported a corneal reflection for this eye when the target was accepted; `null` when not read), `n_looks` (the walk's eye looks), and `pupil_fraction` and `reflection_fraction` (the share of those looks in which this eye had a pupil, and a pupil with a reflection; `null` with no look, and `reflection_fraction` `null` when the reflection is not read) |
| `other_eyes` | the same entry, with `required: false`, for each calibrated eye the session does not read; empty on a monocular rig and when both eyes are required |
| `targets_shown` | one entry per target as it went up: `ordinal`, `target_px`, `image`, `t`, and `sample_scale` on a target the device sampled: the size it was drawn at for the sample, as a multiple of its still size (1.0 for a still target, the pulse's minimum for a pulsating standard target) |
| `targets_verified` | `true` when the per-target call returned raw vectors, `false` when it could not (the result then follows the device), `null` when no target was sampled |
| `max_fit_error_deg` | the rig's `calibration_max_fit_error_deg`, or `null` |
| `device_state` | what the walk started from: `calibration` and `pupil_size_calibration` (`cleared`, or `call missing` for a pypixxlib without the call), `search_limits` (the rectangles per eye, or `null` when they cannot be read) and `search_limits_cleared` |

### Both eyes after a calibration

On a binocular rig the device fits both eyes, whichever the session reads.
`CalibrationResult.calibrated_eyes` is every calibrated eye, left before
right, from `required_eyes` and `other_eyes`, each a `CalibrationEye` that says whether it was
required. Only required eyes decide `ok`.

The look counts are taken in the walk loop from the eye looks the walk
already makes for the eye line; no device read is added for them.

When there is one eye of each kind and the eye the session does not read
has a mean fitted error under half the read eye's, with at least as many
targets measured, the Calibration panel has one line: which
eye fitted better, both errors, and that `eyetracker.eye` in the rig file
reads it (with `monocular: true` to calibrate that eye alone). It is
information: `ok`, the verdict and the session do not follow it.

### The calibration background

VPixx: calibrate on the background the experiment uses, because pupil size
follows luminance and the gaze estimate follows pupil size.

In alhazen they are the same colour by construction. The session has one
window, opened by `PsychoPyDisplay.open()` with
`color=WINDOW_BACKGROUND` (`display/psychopy_backend.py`): mid-grey, (0, 0,
0) in PsychoPy's −1 to 1 `rgb`. Every flip clears to it and nothing changes
it afterwards. The calibration walk, the validation and the drift check
draw only their target on that window (the standard target's hole is filled
with `window.color`), and a task's phases draw their stimuli on the same
cleared window. There is no rig or task field for a background colour.
`tests/unit/test_trackpixx_grey_levels.py` pins it.

A task that covers the screen with a stimulus of another luminance (a full
field, a movie) is not on that background while it is up; the calibration
is then on mid-grey and the trials are not.

### Grey levels of the camera image

`grey_levels()` (`devices/eyetracker/trackpixx_setup.py`) takes the camera
frame at full resolution and, for each eye the device found, the pupil
centre, the pupil's semi-axes and the expected iris size, and returns the
mean of the image and per eye the median grey level inside the pupil and in
the ring between the pupil and the iris circle. The values are the camera's
own, 0 to 255. It is computed on the pixels the Camera panel's frame already
read, at that panel's frame rate, with no device call, and travels with the
frame (`CameraFrame.grey`) as the eye markers do, under the same eye names.

The device reports the pupil's two semi-axes and not the ellipse's
orientation. The pupil region is the disc of the smaller semi-axis, which
lies inside the ellipse at any orientation; the ring runs from the larger
semi-axis to half the iris size. A region with no pixel in the image (an eye
at the edge, a pupil as large as the iris circle) reads as –.

### The device state a walk starts from

When the first target goes up the walk clears the device's calibration and
its pupil-size calibration, in one register write. The pupil-size
calibration is a correction the device applies to the raw vector as a
function of pupil size; one left on the device by an earlier subject would
be applied to this one. A pypixxlib without `TPxPpSizeCalibrationClear` logs
a WARNING and the record says `call missing`.

At `configure()` the log has a WARNING when the device holds a pupil-size
calibration from before the session, and
[`reported_settings()`](#tracker-settings-on-record) has it as
`pupil_size_calibrated`.

**Search limits are kept.** They are the operator's camera set-up.
`configure()` and the start of each walk log them when any is set, the
Camera panel says *search limits set* with the rectangles (the log and the
panel list the eyes that have one set), and every `CALIBRATION` record has
them. The set-up reads at `configure()` (the search limits, the pupil-size
calibration, the lens, distance and pixel density) and the corneal
reflection read are a record, never a failure: one that fails is logged
once and read as not reported. `clear_search_limits: true` clears them
(`TPxClearSearchLimits`) at the start of each walk.

### Setting the camera up

Do this with the live monitor's Camera panel, paused, before the first
calibration of a subject:

1. **Centre both eyes in the image.** Move the camera or the chin rest
   until both eyes sit near the middle, level with each other.
2. **Illuminator level.** Leave *IR intensity* at its default, 8 for
   people. Each eye should have one small, sharp corneal reflection: the
   diamond in the Camera panel should sit on it.
3. **Aperture, then focus.** Set the brightness of the image with the lens
   aperture ring, about 50 to 60 percent open, then focus with the other
   ring on the eyelashes and the reflection. The panel's grey levels say
   what the image holds: the pupil's level should be well under the iris's.
4. **The iris circle.** Fit the circle to the outer edge of the iris, not
   the pupil. The panel shows a suggested size from the lens and distance
   the device reports, for a 12 mm human iris, with a button that applies
   it; the control steps by 2 and by 10 px and takes a typed value. With
   `species: nhp` there is no suggestion.
5. **Search limits against extra reflections.** Glasses, tears or a second
   light can give the device more than one bright spot. VPixx recommends
   search limits for this; set them with VPixx's tools, and alhazen keeps
   and reports them.

### What is not yet measured on hardware

Two things about the corneal reflection read rest on assumptions:

- **The order.** `TPxGetCRCoordinatesInPixels` is read as left camera eye
  first, the order of `TPxGetPupilCoordinatesInPixels`.
- **The value of a lost reflection.** An eye with no reflection is taken to
  read as an exact (0, 0) or a value that is not finite.

`calibration_requires_reflection` is off by default for this reason; the
check on the per-target return does not depend on either. The bench script
checks both on a rig, writes nothing to the device and prints whether each
held:

```
uv run python scripts/trackpixx_reflection_check.py --guided
```

Also assumed: `TPxGetPupilSize` returns the pupil's semi-axes in camera
pixels, the unit of the pupil centre (the grey levels' pupil region rests on
it); the pupil threshold is on the camera image's 0 to 255 scale (VPixx's
documentation of `TPxSetFixedPupilThreshold` gives no scale, and the panel
does not claim one); a second sample of the same target replaces the device's
point for it rather than adding one (the step back and redo path rests on
the same), and cleared search limits read as all zeros.

## Saccade latency from the recorded samples

What a session measures while it runs is not a saccade latency. A gaze phase
ends on the first frame whose sample is outside the fixation window, and
`StimulusResponse` records the time from the stimulus's flip to that frame as
`rt_ms_window_exit_frame`: the **window exit time**, on the frame loop's
clock. It is later than the saccade's onset by the time the eye took to
reach the window's edge, by the tracker's delay in delivering the sample and
by up to a frame of waiting to be read, and it grows with the window's
radius. The session acts on it (the latency bounds, the next phase), and
offline it is a control. `rt_ms` still holds the same number under its old
name; `StimulusResponse(legacy_rt_column=False)` leaves it out.

The latency is measured afterwards, from the samples the tracker recorded at
its own rate, by `alhazen.analysis.saccades`:

| Column | What it is | Time base |
| --- | --- | --- |
| `rt_ms_window_exit_frame` | flip to the frame that read the first sample outside the window | frame read time, session clock |
| `saccade_onset_ms_sample` | event to the first sample over the velocity threshold (Engbert and Kliegl 2003) | tracker sample time |
| `saccade_onset_ms_parser` | event to the start of the EyeLink parser's own saccade | tracker sample time |

```python
from alhazen.analysis.io.eyelink import ensure_asc, read_asc
from alhazen.analysis.saccades import SaccadeParams, compare_with_window_exit, eyelink_onsets

recording = read_asc(ensure_asc(edf_path))
params = SaccadeParams(blink_pad_s=0.05)  # yours to choose; see below
onsets = eyelink_onsets(
    recording, "STIM_ON", px_per_deg=screen.px_per_deg, params=params, span_s=(-0.2, 0.8)
)
by_condition = compare_with_window_exit(run.trials, onsets, by=["condition"])
```

`viewpixx_onsets(read_run(run_dir), "STIM_ON", params=..., span_s=...)` is the
same detector on a TRACKPixx3 run, which has no parser to compare with.

**The detector's numbers are parameters.** `velocity_lambda` (6) and
`min_duration_s` (12 ms) default to the paper's. The velocity window defaults
to the paper's five samples, which is 16 ms at the paper's 250 Hz and 2 ms at
2000 Hz: an onset is resolved to about two sample periods, and a fast
recording may want `velocity_half_width_samples` larger. Blink padding has no
value in the paper and no default here; `SaccadeParams(blink_pad_s=...)` must
be given. `span_s` is the stretch around the event the threshold is computed
over, so it should hold some fixation before the event. Every table carries
the parameters it was made with in `attrs`.

**Gaps.** A missing sample is never interpolated and never differenced
across. `saccade_onset_status` is `detected`, `after_gap` (found, but samples
between the event and the onset were missing or padded, so an earlier
movement may be hidden), `none`, or `unmeasured` (none found and samples
missing). `saccade_n_gaps`, `saccade_gap_total_ms` and
`saccade_gap_before_onset_ms` say how much. An EyeLink parser saccade whose
span holds a blink is the eyelid: `saccade_parser_status` is `blink` and it
has no onset.

**Which time a latency runs from.** A tracker stamps a message when it is
written, which is after the flip it reports. From review 1.3 each task
event's message says which trial it is in, its number among the session's
events and its offset from the event's own time, so the readers can give the
flip's time: `EyeLinkRecording.event_times` and `viewpixx.event_times` return
it with `time_base` `"event"`. A recording made before that has only the
message's time (`"message"`), later than the flip by an amount nobody
recorded, and every onset from it reads that much early. Either way the
flip's time is when `flip()` returned on the session clock; it is not when
the panel lit, which only a photodiode measures.

- **EyeLink.** The tag is written after the text:
  `stim_on ## trial=7 event=12 offset_ms=3.412`. The offset is the session
  clock just before the message was sent less the event's time; the link's
  delay to the Host PC is not in it. Because the tag changes the text,
  `eyetracker.message_tags` on the rig says which messages get it:
  - `auto` (the default) tags only the messages alhazen names itself (the
    event's name lowercased). A message the task's own message map supplies,
    as a string or from a callable, is sent exactly as given.
  - `true` tags every message; `false` tags none.
  - A message SR Research's tools read is never tagged, under any setting:
    `TRIALID`, `TRIAL_RESULT`, `SYNCTIME`, `DISPLAY_COORDS`, `FRAMERATE`,
    and anything starting with `!V` or `!CAL`.

  When the message is sent is `eyetracker.message_delivery`:
  - `inline` (the default, and what every session did before): as the event
    is emitted, ahead of that event's sync pulse and of the events queued
    behind it on the same flip.
  - `after_frame`: the messages of a flip's events are held until all of
    that flip's events, sync marks and records are out, then sent in order.
  - `thread`: sent from a worker thread. Only a tracker that declares its
    messages safe to send from another thread accepts it; the EyeLink
    backend does not, and the session is refused at build.

  The text and its order are the same in all three, and `offset_ms` is read
  just before the send, so a message sent later says so.

  An untagged message has only the time it was written. pylink sends at most
  130 characters of a message and drops the rest without a word, so a text
  that fits but would not with its tag is sent without the tag (one warning
  a session). A message map's fixed string longer than 130 characters is
  refused when the session is built, before the first trial. A callable's
  result is only known while the session runs, so one that long does not
  stop it: the text is sent and the EyeLink cuts it, an error is logged
  once for that event name, and each such message is a
  `TRACKER_MESSAGE_TRUNCATED` event in `events.csv` with the `event` it
  reported, its `length` and the `limit`.
- **TRACKPixx3.** The text is unchanged; `<base>_gaze-messages.csv` gains
  `trial_index`, `event_index` and `event_time_s`.

**The ASC.** `read_asc` keeps both eyes (`eye_samples`), the coordinate type
(`coordinates`: gaze, HREF or raw pupil), the pupil's units (`pupil_units`:
area or diameter), the sample rate and the parser's saccades and blinks.
`ensure_asc` converts with `edf2asc -ftime`: without it a 2000 Hz recording
has two samples on every whole millisecond. An ASC already beside the EDF is
used as it is.

A session whose eye, rate or coordinates changed between recording blocks (at
a recalibration, say) is read like any other. `blocks` has one row per block
with what it recorded, `sample_block` gives each sample's block, and
`blocks_between(t0_ms, t1_ms)` the blocks a trial spans. The saccade
analysis then works trial by trial: a trial whose stretch spans blocks of
different rate or eye, sits in a block without the eye asked for or in
coordinates that are not gaze, or in a block above 1000 Hz converted without
`-ftime`, is `unmeasured` with the reason in `saccade_onset_reason`, and the
other trials are measured.

**Each frame's gaze input** is in the run's journal (`gaze` lines of
`<base>_journal.jsonl`, `read_journal(path).gaze`, columns
`alhazen.data.journal.GAZE_COLUMNS`): the trial and frame, `t_flip` (the flip
that showed the frame the input was read for), `t_sample` (the sample's time
as the backend stamped it on the session clock; the same on a frame that
brought no new sample), `valid`, the position the phases were given, the
drift correction in force, `time_base` (what `t_sample` is the time of) and
`t_read` (when the backend read the sample, where it differs). A journal
written before these two columns reads with them empty. It is what the online decision was made from, so
an online outcome can be checked against the recording frame by frame.

**On the rig.** None of this has been run against a real recording. Before
relying on it: convert one real 2000 Hz EDF and check `read_asc` reports its
eyes, rate and `float_time`; compare `parser_minus_sample_ms` on a real
session; and rerun one existing session through `compare_with_window_exit`
by condition (`window_exit_column="rt_ms"` for a run recorded before the new
column).

## TRACKPixx3 sample time and recording

**What a sample's time is.** Every gaze sample carries a `time_base`:

| `time_base` | `t_sample` is | Backend |
| --- | --- | --- |
| `device_sample` | the timestamp the device returned with the gaze read, mapped to the session clock | TRACKPixx3, `sample_time: device` |
| `first_read` | the session clock when the backend first read that sample | EyeLink |
| `read` | the session clock when the backend read the report | `mouse_sim`; TRACKPixx3 with `sample_time: read`, or a read with no usable timestamp |

None of these is a hardware onset. `device_sample` is the device's own stamp
on the sample, moved to the session clock by a fit; `read` and `first_read`
are later than the sample by the tracker's delay and the wait to be read.

**The two-clock fit.** The backend pairs the device clock with the session
clock at each register refresh (the session clock read before and after, the
midpoint taken), keeps the quickest read in each stretch of device time over
a rolling window, and maps with an offset until the window is long enough
for a rate, then with a line. A rate further from 1 than a crystal can be is
refused and the offset kept. A device clock that goes backwards restarts the
fit. A timestamp the fit puts in the future, a read with no timestamp, and a
read before the fit has a pair keep the read time and are labelled `read`.

**Sample age.** A sample older than `max_sample_age_ms`, by its own time, is
no position (`get_gaze()` returns `None`, as for a blink). Left out, the
limit is the age at which a report already stopped counting (100 ms, or just
past `max_sample_gap_ms`), now measured from the sample's time and not its
read. "A few frames" (25 ms is three at 120 Hz) is shorter than one slow USB
read measured on the rig (20-40 ms), so that limit is not the default: choose
it from the sample-age distribution each run records.

**Alignment marks.** Each line of `<base>_gaze-messages.csv` keeps its
device time and the session time read after it, and gains
`session_before_s` (the session clock before the device was asked) and
`fit_session_time_s` (the mark's device time through the running fit).
`read_run` still fits `device_time_s` against `session_time_s`, as for older
files; the offline times are therefore late by the return leg of the read.

**Recording.** `recording_path: schedule` (the default) records through
VPixx's schedule calls (`TPxSetupSchedule`, `TPxStartSchedule`,
`TPxReadTPxData`): alhazen drains the ring between trials and writes
`<base>_gaze.csv` itself, with the device's own header, so `read_run` reads
it like any other. `recording_path: legacy_csv` keeps pypixxlib's
`TRACKPixx3.saveBufferedData` (`TPxSaveToCSV`), which pypixxlib prints is
not implemented and which counts nothing. The schedule is started and read
back at session setup; a library without the calls, a ring that does not
fill, or frames not on the device's clock refuse the session there and name
`legacy_csv`. Once trials run, a short read, a file that cannot be written
or a ring overwritten before it was drained is recorded and the session
goes on.

**The report.** `<base>_gaze-report.json`
(`alhazen.analysis.io.viewpixx.read_gaze_report`) holds the clock fit
(mode, pairs, residuals, round trip), the sample-age distribution (count,
mean, percentiles, histogram, and how many samples fell back to read time
or were missing by age) and the recording (frames written, the sample
period, gaps and the samples lost in each, ring wraps, overflows, re-arms,
problems). `sample_continuity(run_dir)` makes the same gap count from the
CSV of any run, old or new.

**On the rig.** The schedule path and the device-time stamp were written
from VPixx's documentation and pypixxlib's source and tested against a
synthetic device only. Before relying on them: record ten minutes of
fixation and saccades and read the sample-age distribution and the fit's
residuals from the report; check the recording's frame count is 2000 a
second with no gaps and no overflow; and check the session refuses cleanly,
naming `legacy_csv`, on a library without the schedule calls.

## A TRACKPixx3 with no calibration

The TRACKPixx3's gaze report is a *calibrated* read: the device evaluates its
calibration polynomial, and with no calibration on it every position comes
back NaN and every blink flag set, whether or not the camera sees an eye.
Read as "no eye", that is a misdiagnosis — it cost an afternoon on the rig —
so the backend does three things about it:

- it reads the **raw eye vectors** beside the calibrated positions (the same
  device call hands both back; pypixxlib's own wrapper discards the raw ones),
  so `gaze_status()` can say *which* is missing: "NO CALIBRATION on the
  device — the camera SEES the eye" is a different problem from "no eye in
  the camera image";
- `get_gaze()` reports no position while the device says it holds no
  calibration, and warns once per uncalibrated stretch rather than once per
  frame;
- the session **pauses before trial 1** with `TRACKER NOT CALIBRATED` as the
  reason, so the experimenter calibrates (C, or the live monitor's Calibrate)
  before any trial runs on gaze that is not a position.

The device keeps a calibration across runs. At `configure()` the log says
whether it holds one from before the session — whose, it cannot say — so a
session that ran on a previous subject's calibration is at least a session
whose log says so. Validate it, or calibrate again, before trusting it.

## Tracking one eye (monocular)

For a subject whose second eye tracks badly (a droopy lid, a reflection off
glasses, an amblyopic eye), tracking both eyes means that eye can hold up
every calibration. `monocular: true` tracks only `eye`, end to end:

```yaml
devices:
  eyetracker:
    monocular: true
    eye: right        # required with monocular: left or right, never average
```

On a TRACKPixx3 `eye` is the subject's eye when the rig file sets
`camera_left_is`, and the side of the camera image when it does not
(["Which eye is which"](#which-eye-is-which-on-a-trackpixx3)).

| | EyeLink | TRACKPixx3 |
|---|---|---|
| What the tracker is told | `binocular_enabled = NO` and `active_eye = LEFT/RIGHT`, sent to the Host PC over the link at set-up and again before every calibration | each calibration target's `eyeToVerify` is 1 (the camera's left) or 2 (the camera's right) instead of 3: VPixx's "Calibration Mode: Left Eye Only / Right Eye Only". `eye` is converted to the camera's side through `camera_left_is` |
| Calibration and validation | the Host PC's, on that eye | only that eye is fitted; a target is accepted when **that** eye is in the camera image, the other may be anywhere or nowhere |
| Recording | the EDF and link samples carry that eye only | the device has no one-eye mode: its CSV keeps both eyes, the other **uncalibrated**. Every trial writes `CALIBRATED_EYE <eye> file:<Left\|Right>` beside `EYE_USED`, naming the side of the file that was calibrated, and `read_run` / `read_run_binocular` refuse the other side of such a run |
| Checked | every trial: the recording must report that eye (`eyeAvailable()`), or the trial is refused with what to do (recalibrate, which sends the commands again) | at set-up, in the log: `TRACKPixx3 is MONOCULAR ...` |
| Live monitor | the result names the eye | the eye line and the camera circle are about that eye only |

Off (the default), nothing about either tracker changes. `eye` on an EyeLink
rig is accepted only with `monocular: true` (without it the Host PC chooses
the eye). The stand-ins (`mouse_sim`, `scripted`) refuse both fields.

PyLink 2.2.596 (EyeLink Developer's Kit) has no `LEFT_EYE`, `RIGHT_EYE` or
`BINOCULAR` names. alhazen reads `eyeAvailable()` against the values of SR
Research's `eyelink.h` (0, 1, 2; -1 is no eye data) wherever pylink does not
name them.

**Not yet tested on hardware**: with the other eye covered, a
TRACKPixx3 calibration should complete and validate; an EyeLink's Host PC
should show monocular on its setup screen and record the configured eye. The
last step of the cover-one-eye test below is the check.

## Which eye is which on a TRACKPixx3

VPixx's `left` and `right` are the sides of the camera image, not the
subject's eyes. Its documentation says so:

> In all TRACKPixx3 tools, the directions 'left' and 'right' refer to the
> sides of the camera view as it appears on the display ... these labels may
> not correspond to the left and right eyes from your participant's point of
> view.
>
> — VPixx, *TRACKPixx3 Calibration Walkthrough*

> In tabletop and MEG setups, this view is typically the inverse of the
> participant's first-person perspective.
>
> — VPixx, *Recording Eye Tracking Data with the TRACKPixx3*

So alhazen keeps two vocabularies apart:

- **camera eye**: VPixx's left and right, the side of the camera image the
  eye is on. The device's per-eye arrays, its `eyeToVerify` bits and the
  recording's `Left ...` / `Right ...` columns use it.
- **subject eye**: the subject's own left and right.

The rig file says how the two relate, in one field:

```yaml
devices:
  eyetracker:
    backend: viewpixx
    camera_left_is: subject_right   # or subject_left; left out: not tested
    eye: right                      # with camera_left_is set: the SUBJECT's right eye
```

| `camera_left_is` | Means | What `eye` names |
|---|---|---|
| `subject_right` | the eye on the left of the camera image is the subject's right eye: a camera facing the subject, which VPixx calls typical for tabletop and MEG setups | the subject's eye, also with `monocular: true` |
| `subject_left` | it is the subject's left eye: the camera sees a mirror image | the subject's eye, also with `monocular: true` |
| left out | not tested on this rig | the camera eye: the side of the camera image |

With the field set, the backend converts `eye` to the camera eye for
everything it asks of the device or reads from it: the gaze pair read, the
raw vector checked, the pupil that must be in the image for a target to be
accepted, the `eyeToVerify` mask, the columns named in the marks, the per-eye
calibration fits. The conversion is one pair of functions,
`camera_eye_of` and `subject_eye_of` in `devices/eyetracker/eye_naming.py`;
nothing else swaps eyes. The device's arrays are still split in VPixx's
names: the gaze report, its raw vectors, the calibration's raw vectors and
coefficients are right camera eye first (`NATIVE_EYE_ORDER`), the pupil
sizes and pupil centres left camera eye first (`PUPIL_EYE_ORDER`).

With the field left out, nothing about what is read changes: `eye: left`
reads VPixx's left channel. Every label then says it is the camera's side
("camera's left"), every record says its names are the camera's, and the
rig is told, without being refused: a WARNING before trial 1, a line in
`alhazen check-rig`, a note on the live monitor's Camera panel, and a notice
in the dashboard beside the rig's eye tracker. A set field is logged once at
set-up: `eye: right is the subject's right eye, the TRACKPixx3's Left
channel (camera_left_is: subject_right)`.

### Where each naming appears

| Where | `camera_left_is` set | left out |
|---|---|---|
| The device's per-eye arrays, `split_by_eye` | camera | camera |
| `eyeToVerify` (1 left, 2 right) | camera, converted from `eye` | camera, `eye` as written |
| The recording's `Left ...` / `Right ...` columns | camera | camera |
| `devices.eyetracker.eye` | subject | camera |
| `EYE_USED <eye> file:<Left\|Right\|Left+Right>` | `<eye>` is the rig's `eye` (subject); `file:` is the columns read (camera) | both camera |
| `SUBJECT_EYES ...`, on every trial after `EYE_USED` | `file:Left=right file:Right=left`, or `file:Left=left file:Right=right` | `unknown` |
| `CALIBRATED_EYE <eye> file:<Left\|Right>` (monocular) | `<eye>` subject; `file:` camera | both camera |
| `session.json`, `eyetracker.configured` | `camera_left_is`, `camera_eye`, `subject_eye`, `eye_naming: subject` | `camera_left_is: null`, `camera_eye`, `subject_eye: null` (`average` stays `average`), `eye_naming: camera` |
| The eye line of the calibration guide, the log's messages about an eye | subject (`eyes: left only`) | camera, said (`eyes: camera's left only`) |
| The camera circles' L and R (`CameraEye.eye`) | subject | camera, with a note on the Camera panel |
| `CalibrationTarget.left_px / right_px / left_error_deg / right_error_deg`, the `CALIBRATION` event's `targets`, the calibration plot, Measure rig's calibration report | subject; the event and the report carry `eye_naming: subject` and `camera_eye` | camera; `eye_naming: camera`, the plot's series are "camera's left eye" and "camera's right eye" |
| `CalibrationResult.eye`, the calibration ledger | subject (`right (both eyes calibrated)`); the ledger keeps `eye_naming` and `camera_eye` | camera, said (`camera's right (both eyes calibrated)`) |
| Reusing a calibration | compared by the camera eye as well as by `eye` | the same |
| `read_run(eye=...)`, `GazeRecording.eye`, `file_columns(side)` | camera (a side of the file) | camera |
| `GazeRecording.subject_eye` | subject, from the run's `SUBJECT_EYES` | `None` |
| `read_run_binocular`: `left_*`, `right_*` | subject (`eye_naming: subject`) | camera (`eye_naming: camera`), unless `camera_left_is=` is passed |

The marks keep a run self-describing. `EYE_USED` has three words and its
second is the eye, so a parser that takes `split()[1]` still reads it. With
`camera_left_is: subject_right` and `eye: right` a trial writes:

```text
TRIAL 7 attempt 1
EYE_USED right file:Left
SUBJECT_EYES file:Left=right file:Right=left
```

`SUBJECT_EYES` is one of the backend's own marks, like `TRIAL` and
`EYE_USED`: it is in `<base>_gaze-messages.csv` and raises no session event.

### Reading a run

`read_run` reads the columns the `file:` word names, and an explicit `eye=`
names a side of the file. The recording says both: `eye` is the side read,
`subject_eye` the subject's eye it is, or `None` when the run does not say.

`read_run_binocular` names its columns by the subject's eyes when the run
says which is which, so `left_x_dva - right_x_dva` is positive for
convergence. The run's `SUBJECT_EYES` marks must agree, or the read is
refused. For a run that does not say (no `SUBJECT_EYES` mark, or `unknown`),
state it at read time:

```python
recording = read_run_binocular(run_dir, camera_left_is="subject_right")
recording.eye_naming       # "subject"
recording.naming_source    # "caller" ("run" when the marks say it)
recording.file_side("left")                    # "right": the file's Right columns
file_columns(recording.file_side("left"))      # the device's own columns for that eye
```

An argument that disagrees with the run's own marks is refused. With neither,
the columns keep the file's names, `eye_naming` is `"camera"`, and one
WARNING says the sign of left minus right is not known for the run.

An `EYE_USED` mark without the `file:` word was written before alhazen
2.2.1, whose backend read the gaze report left eye first: its `left` tracked
the file's `Right` columns and its `right` the `Left` ones, and `read_run`
reads it that way, with an INFO line. A two-word `CALIBRATED_EYE left` names
the file's side by its eye word.

### The evidence

The rig measurement of 3 December 2026, on a tabletop TRACKPixx3 rig with
the camera facing the subject (pypixxlib 1.9.2), one eye closed at a time,
with a calibration on the device:

| Array | Only the subject's LEFT eye open | Only the RIGHT eye open |
|---|---|---|
| Gaze report (`TPxBestPolyGetEyePosition`, calibrated) | the first pair holds the eye | the second pair |
| Pupil size (`TPxGetPupilSize`) | the second position | the first |
| Pupil centre (`TPxGetPupilCoordinatesInPixels`) | the second position, x about 1000 px | the first, x about 300 px |
| Raw eye vectors (same call as the gaze report) | an eye in both positions | an eye in both positions |

The camera image is 1280 px wide, so the subject's right eye is on the left
of it. The gaze report's first pair is VPixx's right and the pupil arrays'
second position is VPixx's right: both orders are as alhazen reads them, and
VPixx's right is the subject's left eye. On this rig that is
`camera_left_is: subject_right`.

The raw eye vectors did not drop for a closed eye, with or without a
calibration, so they do not decide which eye is which and the cover test
does not use them.

In a recording of the same day with `eye: right` and the field left out
(VPixx's right, so the subject's left eye), the session's own gaze at each
validation target matches the file's `Right Screen X/Y` to a median 0.5 px
(0.01°; worst 5.9 px) over 8 targets, and the `Left` columns are a median
90 px (1.7°) away. Every per-eye column of one side of the file (screen
position, pupil diameter, raw vector, blink) is present or missing together
in all 185,924 rows: a side of the file is one eye.

**Not yet measured on hardware:** a rig whose camera sees the subject in a
mirror (`subject_left`), and monocular mode (`eyeToVerify` 1 or 2) with one
eye covered.

### The rig test: cover one eye

Do it once per rig, and again after the camera or a mirror is moved or
pypixxlib or the firmware is updated. It needs a subject, a card to hold in
front of one eye, and no session running:

```bash
uv run python scripts/trackpixx_eye_order.py --guided
```

1. Seat the subject so the camera sees both eyes.
2. The script asks for the subject's **LEFT** eye to be covered (the
   subject's own left). Cover it and press Enter. It reads the device for
   about two seconds.
3. It asks for the subject's **RIGHT** eye. Cover it, uncover the left, and
   press Enter.
4. It prints what each array did and the line for the rig file.

| The script prints | Meaning | Put in the rig file |
|---|---|---|
| `camera_left_is: subject_right` | covering the subject's left eye emptied the camera's right side: the camera faces the subject | `camera_left_is: subject_right` |
| `camera_left_is: subject_left` | covering the subject's left eye emptied the camera's left side: the camera sees a mirror image | `camera_left_is: subject_left` |
| `NO VERDICT: the arrays disagree with each other` | the gaze report and the pupil arrays name different eyes | nothing; report it |
| `NO VERDICT: covering an eye changed nothing` | the card did not hide the eye from the camera, or the camera did not see both eyes | nothing; fix the view and run it again |

The script decides from the gaze report when the device holds a calibration,
and from the pupil sizes and pupil centres when it does not. It never decides
from the raw eye vectors, and it writes nothing to the device. Without
`--guided` it prints the same arrays twice a second, for watching them.

Then check the result in a session, with the field set. Every expected
result is in the subject's terms:

- [ ] `alhazen check-rig` prints `eyetracker eyes: eye: ... is the subject's
      ... eye, the TRACKPixx3's ... channel`.
- [ ] **Eye line.** Start a session in `--mode test`, press **C** on the
      pause screen. With the card in front of the subject's **left** eye the
      guide says `eyes: right only`; in front of the right eye, `eyes: left
      only`.
- [ ] **Camera circles.** In the live monitor's Camera panel, cover the
      subject's **left** eye: the circle marked **L** goes, and the circle
      marked **R** stays on the subject's right eye.
- [ ] **Live gaze.** With `eye: left`, cover the subject's left eye and press
      **V**: the validation ends `validation FAILED: no target measured`.
      Covering the right eye instead, it validates.
- [ ] **Recording.** Record two or three trials with the subject's **left**
      eye covered. In `<base>_gaze-messages.csv` each trial has `SUBJECT_EYES
      file:Left=... file:Right=...`; in `<base>_gaze.csv` the side that mark
      gives for the subject's left eye has its `Blink` column at 1 and its
      `Screen X/Y` empty over those trials, and
      `read_run_binocular(run).samples["left_tracked"]` is False there.
- [ ] **Monocular.** With `monocular: true` and `eye: left`, cover the
      subject's **right** eye: the calibration completes and validates.
      Cover the left eye instead: no target is accepted.

## When the tracker drops out mid-trial

A recording can die in the middle of a trial: the link cable is pulled, the
EyeLink Host PC's operator stops recording, the DATAPixx3 loses power or
another program takes it over. A trial that runs on after that has no eye
data behind it and looks like any other trial. So the session asks, on every
frame, whether the tracker is still delivering, and a trial whose tracker
stops is a **system fault** ([architecture.md](architecture.md) §2.2, and
§5.3 "System faults"): `ABORTED`, `fault: tracker_stopped`, paid the task's
`RewardPolicy.on_fault`, served again, held against nobody. A stop during the
trial's closing phase (its feedback, after the measurement) only flags the
row.

`is_recording()` alone could never see this. It is a flag each backend sets
at `start_trial()` and clears at `stop_trial()` — it asks the device nothing
— so a recording that died in between went unnoticed. The check the session
runs now asks a second question, `recording_fault()`, which the EyeLink and
TRACKPixx3 backends answer from their device.

### How a dropout is detected

Two signals:

1. **Stale samples.** While a tracker records, samples keep arriving. A blink
   is a sample that says "no eye" (the EyeLink's `-32768`, the TRACKPixx3's
   `±9000`), not a missing sample, so its timestamp still advances. When the
   newest sample has not been replaced for `eyetracker.max_sample_gap_ms`,
   the recording is called dead. The gap is measured on the session clock
   from when the newest sample was first seen, or from the start of the
   trial's recording if none has arrived since. So the time between trials,
   when nothing is recording, is never counted.
2. **Ask the device.** Its answer says *why*, and for the TRACKPixx3 it is
   the only way to see the recording stop at all.

| | EyeLink | TRACKPixx3 |
|---|---|---|
| the newest sample | pylink's `getNewestSample()`, new when its tracker timestamp changes | the gaze reader thread's newest report (a USB read every 4 ms) |
| stale after (default) | 50 ms | 100 ms |
| the device is asked | `isRecording()`, once the samples are stale, to say why: 0 is "still recording" (so the samples stopped on the way: the cable, the network), a code is how the Host PC's recording ended, no answer is a dead link | by the reader thread, every half limit: is free-run sampling on, is the sample buffer where the session put it (`TPxIsFreeRun`, `TPxGetBuffBaseAddr` after `DPxUpdateRegCache`), and did that register read fail (libdpx's sticky error) |
| also a dropout | — | the reader's last device call raised (the reader has stopped) |

The TRACKPixx3 needs the device asked because its live gaze report and its
recorded samples are separate paths: switch free-run sampling off and the
gaze report carries on while nothing is recorded. The reader also polls the
device's sticky error flag, because libdpx's free functions do not raise. A
USB transfer to a device that went away leaves the gaze read writing nothing,
without raising, and shows up only in that flag.

```mermaid
flowchart TB
  F["every frame, before the phase runs:<br/>the session's tracker health check"] --> O{"is_recording()<br/>segment open?"}
  O -->|"no"| X["fault: tracker_stopped<br/>detail: no recording open"]
  O -->|"yes"| R["recording_fault()"]
  R --> EL{"EyeLink: newest link sample<br/>older than max_sample_gap_ms?"}
  EL -->|"no"| OK["healthy: no device call"]
  EL -->|"yes"| Q["ask isRecording() once:<br/>0, a code, or no answer"]
  Q --> X2["fault: tracker_stopped<br/>detail: the gap, and what the Host PC said"]
  R --> VP{"TRACKPixx3: reader died, reader stalled<br/>past the limit, or the device's last<br/>answer says it stopped recording?"}
  VP -->|"no"| OK
  VP -->|"yes"| X3["fault: tracker_stopped<br/>detail: which, in the device's words"]
  X --> E["engine: ABORTED (or, in the closing phase, flagged);<br/>runner: on_fault paid, served again, WARNING logged"]
  X2 --> E
  X3 --> E
```

**What the check costs.** It runs every frame, 120 times a second on a
120 Hz rig, so the healthy path makes no round trip to a device:

- **EyeLink:** `getNewestSample()`, which copies the newest sample out of
  pylink's own link buffer (pylink's link thread fills it; the Host PC is
  not asked). `get_gaze()` makes the same call in the same frame.
  `isRecording()` is called only once the samples have been stale for the
  limit, once per dropout. How long it takes on the rig is not known yet. It
  may be a round trip to the Host PC, which is why it is kept out of the
  healthy frames. The checklist below measures it.
- **TRACKPixx3:** no device call on the render thread. The check reads what
  the reader thread keeps current: its newest report's time and the device's
  latest answer. The reader makes one extra register round trip every half
  limit (every 50 ms at the default). That is 2 ms as a rule and 20-40 ms at
  worst, the costs measured on the rig for its gaze read.

`get_gaze()` on the TRACKPixx3 stops treating a report as a position when it
is 100 ms old, or `max_sample_gap_ms` plus 5 ms if that is later. Because the
check runs before `get_gaze()` in every frame, a stalled reader is always
called a dropout first. That way it can never show up as a missing position
that a fixation phase would count as the subject breaking fixation.

### What is recorded

The row's `fault` says `tracker_stopped`. The new **`fault_detail`** column
beside it says what the tracker said. So does the fault's WARNING line in `session.log`. The column is there
only on a row whose fault a health check reported. The wording is the
backend's, for a person to read; select on `fault`, never on this.

| What happened | `fault_detail` (abridged) |
|---|---|
| EyeLink: the Host PC's operator stopped recording | `no new sample from the EyeLink for 58 ms (limit 50 ms); the Host PC at 100.1.1.1 reports recording ended (isRecording 3, ABORT_EXPT): its operator aborted the experiment` |
| EyeLink: the cable pulled, the Host PC unaware | `…; the Host PC at 100.1.1.1 still reports recording (isRecording 0), so the samples stopped on their way here — check the link cable and the network …` |
| EyeLink: the link down | `…; the Host PC at 100.1.1.1 did not answer isRecording() (…): the link to it is down — …` |
| TRACKPixx3: its recording switched off | `the TRACKPixx3 stopped recording samples into the session's buffer: free-run sampling is off` |
| TRACKPixx3: the device gone | `the TRACKPixx3 did not answer a register read (DPX_ERR_…): the USB link or the DATAPixx3 stopped responding` |
| TRACKPixx3: a USB call that never returned | `no gaze report from the TRACKPixx3 for 112 ms (limit 100 ms): the gaze reader is stuck in a device call — …` |
| TRACKPixx3: a device call raised | `the TRACKPixx3 stopped answering: …` |

### After a dropout

- **The rest of the trial.** The recording is gone, so a device that refuses
  what comes next is expected: the stop at the trial's end, and the messages
  after the dropout (the trial's `TRIAL_END`, the fault reward's `REWARD`).
  Such a failure is logged, as a WARNING, or as an ERROR for TRACKPixx3
  samples that could not be drained, rather than raised. Raising there would
  end the session inside the trial's own bookkeeping and lose its row.
  Without a dropout, the same failures raise as they always have. A
  TRACKPixx3 message the device could not stamp is left out of
  `<base>_gaze-messages.csv` rather than written with no device time, which
  would pull the analysis's clock fit off.
- **The next trial's start.** This is where a tracker is found to be back,
  or not. The EyeLink starts recording again. The TRACKPixx3 restarts a gaze
  reader that died, once one read proves the device answers, and checks that
  the device is recording into the session's buffer, re-arming it with a
  warning if not. If the device is gone, the start raises a `TrackerError`
  that says what to check (the Host PC's address; the DATAPixx3's power and
  USB cable) and what the previous trial's recording died of. The session
  ends there, and its teardown saves everything it can still reach, as after
  any failure. An EyeLink's EDF is the exception: it is on the Host PC, and
  a dead link cannot bring it over. Teardown then raises a `TrackerError`
  naming the file as it is called on the Host PC and where
  it belongs in the run directory, the run is recorded as `failed` (in the
  database, the saved live monitor and session.log's last line),
  and the link is closed all the same. Copy the file off the Host PC by hand
  to that path. See "The EDF's name on the Host PC" below: later sessions
  record under other names, and warn of it until it is there.
- **The EDF's name on the Host PC.** Every connect opens its EDF under a
  name of its own, so a recording left on the Host PC is not replaced by
  the next session and does not stop it.
  - *The name.* Two characters from `edf_host_filename` (the first two of
    its stem, upper case: `AL` for the default `alhazen.EDF`) and six
    letters and digits that count the seconds since 2020 in base 36, plus
    `.EDF`: `AL6T2K9F.EDF`. That is within SR Research's documented limit
    (8 letters, digits or underscores, plus the extension). The name
    written as `edf_host_filename` is itself never opened; an existing rig
    file needs no change. The name a session opened is logged at connect with
    the run's EDF path, is in the run's `session.json`
    (`eyetracker.reported.applied.edf_host_file`), is the tracker's
    `host_file`, and is in every error about the file. The EDF's
    name in the run directory is unchanged (`<base>.edf`).
  - *The records.* Under the rig's data root,
    `<data_root>/eyelink/host-files/<HOST NAME>.json`, one per EDF that is
    on the Host PC and not yet in its run: written (state `open`, with the
    run's EDF path) before the file is opened, rewritten (`not retrieved`,
    with the reason and the size the Host PC reported) when a transfer
    fails or cannot be verified, and removed when that session's own
    transfer is verified. A session removes only its own.
  - *An earlier EDF still there.* Each later connect logs a WARNING per
    recorded file with its Host name and the path to copy it to (or that
    the path is not recorded, with the record to delete once it is dealt
    with), and carries on. Nothing is sent to the Host PC about an earlier
    file: it is not opened, closed, fetched or deleted. Copying it to the
    recorded path clears its record at the next session's connect, once
    the file there passes the check a transfer has to pass: it exists, is
    not empty and, where the Host PC reported the EDF's size, is that size
    (the part of a file a failed transfer left is not taken for the copy).
    Where that check cannot be made or fails (no path recorded, the path
    unreadable, the wrong size) the record is kept and the warning says
    why.
  - *Markers from review 2.3*
    (`<data_root>/eyelink/<edf_host_filename>.on-host.json`) are read where
    they are and not rewritten: they are warned of in the same way, where
    2.3 refused the connect with `HostFileNotRecovered` (still importable,
    no longer raised), and are cleared by the same verified copy at the
    recorded path, or by deleting the marker; otherwise they are kept.
  - *`check-rig` and `measure`'s connect* open `<PREFIX>CHK.EDF` (shorter
    than any session's name, so never one), record nothing in it, and do
    not fetch it; each check replaces the last check's empty file. They
    write and remove no record, and report the name opened and the files
    still recorded (`edf_host_file`, `edf_unrecovered`).
  - *What this cannot guarantee.* The SDK's `openDataFile()` replaces a
    file of the same name without an error, and the documented API has no
    call that lists the Host PC's files or asks whether one exists. So
    alhazen never asks the Host PC: a name is known to be unused only from
    this data root's records and this computer's clock. A name already
    recorded, or equal to `edf_host_filename`, is skipped, ignoring case as
    the Host PC does; a clock set back onto a recorded name moves on to the
    next free one. Not covered: a file made by other software or by another
    computer or data root using the same Host PC and the same two-character
    prefix; a clock set back after the records were deleted or after the
    earlier session's EDF was transferred but not deleted from the Host PC
    (a transferred EDF stays on the Host PC, and its name is then free
    again as far as alhazen knows; only a copy already in its run could be
    replaced there); two rigs without a data root. Give rigs that share a
    Host PC different first two characters. None of this has been run
    against an EyeLink.
- **A command the Host PC does not take.** Every command alhazen sends is
  checked: what `sendCommand()` returned and the Host PC's own result
  (`commandResult()`). During setup (connect, configure, the eye mode) a
  refused command, or a data file the Host PC will not open, stops the setup
  with an error naming the command or the file (`EyeLinkCommandError`,
  `EyeLinkDataFileError`, both `TrackerError`s), before any subject is
  recorded. While a session runs, the commands sent only draw on the Host
  PC's own screen (`clear_screen`, `record_status_message`, `draw_box`,
  `draw_cross`) or set the advance mode before a calibration: a refusal is
  logged as a WARNING, kept (`EyeLinkTracker.command_failures`), and the
  session carries on. A Host PC that does not answer within 500 ms has
  refused nothing and is logged the same way. The trial's cross and boxes
  are drawn before its recording starts, while the Host PC is offline, and
  each command ends with a color (`draw_cross x y 15`,
  `draw_box x1 y1 x2 y2 15`): the Host PC takes neither a drawing command
  while it records nor one without its color ("Unexpected EOL", which
  pylink raises as `RuntimeError`). Such a refusal of a drawing command,
  with the link still connected, is also logged and kept, and the trial
  runs; with the link down it is the link's failure, and the trial's start
  ends the session. The file sample data asks for
  `PUPIL` (raw pupil coordinates), the documented token; `RAW`, sent before
  2.3, is not one.
  (With no run behind it — `check-rig` — a dead link loses nothing and is
  only logged.)
- **A tracker that keeps dropping out.** If the device answers but drops
  out again, trial after trial, each trial is served again. Left alone, that
  would be a loop that pays the fault reward every time. So after
  `max_consecutive_dropouts` trials in a row (3 by default) the session stops
  at the pause screen, in red, headed:

  ```
  THE EYE TRACKER DROPPED OUT ON 3 TRIALS IN A ROW — last: <what the tracker
  said>. Check the tracker and its connection to this machine before resuming;
  those trials are served again
  ```

  The pause menu's C/V/D are there for after the fix. A trial the tracker
  records through ends the run of dropouts. The count starts over after the
  pause. An experimenter's own pause neither counts nor ends it. This is
  separate from the subject's failure streak (`max_consecutive_failures`),
  which leaves tracker-stopped trials out altogether.

### Checking it before a session: `alhazen check-rig`

After connecting, check-rig runs the detection on the tracker itself, with
the session's own code:

1. It opens a recording segment as a trial does. The TRACKPixx3 is configured
   first, which starts its recording and gaze reader and needs no window.
   Then it polls the session's own health check at 120 Hz for 1 s. Nothing
   may be reported. It writes down the longest stretch without a new sample.
2. It stops the recording through the SDK, behind the session's back: the
   EyeLink's `stopRecording()` (the Host PC leaves record mode, as when its
   operator stops recording), or the TRACKPixx3's `TPxDisableFreeRun()`.
3. It polls until the health check reports. The check passes if the report
   comes within the limit plus 50 ms.

```
OK   eyetracker: eyelink at 100.1.1.1 responded; a stop through the SDK was reported in 50 ms (limit 50 ms)
FAIL eyetracker: eyelink at 100.1.1.1 responded, but a stop through the SDK was NOT reported within 2 s — dropout detection is not working on this tracker, …
FAIL eyetracker: eyelink at 100.1.1.1 responded, but the dropout check fired while the tracker was recording normally — it would abort every trial: …
```

The `--record` file keeps all of it under the eye tracker's `dropout` key:

| key | what it is |
|---|---|
| `limit_ms` | the `max_sample_gap_ms` tested |
| `longest_gap_ms` | the longest stretch without a new sample while recording normally. The margin between this and the limit is how close ordinary delivery comes to a false dropout |
| `check_us_mean`, `check_us_max` | what one health-check call cost, healthy, on this machine: the per-frame price |
| `stopped_by` | what the check did to stop the recording |
| `latency_ms`, `detail` | how fast the stop was reported, and the sentence a session's row would carry — for the EyeLink, it includes what `isRecording()` answered after the stop |
| `detecting_check_us` | what the call that caught it cost (the EyeLink's includes `isRecording()`) |
| `false_alarm`, `error`, `verdict`, `ok` | what went wrong, if anything, and the verdict |

The summary beside it prints the same numbers.

### A manual cable-pull test

check-rig stops the recording through the SDK, which is not the same as a
cable coming out. Once per rig, and after changing a cable or the network,
pull it for real:

1. Start a session in test mode with the tracker live (`--mode test`), and
   let a few trials run.
2. Mid-trial, **pull the tracker's cable**: the EyeLink's Ethernet cable
   between this machine and the Host PC, or the TRACKPixx3's USB cable
   between this machine and the DATAPixx3. Plug it back in a few seconds
   later.
3. Expect that trial to end as `ABORTED` within about the limit (50 ms on
   the EyeLink, 100 ms on the TRACKPixx3). Its row should say `fault:
   tracker_stopped`, and `fault_detail` should say what the tracker said.
   `session.log` should carry the same words in the fault WARNING.
4. Expect the next trial either to record again (the cable is back) or to end
   the session with `could not start recording` / `is not answering` naming
   the rig. Leave the cable out for three trials' worth of starts, if the
   device keeps answering, and expect the red `THE EYE TRACKER DROPPED OUT ON
   3 TRIALS IN A ROW` pause.
5. Do the same with the EyeLink Host PC's own stop, from its record screen,
   and with the DATAPixx3's power switched off.

### Rig verification checklist

The detection was built against simulated SDKs (`tests/fake_sdk.py`). What
they assume about the real devices has to be checked on the rig, once per
tracker, and again after an SDK update:

- [ ] **`alhazen check-rig --record …` passes the dropout test.** Keep the
      record. Its `dropout.detail` is what the tracker answers after a stop
      through the SDK. On the EyeLink, it should name a non-zero
      `isRecording` code (`TRIAL_ERROR` or similar). An answer of 0 means
      pylink still reports recording after `stopRecording()`: detection then
      rests on the stale samples alone, which still works, but report it.
- [ ] **What `isRecording()` returns while recording normally** (EyeLink).
      Expect `0`. Check it with the session closed and nothing else
      connected to the Host PC:

      ```python
      import pylink
      el = pylink.EyeLink("100.1.1.1")   # the rig's host_ip
      el.startRecording(1, 1, 1, 1); pylink.pumpDelay(100)
      print(el.isRecording())            # expect 0
      # now stop recording on the Host PC's own screen, then:
      print(el.isRecording())            # expect a code: -1, 1, 2 or 3
      el.close()
      ```
- [ ] **What it returns after a Host PC stop and after a cable pull**
      (EyeLink). The manual test above: `fault_detail` names the code, or
      `isRecording 0`, or no answer. Write down which, for each.
- [ ] **The per-frame cost.** `dropout.check_us_mean` and `check_us_max`
      should be a small fraction of a frame (8.3 ms at 120 Hz), microseconds
      rather than milliseconds. Also look at the session's `frames.csv`
      around trials: turning dropout detection on must not have added
      dropped frames. On the EyeLink, `detecting_check_us` is the price of
      `isRecording()`. It is paid once per dropout, but write it down: if it
      is milliseconds, it is a round trip.
- [ ] **The limit against the real sample rate.** Read the EyeLink's rate
      off the Host PC (its setup screen; 250, 500, 1000 or 2000 Hz). The
      limit should span at least ten samples, which the 50 ms default does at
      250 Hz and up. On both trackers, `dropout.longest_gap_ms` should sit
      well under the limit: well under half of it, run after run. On the
      TRACKPixx3 this is the USB read's tail. If it creeps toward the limit,
      raise `max_sample_gap_ms` rather than letting normal recording abort
      trials.
- [ ] **No false alarm on the TRACKPixx3, calibrated and not.** The
      device keeps a calibration across runs, so the uncalibrated case comes
      up rarely. The first time it does (a fresh device, or right after a
      calibration that did not take), run check-rig then too. The reader
      treats any libdpx error left behind after its reads as a device that
      stopped answering. If the uncalibrated gaze read sets such an error,
      check-rig fails with `fired while the tracker was recording normally:
      … did not answer a register read`. Report it if so.
- [ ] **The corneal reflection read** (TRACKPixx3).
      `scripts/trackpixx_reflection_check.py --guided` prints whether the
      order and the lost-reflection value are as assumed. Until both read
      HELD, keep `calibration_requires_reflection` off.
- [ ] **What the per-target calibration call returns for a covered eye**
      (TRACKPixx3): calibrate with the non-required eye covered, and with
      the required eye covered at one target. The first is accepted; the
      second is refused with `not measured`.
- [ ] **A re-sample replaces the device's point** (TRACKPixx3): refuse one
      target once, sample it again, and compare the fitted errors with a
      walk that had no refusal.
- [ ] **Clearing the pupil-size calibration** (TRACKPixx3):
      `TPxIsPpSizeCalibrated()` reads false after a walk on a device that
      held one.
- [ ] **The suggested iris size against the camera image** (TRACKPixx3):
      apply it and see the circle on the outer edge of the iris.
- [ ] **`TPxDisableFreeRun` exists in the rig's pypixxlib.** check-rig says
      `this pypixxlib has no TPxDisableFreeRun()` if not.
- [ ] **A real cable pull and a real Host PC stop are caught** (the manual
      test above), within about the limit, with the next trial recording
      again once the cable is back.

## Tracker settings on record

Every run with an eye tracker writes what the tracker was set to into
`session.json`, under `eyetracker`:

```json
"eyetracker": {
  "schema_version": 1,
  "backend": "viewpixx",
  "configured": {"species": "nhp", "led_intensity": 10, "mean_threshold_deg": 1.0, "...": "..."},
  "reported": {
    "when": "before trial 1",
    "read_utc": "2026-01-01T10:00:00+00:00",
    "values": {"led_intensity": 10, "iris_size_px": 120, "firmware_revision": 27, "...": "..."},
    "not_reported": {"species": "libdpx only sets it (TPxSpecies); the device cannot report it"},
    "read_by": {"led_intensity": "TPxGetLEDIntensity"},
    "applied": {"species": "nhp", "pupil_threshold": 40},
    "measured": {"sampling_rate_hz": {"value": 2000.0, "method": "...", "intervals": 50}}
  },
  "reported_at_end": {"when": "teardown", "values": {"...": "..."}, "changed": {}},
  "species": {"configured": "nhp", "reported": null, "subject_kind": "monkey", "agrees": true},
  "led_intensity_range": [1, 15],
  "warnings": []
}
```

- **`configured`** is what the rig file asked for, in one place: the
  accuracy limits and their rule, the drift limit and where it came from,
  the validation targets, `sample_time`, `recording_path`, `message_tags`,
  the species and the camera settings. On a TRACKPixx3 it also says whose
  left and right the run uses: `camera_left_is` as the rig file states it
  (null when it does not), `camera_eye` (the camera eye read: the device's
  and the file's name for it), `subject_eye` (the subject's eye that is;
  null when not known) and `eye_naming` (`subject` or `camera`). The
  `tracker` block of `<base>_data-quality.json` is this same record.
- **`reported`** is what the device or its vendor library answered before
  trial 1. `values` holds the answers, `read_by` the call each came from,
  and `not_reported` every setting that has no answer, with the reason.
  `values` holds device answers only. Two things that are not answers are
  kept apart from them: `applied`, what this session wrote to the device
  and the device cannot say back (the TRACKPixx3 species and pupil
  threshold; each is also under `not_reported`), and `measured`, what the
  backend estimated from its own data, with the method. Nothing in
  `reported` is copied from the rig file. `read_utc` is when the device was
  asked.
- **`reported_at_end`** is the same read at teardown; `changed` lists each
  setting whose value differs from the first read (`{before_trial_1,
  teardown}`). A change made on the live monitor is also a
  `TRACKER_SETTING` event with its time.
- **`warnings`** names a species that does not suit the subject, and each
  setting the rig asked for that the device reports another value of. Only
  `values` are compared with the rig: an applied or measured value is never
  treated as a readback.

What is read:

| | EyeLink | TRACKPixx3 |
|---|---|---|
| Sampling rate | `sample_rate` | not reported (no call reports it); `measured.sampling_rate_hz` is 1 / the median interval between the device timestamps of the first recorded samples, with the number of intervals |
| Filters | `heuristic_filter` | `median_filter`, `hdr` |
| Pupil and CR modes | `use_ellipse_fitter`, `pupil_size_diameter`, `corneal_mode` | not reported; `applied.pupil_threshold` is what this session set, if it set one |
| Parser | `recording_parse_type`, `select_parser_configuration`, `saccade_*_threshold`, `saccade_pursuit_fixup`, `fixation_update_interval` | not reported (libdpx only sets the fixation and saccade detection) |
| Species | not a setting of the device | not reported; `applied.species` is what this session sent |
| IR level | `elcl_tt_power` (illuminator power) | `led_intensity` |
| Camera | `elcl_select_configuration`, `binocular_enabled`, `active_eye` | `iris_size_px`, `distance_mm` (as `TPxGetDistance` answers) and `distance_cm` (that over 10), `lens`, `search_limits` |
| Data | `file_event_filter`, `file_sample_data`, `link_event_filter`, `link_sample_data`, `calibration_type`, `enable_automatic_calibration`, `screen_pixel_coords` | |
| Versions | `tracker_version` (the Host PC's), `pylink_version` | `firmware_revision` and `part_number` (of the DATAPixx3 that hosts the camera), `pypixxlib_version` |

The EyeLink's values are the Host PC's own text, read one variable at a time
over the link. pylink has one reply slot for reads and nothing that ties a
reply to its request (`readRequest` clears the slot; `readReply` returns the
reply's text, or an empty string while there is none), so an answer arriving
after its wait ran out would be read as the next variable's. The read
therefore **ends at the first variable not answered within 500 ms**: that
variable and every one after it are listed under `not_reported`, and none of
them is asked. A Host PC that lacks one of alhazen's names (the list is in
the order of the table above) names the ones it has in
`eyetracker.eyelink_read_variables`. Which variables a given Host PC answers
has not been checked on hardware.

A tracker that will not answer never stops a session: the read is a line in
the record and a warning in `session.log`. Runs recorded before this have no
`eyetracker` key.

## Configuration

```yaml
devices:
  eyetracker:
    backend: viewpixx
    eye: left                      # TRACKPixx3: the subject's eye with camera_left_is set, else the camera's side
    # camera_left_is: subject_right  # TRACKPixx3 only: subject_right (camera faces the subject) or
                                   #   subject_left (mirror image); left out: not tested, and said so
    monocular: false               # true: track only `eye` (both trackers; see "Tracking one eye")
    calibration_type: HV5          # H3 · HV3 · HV5 · HV9 · HV13 (EyeLink); HV5 · HV9 · HV13 (TRACKPixx3)
                                   # left out: HV5, or HV13 on a TRACKPixx3 with species: human
    calibration_area: 0.6          # fraction of the screen the grid spans
    calibration_advance: manual    # or auto; the live monitor can switch it during a session
    calibration_auto_fixation_ms: 500   # automated routine: fixation that moves the target on (100-5000)
    calibration_auto_settle_ms: 500     # ...counted from this long after the target appears
    calibration_fixation_check: true    # TRACKPixx3: sample a target only once the eye rests on it
    calibration_fixation_tolerance_deg: 1.0   # ...how still the raw eye vector must be for 300 ms
    validate_after_calibration: true
    accuracy_max_deg: 1.0          # mean target error a validation may have
    accuracy_worst_max_deg: 2.0    # worst target error; left out: twice accuracy_max_deg
    validate_reused_calibration: true   # R at the request before trial 1 validates first
    calibration_reuse_max_age_h: 12     # left out: no age limit on a reused calibration
    device_id: tracker-1           # which tracker, free text; left out: not compared
    tracking_mode: pupil-CR 1000 Hz     # how it tracks, free text; left out: not compared
    validation_targets: calibration     # or held_out · HV5 · HV9 · HV13: which points a validation walks
    validation_extra_points_deg: [[8, 0], [-8, 0]]   # more points, degrees from centre; left out: none
    validation_min_unique_samples: 5    # new samples a validation or drift target needs
    validation_min_valid_fraction: 0.8  # ...and the share of its window holding a position
    # drift_max_deg: 3.0           # largest offset a drift correction will apply;
                                   # left out, it is accuracy_max_deg (was 3.0 before review 2.3)
    camera_image: true             # TRACKPixx3 only: the live monitor's camera panel
    species: human                 # TRACKPixx3 only: human or nhp (non-human primate); left out: the device
                                   #   keeps the mode it holds, which cannot be read back, and the session says so
    iris_size_px: 120              # TRACKPixx3 only: expected iris size, camera px; the circle fits the
                                   #   outer edge of the iris, not the pupil
    # calibration_max_fit_error_deg: 1.0   # TRACKPixx3 only: a required eye's worst fitted error over this
                                   #   fails the calibration; left out: no limit
    calibration_requires_reflection: false   # TRACKPixx3 only: true refuses a target whose required eye
                                   #   has no corneal reflection
    clear_search_limits: false     # TRACKPixx3 only: true clears the camera's search limits at each walk
    species_mismatch: warn         # TRACKPixx3 only: warn, or refuse a session whose subject_kind is the other species
    led_intensity: 8               # TRACKPixx3 only: IR illuminator, 1-8 (1-15 with species: nhp, applied only for subject_kind: monkey); VPixx: leave it at 8 for people
    # eyelink_read_variables: [sample_rate, heuristic_filter]   # EyeLink only: the Host PC variables read back
                                   #   for session.json; left out: alhazen's own list
    pupil_threshold: 0             # TRACKPixx3 only: pupil grey level, 1-255; 0 = automatic
    max_sample_gap_ms: 100         # no new sample for this long mid-trial = a dropout
                                   #   (default: 50 on an EyeLink, 100 on a TRACKPixx3)
    max_consecutive_dropouts: 3    # dropouts in a row before the session pauses
    sample_time: device            # TRACKPixx3 only: device (the device's timestamp) or read
    max_sample_age_ms: 100         # TRACKPixx3 only: a sample older than this is missing
                                   #   (left out: 100, or just past max_sample_gap_ms)
    recording_path: schedule       # TRACKPixx3 only: schedule, or legacy_csv (pypixxlib's writer)
```

### Species and the IR illuminator (TRACKPixx3)

Set `devices.eyetracker.species` to `human` or `nhp` in the rig YAML, or
choose **Species** under **Eye tracker** in the rig's Settings. It is VPixx's
*Species Optimizations* device setting
([TRACKPixx3 device settings](https://docs.vpixx.com/labmaestro/trackpixx3-eye-tracker)):

- `human`: the standard settings and algorithms. The infrared intensity is
  limited to 0-8.
- `nhp` (non-human primate): the allowed infrared intensity goes up to 15,
  and the device relaxes its limit on the detected pupil size relative to
  the iris width. VPixx: this mode "should not be used with human
  participants".

The request is sent at session setup, before calibration, and recorded in
the run's rig snapshot and in `session.json`. Three limits on what that
record means:

- **The device cannot be asked.** libdpx has `TPxSpecies(setter, mode)` and
  nothing that reads the mode back, so the run records the species as *asked
  for*, never as reported.
- **Left out, the mode is not known.** Omit `species` (or select **Not
  set**) and alhazen sends nothing: the device stays in whatever mode
  LabMaestro or an earlier session left it in, and the record says the
  species is not stated. Name the species on every rig that tracks one.
  A session on such a rig says so and refuses nothing: a WARNING before
  trial 1, a line in `alhazen check-rig` (`eyetracker species`), a note on
  the live monitor's Camera panel and a notice beside the rig's eye tracker
  in the dashboard. When the task declares a `subject_kind` the text names
  the value to set: `human`, or `nhp` for a monkey. Nothing is applied for
  you.
- **The mode values are not documented.** alhazen sends 0 for `human` and 1
  for `nhp`; pypixxlib wraps the call without saying what the values are,
  and they have not been verified on hardware. An older VPixx library
  without `TPxSpecies` logs a warning and leaves the device unchanged.

Recalibrate after changing the mode.

`led_intensity` above 8 needs two things, both stated: the rig says
`species: nhp`, and the session's task declares `subject_kind: monkey`.

- The rig file accepts 1-8, or 1-15 with `species: nhp`. (0 turns the
  illuminator off and is never accepted.)
- A session applies a level above 8 only for a declared monkey. For a human,
  and for a task that declares no `subject_kind`, a rig asking for more than
  8 is **refused when the session is built, before the tracker is opened**:
  nothing is sent to the device, and the level is not lowered to fit. Set
  `led_intensity` to 8 or less for that subject.
- The backend holds the same rule itself, at connect, at configure and in
  its setter, and the live monitor's IR control offers 1-8 unless both
  conditions hold. A change past the range is answered on the page and
  nothing is sent or recorded.
- `alhazen check-rig` and the measure modes have no subject, so they refuse
  a rig whose `led_intensity` is above 8.

`session.json` records the range the session had (`eyetracker.
led_intensity_range`).

A session whose task declares a `subject_kind` is checked against the
species before trial 1: `nhp` with a human, or `human` with a monkey, is
logged as a warning and written to `session.json` (`eyetracker.species`,
`eyetracker.warnings`), and the session runs. Set `species_mismatch: refuse`
to have such a session refused when it is built, before the tracker is
opened. Nothing is checked when either is left unstated.

The species also closes the reward line. A session whose task declares no
`subject_kind`, on a rig whose tracker says `species: human`, opens no
reward dispenser and uses none handed to it, as for a declared human: the
task pays nothing and the manual reward key does nothing (a WARNING in the
log says so; a task with `mid_trial_reward` is refused at build). Declare
`subject_kind: monkey` for a monkey session on such a rig. Nothing else is
inferred from the species, and a declared kind is never overridden.

Every field is checked when the rig loads: a layout the EyeLink does not
accept, a limit of zero, or a TRACKPixx3-only field on an EyeLink rig fails
there — not on the Host PC's screen in another room with the subject already
seated.

`max_sample_gap_ms` has bounds. It must be at least 20 ms on an EyeLink:
five samples at the slowest rate an EyeLink records at, 250 Hz. On a
TRACKPixx3 it must be at least 50 ms, past one slow USB read (20-40 ms,
measured on the rig). It can be at most 1000 ms on either: past a second, a
fixation phase has usually ended the trial as the subject's failure before
the dropout is called. There is no sample rate in the rig config to check it
against. The EyeLink's rate is set on its Host PC and the TRACKPixx3's by
VPixx's tools, so the floor is the slowest delivery each backend can have,
and the checklist above compares the limit with the rig's real rate. Left
out, the backend's default is written into the config as it loads, so the
run's `config_snapshot.yaml` records the number the session ran with. Both
fields are refused on `mouse_sim`, which streams nothing that could stop.

## The calibration target

What the subject looks at during a calibration is two choices, independent of
each other and of the layout (`calibration_type`), which they never change:

- **appearance**: the `standard` target (a black disc with a hole, 24 px
  across, what every calibration drew before the choice existed and still
  the default); `images`, the pictures named, one per target in the order
  listed; or `random_images`, a random picture per target from the names
  given, or from all 38 when none are;
- **motion**: `still`; `pulse`, in which the target — disc or picture —
  swells and shrinks smoothly about a centre that never moves;
  `ring_shrink`, a thin ring that closes in on an unchanged target again and
  again; or `ring_knock`, a thin ring that swells out from the target and
  comes back with a knock, until the target is fixated.

```yaml
devices:
  eyetracker:
    backend: eyelink
    calibration_type: HV9
    calibration_target:
      appearance: random_images      # standard · images · random_images
      images: [monkey_1, monkey_4, food_3]   # images: shown in this order; random: the set drawn from
      image_size_dva: 2.5            # a picture's longer side when still
      motion: pulse                  # still · pulse · ring_shrink · ring_knock
      pulse: {rate_hz: 1.0, min_scale: 1.0, max_scale: 1.4}
      # ring_shrink: {start_scale: 2.5, end_scale: 1.0, rate_hz: 3.0, line_width_dva: 0.1}
      # ring_knock: {max_scale: 2.0, rate_hz: 1.0, line_width_dva: 0.1, knock: true, knock_volume: 0.5}
```

The pictures are Realtime RDK's (`sh4r11f/realtime-rdk`, `assets/calibration`
at `0fe02e1`): 10 monkeys (`monkey_1`…`monkey_10`), 24 foods (`food_1`…`food_24`),
3 other animals (`animal_1`…`animal_3`) and a tree (`tree_1`), RGBA with
transparent backgrounds. They ship inside alhazen
(`src/alhazen/calibration_images/`), so an installed rig calibrates with them
offline; each is checked against its recorded SHA-256, mode and size before
it is shown. A picture keeps its aspect and transparency.

**The pulse.** A target's size, `t` seconds after it appeared, is its still
size times `min_scale + (max_scale - min_scale) * (1 - cos(2*pi*rate_hz*t)) / 2`:
it appears at `min_scale`, reaches `max_scale` half a cycle later and comes
back without a jump. `t` is read from the session clock on every frame, so the
rate is the same at 60 Hz as at 240 Hz and a late frame shows the size of its
own moment. The defaults (1 Hz, 1.0–1.4×) are Realtime RDK's. Bounds: rate
0.1–2 Hz; scales 0.5–2.0× and at least 0.05 apart.

**The rings.** Both draw an outline only, in the dot's colour (`dot_color`),
around a target that itself does not change. A ring's size is a multiple of
the target's still size (the dot's diameter, or a picture's longer side): at
1 the ring lies on the target's edge. Its line is `line_width_dva` wide, in
degrees of visual angle, so it looks the same on any monitor at any distance
(0.1°, the default, is about 4 px on a display with 40 px per degree). Like
the pulse, both are timed from the session clock on every frame, so the rate
does not depend on the refresh rate.

- `ring_shrink`: `t` seconds after the target appeared the ring's size is
  `start_scale - (start_scale - end_scale) * ((t * rate_hz) mod 1)`: it
  starts at `start_scale`, shrinks at a constant speed to `end_scale` and
  starts again. Defaults: 2.5× down to 1×, 3 times a second. It runs for as
  long as the target is up.
- `ring_knock`: the ring's size is
  `1 + (max_scale - 1) * (1 - cos(2*pi*rate_hz*t)) / 2`: it starts on the
  target's edge, reaches `max_scale` half a cycle later and comes back. Each
  time it is back on the target a knock plays. Defaults: out to 2× and back
  once a second, knock on at volume 0.5. `knock: false` (or `knock_volume: 0`)
  keeps the ring and plays nothing.

Bounds: rate 0.1–5 Hz; scales 1–6×, `ring_shrink`'s two at least 0.1 apart
and `ring_knock.max_scale` at least 1.1; line 0.02–1°; `knock_volume` 0–1.

The knock is a short wood-block-like sound, 60 ms: a 220 Hz tone that
decays in about 12 ms, with a brief click of noise at its start. It is
generated in code when the target presenter is built, once, like the
walk's beeps: no sound file ships, and nothing is built during the frame
loop. If the sound cannot be made or played, one warning is logged and the
ring carries on in silence.

**What stops the knocking ring.** It runs until the target is fixated, and
then ring and knock stop for that target. The target's entry in
`targets_shown` records when and why: `motion_stopped_t`, and
`motion_stopped_by`, one of

- `on_target`: gaze was seen on the target. Only a walk with a position
  estimate (alhazen's validation and drift correction) can say this.
- `accepted`: the target was taken, by the experimenter's accept or the
  automated routine, whatever the error measured.
- `ended`: the Host PC took the target down.

**Seen on the target** is the ring's own criterion, apart from reward and
accuracy: the newest window of gaze (`sample_s`) is full, has the eye
throughout and enough new samples, holds still within `stable_deg`, and
its median is within **4° of the target's centre** (`cue_on_target_deg`
in `ProcedureTiming`; not a rig setting). An eye that holds still
somewhere else leaves the ring knocking. 4° is forgiving on purpose: the
gaze is read through the fit being checked, which may be a few degrees
off. A fit further off than that keeps the ring going until the target is
taken. This tolerance gates nothing else: a manual accept on a
stable fixation 6° off is taken and paid at the press (under `fixation`)
and stops the ring as `accepted`, and its error counts toward pass and fail
as always.

| Tracker and procedure | The ring stops when |
|---|---|
| Validation, manual | gaze is seen on the target (`on_target`), or the accept is taken (`accepted`), whichever is first. An accept that is refused does not stop it |
| Validation, automated | the routine takes the target on its first stable window: `on_target` if that window is within the tolerance, `accepted` if not (the target is over and its error stands). An operator SPACE taken there is `accepted` |
| Drift correction | as validation; in manual mode SPACE stops the ring at the press (`accepted`) and the measurement follows |
| TRACKPixx3 calibration | the target is taken (`accepted`): the experimenter's SPACE with the eye in the camera image, or the device sampling the target. The walk's fixation gate reads the raw eye signal, which says the eye is still, not where it is, so it does not stop the ring |
| EyeLink calibration, first or repeated | alhazen sends an accept for the target (`accepted`), or the Host PC takes the target down (`ended`: it took it itself, or the walk moved on) |
| Mouse stand-in calibration | the target is accepted, manual or auto (`accepted`) |

A calibration has no position estimate to judge by: a first one has no
fit, and during a recalibration neither device gives alhazen gaze through
the old fit (the Host PC gives none at all; the TRACKPixx3 is in its
calibration mode). So on every tracker a calibration's ring stops at the
acceptance, never as `on_target`.
A ring that stopped stays stopped while the target is up; the next target,
or the same point shown again, starts a new one. `ring_shrink` has no stop
condition.

`target_style` in the CALIBRATION, VALIDATION and DRIFT_CORRECTION events
names the motion and its settings.

**One target, one picture.** A target keeps its picture and its pulse while
it is up, unless the experimenter asks for another picture (N). The next point, or a point shown again (BACKSPACE, or the Host PC
repeating one), is a new target with the next picture. A random order is a
shuffled deck dealt without replacement and reshuffled when it runs out,
never the same picture twice in a row (unless the set has one). It comes from
the session seed's own `calibration_target` stream, so it neither moves nor
is moved by the trial order, and the CALIBRATION event records every target
shown: `targets_shown` (ordinal, position, picture, time) beside
`target_style`.

**What it applies to.** Every calibration of the EyeLink, the TRACKPixx3
and the mouse stand-in, recalibrations included; and alhazen's own
validation and drift correction (V and D) on every tracker, which draw it
through the same presenter (see [Validation and drift
correction](#validation-and-drift-correction)). Where targets go, how a target is accepted (keys, `calibration_advance`),
how gaze is sampled and fitted, the beeps and the validation limits do not
change.

**The mouse stand-in** (`mouse_sim`, user decision 2026-10-15, round 5) has
no model to fit — the cursor is the gaze — but its calibration is walked as
the TRACKPixx3's is: the guide's wait (SPACE starts, P or ESC goes back to
the pause menu), then the rig's target at each point of `calibration_type`
(HV5, HV9 or HV13, the TRACKPixx3's positions over `calibration_area`),
accepted with SPACE or by itself in `auto`, BACKSPACE back one target. It
uses the same presenter and picture deck (the same session seed stream), so
with the same settings, keys and seed it draws frame for frame what the
TRACKPixx3's walk draws; the live monitor gets the same stages
(`calibration guide`, `calibrating: target i of n`), and the CALIBRATION
event records `target_style` and `targets_shown`. Its result is *result
unknown* with the note that nothing was fitted, and the validation that
follows carries on the same deck. A rehearsal rig can therefore set the
lab rig's `calibration_target` and show the subject's screen the lab would.
The stand-in that `--mouse` (or *Mouse as gaze*) puts in place of a real
tracker is built with the defaults, as before, so it draws the standard
target, and the calibration-target flags are still refused with it.

**Checked before anyone is in the chair.** A name that is not a shipped
picture, `images` with no names, a `pulse`, `ring_shrink` or `ring_knock`
block under another motion, a picture size, pulse or ring out of bounds, or the setting on a tracker that draws no target
(`scripted`) is refused when the rig loads. A target whose largest size
would be cut off by the screen edge at the outermost point, or a picture
whose file is missing or changed, refuses the session when the tracker is
configured, and `alhazen check-rig` reports it.

**Changing Motion in the rig editor.** In the Workspace's rig editor,
changing Motion in the Fields view takes the options of the motions not
chosen out of what will be saved, and a line beside Motion names them.
They stay with the open dialog: choose their motion again before saving
and they are back as they were. The Text view is saved as written, so a
block left there under another motion is refused with the message above.

**Calibration presets.** Choose a preset in the Workspace's Rig section or
add `--calibration-preset amber-dot` to an experiment's run, test or training
command. **Use rig default** uses `eyetracker.calibration_target` from the rig.
Each preset supplies the complete target appearance and motion for that session.
The run snapshot records the resolved settings. Alhazen ships a small menu of
presets by default. To supply your own menu, create `configs/calibration.yaml`
in the experiment root.

```yaml
presets:
  amber-dot:
    label: Amber dot
    target:
      dot_size_px: 42
      dot_color: "#ffb000"
  pulsing-cyan:
    label: Pulsating cyan dot
    target:
      dot_size_px: 30
      dot_color: "#00ffff"
      motion: pulse
      pulse: {rate_hz: 1.0, min_scale: 1.0, max_scale: 1.4}
  familiar-picture:
    label: Familiar picture
    target:
      appearance: images
      images: [monkey_1]
      image_size_dva: 2.5
```

A dot's `dot_size_px` is its diameter before pulse scaling (and what a
ring's scales multiply) and defaults to 24 px. Quote the six-digit RGB value for `dot_color` so YAML reads it as text.
The default is black. Presets can also use the picture settings shown above.
The existing `--calibration-target`, `--calibration-images` and
`--calibration-motion` CLI options remain available as direct overrides.
Use them separately from `--calibration-preset`.

## Instruction screens

Every message the session puts on the subject display — the instructions
before the first trial, `stage: 2` on a curriculum change — is drawn the
same way (a calibration, validation or drift correction puts up none: it
shows nothing but its targets, see [The calibration guide](#the-calibration-guide)): monospace text in pale green on a near-black
panel with a green outline, sized to what it says. It looks like a terminal
on purpose, and the three panel colours alone say what kind of screen is up:

| Colour | Screen |
|---|---|
| green (`display.palette.TERMINAL_GREEN`) | a message: instructions, stage changes — and the one-line notices too, `REWARD FAILURE — check the pump` included, since a message box is a message box whatever it says |
| orange (`session.pause.PAUSE_COLOR`) | the pause menu |
| red (`session.pause.FAULT_COLOR`) | the pause menu when nobody asked for the pause — the one a reward failure opens |

A message's text is treated as prose: hard-wrapped lines inside a paragraph
are joined and re-wrapped at the box's own width, a blank line starts a new
paragraph, and an indented line or a list item (`- `, `* `, `1. `) keeps its
line break. So an `instructions.md` wrapped at 80 columns reads as paragraphs
rather than as lines broken twice; to keep a table or a key list laid out,
indent its rows, or separate lines with a blank line. A caller whose every line break matters
can pass `show_message(text, reflow=False)`.
`alhazen.display.reflow` is the same rule as a function, for checking what a
text will look like without a display.

A simulated display records every panel it is asked to draw — the message
box in `FakeDisplay.messages` (the text) and `FakeDisplay.message_calls` (the
text and its `reflow` flag, as given), the pause menu in `FakeDisplay.menus`
as `(title, body)` — which is how the tests assert what a subject would have
seen.
