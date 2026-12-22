# Live monitor

To add experiment repositories, edit parameters, choose rigs, and launch
previews or recordings from a web app, use `alhazen dashboard`: see the
[experiment workspace](workspace.md). This page describes the separate live
monitor for a running session. During a run started from the workspace, the
workspace embeds this page in its **Live monitor** tab (see
[Live monitor](workspace.md#live-monitor)); from a terminal, `python run.py`
opens it in its own browser tab as before.

## The old names, and 2.0

Until 1.8 this page and its code were "the dashboard". That word now means the
experiment workspace only, and in 1.9 the live monitor's names changed with
it. The old spellings kept working through 1.9 and 1.10, with a
`DeprecationWarning` naming the replacement, and **2.0 removed them**
([versioning](versioning.md) §4). Code or a rig file still using one now
fails: a rig file's `dashboard:` section and a task's `dashboard = ...` are
refused with a message naming the new name; the rest fail as any unknown
import, attribute, keyword or flag does. Use the right-hand column:

| Before 1.9 | Since 1.9 |
| --- | --- |
| `alhazen.dashboard` (and `.spec`) | `alhazen.live_monitor` |
| `DashboardSpec`, `DashboardPanel`, `DashboardConfig` | `LiveMonitorSpec`, `LiveMonitorPanel`, `LiveMonitorConfig` |
| `Task.dashboard = DashboardSpec(...)` | `Task.live_monitor = LiveMonitorSpec(...)` |
| rig file `dashboard:` section | `live_monitor:` |
| `--dashboard`, `--no-dashboard`, `--no-dashboard-browser` | `--live-monitor`, `--no-live-monitor`, `--no-live-monitor-browser` |
| `build_session(dashboard=, open_dashboard=)`, the same on `build_mode_session` | `build_session(live_monitor=, open_live_monitor=)` |
| console line `dashboard: http://…` | `live monitor: http://…` |

The two saved files kept their old names through 1.x, because run-directory
file names are an on-disk contract that changes only in a MAJOR version
(§3 of the same page). 2.0 renamed them:

| Up to 1.10 | Since 2.0 |
| --- | --- |
| `figures/dashboard.html` | `figures/live_monitor.html` |
| `figures/dashboard_state.json` | `figures/live_monitor_state.json` |

A run recorded before 2.0 keeps the old names; nothing is renamed on disk. A
script that opens the saved state of runs from both sides of the upgrade
looks for `live_monitor_state.json` first and `dashboard_state.json` second
([data on disk](data.md) §6).

Alhazen can open a local live monitor in the browser before PsychoPy takes focus. The
live monitor receives a new immutable snapshot after every recorded trial; no
HTTP, serialization or plotting runs in the display frame loop.

Enable it in the rig configuration:

```yaml
live_monitor:
  enabled: true
  auto_open: true
  port: 0                 # ask the OS for an unused loopback port
  max_rows: 1000          # trials/events per update; totals travel alongside
  gaze_traces: true       # the Trial view's gaze traces, as the session starts
  camera: true            # the eye camera image, as the session starts
```

`max_rows` is why publishing stays cheap in a long session. Each update
serialises what it sends, so sending the whole history after every trial makes
the cost grow with the square of the session's length — real time spent
between trials, with a subject waiting. Only the most recent `max_rows` trials
and events travel as a record echo; `n_trials` and `n_events` carry the
totals. The state saved to `figures/` at teardown is always complete.

The **plots are never truncated by it.** Each panel arrives with its data
already computed over the whole session, so a cumulative curve does not begin
partway up in trial 4000 of a long run.

The server binds only to `127.0.0.1`, uses a random per-session token, and
loads no internet resources. The page takes the token out of the address bar
as soon as it has read it (it keeps it for its own requests, and a reload of
the tab still works). The server refuses a malformed request with a 400
rather than guessing: a query parameter that is not an integer or is given
twice, a request id that is not a string of 1 to 64 characters, or a body
whose length is negative (larger than 4 KiB gets a 413). `--live-monitor` and `--no-live-monitor` override the
rig for one run, and `--gaze-traces`/`--no-gaze-traces` and
`--eye-camera`/`--no-eye-camera` how its two switchable streams start
(see [Switching streams off](#switching-streams-off)). `--no-live-monitor-browser` starts the server without launching
the default browser; the URL is written to the session log.

## Session controls

The sidebar's **Session** buttons command the running task directly, so the
operator never has to click into the PsychoPy window: **Pause** (P),
**Resume** (Space), **Calibrate** (C), **Validate** (V), **Drift correct** (D),
**Reward** (R), **Skip trial** (Esc), **Quit** (Ctrl-C during a trial, Q while
paused), and, when a curriculum runs, **Promote**, **Demote** and **Hold
stage** (], [, H). Each button shows the key it stands for at the rig. The
same buttons are drawn into every element of the page marked
`data-controls-host` (a view can put a set under itself).

What a button does depends on what the session is doing:

| Status | Buttons that act |
| --- | --- |
| waiting (the instructions screen) | Resume (= Space: start), Quit (cancel) |
| waiting (the calibration request before trial 1) | Calibrate (= Enter/C), Reuse calibration (= R), Validate (= V) and Accept calibration (= A) when the request offers them, Quit |
| running (a trial or the gap between trials) | Pause, Skip trial, Reward, Quit, stage keys |
| paused | Resume, Calibrate, Validate, Drift correct, Reward, Quit, stage keys |
| calibrating (a procedure's walk) | Resume (= Space: start at the guide, accept the target), Back (= Backspace), Pause (stop the walk) |
| starting, ended | none |

A screen that blocks the session (the instructions, the calibration request,
a procedure's walk) says beforehand what it answers to
(`OperatorCommands.offer`), so the page enables exactly those buttons, and
reads the page's commands between its own key reads, one per read, as a key.
**Reuse calibration**, **Accept calibration** and **Back** are listed only
while a screen offers them.

The three eye-tracker procedures (**Calibrate**, **Validate**, **Drift
correct**) work only while the task is paused, on every rig (it is not a rig
setting): a procedure takes the subject's screen over, so the operator pauses
first and then chooses one. During a trial they are off, with the reason
"Calibrate works only while the task is paused; pause it first", and the
server refuses them with a 409 and the same reason.

The rig keyboard follows the same rule, judged by the same table
(`live_monitor/controls.py`; `KEYBOARD_COMMAND_NAMES` names each key's
command in it): C pressed during a trial no longer pauses and calibrates in
one press. The trial goes on; the refusal is logged ("calibrate key during a
trial refused: …"), written to `events.csv` as an `OPERATOR_COMMAND` with
`source: keyboard`, `result: refused`, `request_id: keyboard-<n>` and the
same note, and listed under the page's buttons as *Calibrate (key at the
rig)*. It is not drawn on the rig's screen: during a trial that is the
subject's screen. V and D have no binding during a trial at all (they are
pause-menu rows, read only while paused), so no in-trial key can start a
validation or a drift correction. On the pause menu C, V and D run their
procedures as before.

A button the session will not act on is shown dimmed with its reason (on
hover, and in a line under the buttons when it is clicked; it keeps its dimmed
look under the pointer, pressed, tapped and clicked, and keeps the focus when
the buttons are redrawn): a rig with no eye
tracker says so under Calibrate, a run with nobody at the keyboard (an
unattended run resumes every pause at once) under Pause. **Quit** asks first,
in the page.

**One path for every command.** A click is not a synthetic keystroke and
needs no window focus. The server (`live_monitor/controls.py`) passes a
command only in a status that allows it and only if the session listed it as
available, and stamps it with that status; anything else is refused with a 409
and the reason. During a trial the command reaches the engine through the
same command source the keyboard feeds (`core.commands.MergedCommands`), so a
Pause clicked in the page and P pressed at the rig end the trial through the
same code and leave the same `PAUSED` event. While paused, the pause menu
takes it, exactly as it takes Space, C, V, D, R and Q from the keyboard,
which stay live, so closing the browser cannot strand a session. The
procedures and a manual reward leave the run paused; resuming is always an
explicit action.

**Acknowledged by the task.** Every command the session takes off the queue
is acknowledged once: **applied**, **refused** (the session cannot act on it),
**failed** (it tried: a reward the pump refused) or **discarded** (it arrived
when it no longer applied). The acknowledgement is written to `events.csv` as
an `OPERATOR_COMMAND` event (`name`, `request_id`, `source: live_monitor`,
`result`, `note`), published as `commands` (the newest 20) in every state
snapshot, and sent at once on its own channel, so a Reward clicked mid-trial
reads "applied" without waiting for the trial to end. The page shows a
clicked button as sent until its acknowledgement arrives, and lists the
newest acknowledgements under the buttons.

**The rig's keys and a fault's pause leave the same trail.** Every command
key the session reads at the rig is recorded as an `OPERATOR_COMMAND` too,
with `source: keyboard` and a `request_id` of the session's own
(`keyboard-<n>`), on a session with or without a live monitor:

| Where | Keys recorded | `result` |
| --- | --- | --- |
| During a trial | P, ESC (skip), R, Ctrl+C (quit), the stage keys | `applied`; `refused` for C (above) and for a stage key with no curriculum; `discarded` for a key read on the same frame as one that ended the trial |
| On the pause menu | SPACE, C, V, D, R, the stage keys, Q/ESC once confirmed | what the row did: `applied`, `refused` or `failed`, with the same note a click on that row gets |

A pause nobody asked for, opened by a fault (a reward failure, a latched
reward line, a run of tracker dropouts or of failed trials), is recorded as
`name: pause`, `source: fault`, `request_id: fault-<n>`, with the fault's
heading as the `note`. With a live monitor both kinds are listed under the
page's buttons, as *(key at the rig)* and *(fault)*.

These events carry `timing: software_record`: their `t` is the session
clock when the session recorded the command (the frame a trial's key was
read on; for a pause-menu row, once the row had been acted on). It is not
when the key went down, which alhazen does not measure for command keys. A
manual reward's own event (`REWARD`, `REWARD_FAILED`, `REWARD_CANCELLED`)
remains the record of what the valve did. Not recorded as `OPERATOR_COMMAND`:
the keys of the instructions screen and of the calibration request before
trial 1 (`CALIBRATION_CHOICE` and `QUIT_CONFIRMATION` record those answers),
the keys inside an eye-tracker procedure's walk, a quit key that was not
confirmed (`QUIT_CONFIRMATION`), and a pause that resumed with nobody there.
A run recorded before this has `OPERATOR_COMMAND` events for the page's
commands and a refused C only.

**Stale commands are discarded, and say so.** A command is acted on only in
the status it was accepted in. A Resume accepted a moment before the keyboard
resumed never fires in the next trial; a Reward or Pause queued as a trial
ended is discarded when the pause begins; a click accepted while a procedure
ran is discarded when it ends. Each is acknowledged as discarded with the
reason, rather than vanishing.

**Focus.** Clicking a browser on the presentation computer moves keyboard
focus away from the PsychoPy window, as a Resume clicked in the browser always
did. Commands need no focus, but a task whose subject answers with the
keyboard reads those keys from the PsychoPy window: on such a rig, open the
live monitor on a second computer (the experiment workspace's Live monitor
tab, or the URL from the session log) or press P/Space at the rig.

While a calibration, validation or drift correction runs, the status reads
**calibrating**. **Resume** is the walk's SPACE (it starts the walk from the
guide and accepts the target on screen; in auto advance it takes the fixation
window as it stands), **Back** its BACKSPACE, and **Pause** stops the walk: the
previous calibration (or gaze model) is kept and the session goes back to the
menu the procedure was started from (the pause menu, or the calibration
request before trial 1). Where the walk offers them, **Skip target** (S)
leaves the target unaccepted and unpaid and **New picture** (N) puts another
picture on a picture target; both sit with **Reward**
([what they do](eye-tracker.md#the-walks-keys-skip-and-a-new-picture)).
The rig's keys still work alongside. They are the
same on a TRACKPixx3, an EyeLink and the mouse stand-in. The camera has no
buttons among them: an EyeLink's eye image and thresholds are in the Camera
setup panel ([camera_setup.md](camera_setup.md)). See
[eye-tracker.md](eye-tracker.md#calibrating-an-eyelink).

**Quitting asks twice.** At the rig, ESC (or Q) on the pause menu, ESC at the
instructions screen and ESC or Q at the calibration request put up *QUIT THE
SESSION?* on the subject's screen: a second ESC quits, any other key goes back
(keys inside the first 0.3 s are dropped, so a held or double-pressed ESC
cannot answer it). The page says the question is up. The answer is a
`QUIT_CONFIRMATION` event (`where`, `quit`, `key`). **Quit** on the page asks
in the page and is not asked again at the rig. Ctrl-C during a trial still
quits at once. An unattended run (simulate, `--auto`) has no quit key and is
never asked.

### The procedure guide

The subject's screen shows nothing but the targets during a procedure, so
what used to be written on it is on the live monitor instead, as a panel at
the top of the page (above the Trial view and the plots, so a one-screen rig
and the dashboard's Live monitor tab show it without scrolling):

- the heading: **Calibration**, **Validation** or **Drift correction**;
- the instruction, the largest text on the page, with the keys drawn as
  keys: *Press Space to start, P or Esc to go back to the pause menu* while a
  TRACKPixx3 waits at its guide, *Press Space when the subject is looking at the
  target* while a target is up in manual mode (*Keep the subject looking at
  the target; it moves on by itself* in auto mode), *Accepting the fit* after
  an EyeLink's last target, and *Camera image: …* while its camera image is
  open;
- the tracker's status line: on a TRACKPixx3 the eyes the camera sees
  (`eyes: left only`), in the critical colour when it sees none;
- the step: *Target 2 of 5*, with one mark per target (taken, up now, still
  to come);
- after a failure or a stop: the heading says so (*Calibration failed*,
  *Validation stopped*), what went wrong (the result's own note — *The device
  reports NO calibration after the walk*), and what to check (the note's own
  "check …" clause when it has one, otherwise the usual next step: calibrate
  again with C, validate again with V, drift-correct again with D).

The panel appears when the procedure starts and goes when it succeeds. A
procedure that failed or was stopped keeps it — so the operator has seen the
failure — until the session resumes (a resume from the pause, or the next
trial starting, which covers the calibration request before trial 1) or the
next procedure starts. While it is up, the line under the Session buttons
stays empty rather than repeat it small; the status line it carried before
(`validating: target 3 of 5`) is still published as the state's `message`.
The full guide (eye, layout, advance mode, keys) is in the session log.

The panel is drawn from a structured field of the state, never from the
status text. `state["procedure"]` is `null` when there is no procedure to
show, and the saved copy in `figures/` never carries one; otherwise:

| key | value |
|---|---|
| `kind` | `calibration`, `validation` or `drift_correction` |
| `heading` | `Calibration`, `Validation` or `Drift correction` |
| `stage` | the tracker's own word for where it is (`calibration guide`, `calibrating`, `camera image`, `validating`, `drift correcting`, `calibration failed`, `starting`, or a tracker's own) |
| `instruction` | what the operator does now; empty once the procedure has ended |
| `status_line`, `status_alert` | the tracker's status (the eye line) or null; `status_alert` true when it says something is wrong |
| `step`, `n` | the target up now and how many there are, or null |
| `outcome` | `running`, `failed` or `aborted` (a procedure that succeeds is not published: the field goes back to null) |
| `failure`, `check` | what went wrong and what to check, once `outcome` is not `running` |
| `t` | session clock of the last change |

It is built by `session/procedure_guide.py` from the `(stage, detail)`
progress reports the trackers already make and from each procedure's result
(`CalibrationResult`, `ValidationResult`, `DriftResult`); a stage it does not
know is shown with its detail as the instruction. `EyeTrackerMonitor`
(session/eyetracker.py) holds it, publishes a new target at once whatever the
progress throttle, publishes the end of every procedure itself (not every
caller publishes after one), and drops a kept failure on
`dismiss_procedure()`, which the runner calls on a resume and when a trial
starts.

## The plots

Every quantity gets the mark that answers the question being asked of it. A
session total is a number and is shown as a number; what deserves a plot is
its *shape over trials* — some trials pay more than others, and a curve that
goes flat at trial 260 says the subject stopped working, which no total can.

```mermaid
flowchart LR
  R["DataRecorder<br/>trials + events"] --> S["live_monitor_state()"]
  P["LiveMonitorSpec<br/>resolved_panels"] --> S
  S -->|"per panel, whole session"| C["panels.panel_payload()<br/>counts · bins · means<br/>s.e.m. · Wilson CI · cumulative"]
  C -->|"thinned to &le; 180 points"| N["presentation.present()<br/>sentence case · ° · minus sign<br/>display twins"]
  N --> W["one JSON snapshot"]
  S -->|"last max_rows rows"| W
  W --> Q(["queue (1 slot)"])
  Q --> H["child process<br/>HTTP + long poll"]
  H --> B["browser: live_monitor.js<br/>scales · axes · marks · hover"]
  B -->|"Export figure"| X["SVG 89 / 183 mm<br/>PNG 600 dpi"]
  W --> F["figures/live_monitor.html<br/>figures/live_monitor_state.json"]
```

The split matters: **the browser draws, it does not analyse.** Every count,
bin edge, mean, error bar and running proportion is computed in
`alhazen.live_monitor.panels`, in Python, where it is unit-tested. A running
accuracy that divides by the wrong denominator looks entirely plausible in a
browser, and the page's JavaScript is tested (`tests/js/`) only for how it
draws, never for what it computes.

What the reader sees is decided once, after the numbers. `presentation.present()`
rewrites every payload in a journal figure's conventions: labels in sentence
case, column and outcome names as words (`FIX_BREAK` is "Fix break",
`saccade_latency_ms` is "Saccade latency (ms)"), abbreviations in their own
case ("RT", "IQR", "s.e.m."), degrees of visual angle as "°", and a true minus
sign. Prose (axis titles, notes, stat labels) is rewritten in place. Data
values (a level, an outcome, a response key) keep their record form, because
code that maps a panel back to its trials compares them with the record. Each
gains a display twin beside it, and the page draws the twin:

| raw, unchanged | display twin |
| --- | --- |
| `items[].label` | `items[].display_label` |
| `series[].name` | `series[].display_name` |
| `groups[].label` | `groups[].display_label` |
| `groups[].series` | `groups[].display_series` |
| `band.name` | `band.display_name` |
| `maps[].name` | `maps[].display_name` |
| `color_label` | `display_color_label` |

A live monitor saved before the twins existed still draws, from the raw values.

### Reading them

The trial view comes first. The panels below it add columns as the window
widens rather than stretching the plots. Each plot fills the space left in
its card after the stats, legend, note and footer. Notes show one line;
select the note to read it in full. Warnings are flagged even while the note
is closed. Table and export controls share the footer where they fit.

Empty cards are compact and grouped below the charts, without reserving plot
space. During a live session, a chart joins the end of the populated group
when its first data arrives, leaving the existing charts in place. Saved
sessions use the configured order within each group.

### Groups

Panels are filed into groups, listed in the sidebar with a count each, and
selecting one shows only that group. The default groups follow from the kind:
**Session** (performance, reward, outcomes), **Behavior** (responses,
reaction times, series, single numbers), **Gaze** (landings, eye traces and
saccade vectors) and **Conditions** (anything grouped by a factor). Set `section=` on
a panel to file it under a name of your own — a task's pupillometry panels
under "Pupillometry", say — and it appears in the sidebar beside the rest.
The choice is remembered in the browser.

The drawing conventions are fixed across every panel, so a plot means the same
thing wherever it appears.

- **Axes carry units.** They are read off the column name's suffix — `rt_ms`
  is milliseconds, `endpoint_x_dva` is degrees of visual angle — which is the
  convention a trial record already follows. Set `unit=` on the panel for a
  column named some other way.
- **Error bars are defined on the panel.** A `grouped_mean` whisker is the
  standard error of the mean — or, when the column is 0/1 and the mean a
  proportion, a 95% Wilson interval — and a `grouped_rate` whisker a 95%
  Wilson interval, and the legend says which: a journal will not print an
  error bar the figure does not define. The number of trials behind each bar
  is printed under it, as *n* = 12. A group with a single measured trial gets
  no whisker: no spread was measured, and a zero-length bar would imply
  certainty. (A single 0/1 trial still gets its Wilson interval, a wide one.)
- **The shaded band on `performance` is a 95% Wilson interval**, not the
  textbook normal one — which is badly wrong on the handful of trials where an
  experimenter is most tempted to read it, and can run past 0 or 1.
- **A proportion axis is pinned to 0–1.** Auto-scaling accuracy to 0.62–0.68
  turns noise into a dramatic-looking climb.
- **A histogram's axis is clipped to a robust window** (three interquartile
  ranges past the quartiles) and says how many trials fell outside it. One
  four-second trial must not squeeze sixty real ones into a single bar; the
  outliers are excluded from the drawn bins, never from `n` or the median.
  Bins include their left edge and exclude their right edge, except that
  the final bin includes both edges, as the frame-interval histogram does.
- **Reward is measured in valve-open time**, not millilitres: volume per pulse
  is a property of the pump's calibration, which alhazen does not know. Open
  time is exactly proportional to it. If any delivery reached the record
  without its pulse train, the panel counts deliveries instead and says so
  rather than inventing a volume.
- **Landings are drawn at equal aspect** — a degree right is the same length on
  screen as a degree up — with the screen centre marked.
- **Every panel has a table view.** Whatever a hover readout shows is also
  reachable as text, under the plot.
- **Spines and outward ticks, no gridlines, and every axis ends on a labelled
  tick.** The reading conventions of a printed figure: the ink inside a plot
  is the data, and an axis that stops at an unlabelled value leaves the reader
  guessing what its end is worth. Values a tick does not carry are on a direct
  label, in the hover readout, or in the table.
- **Panels carry their title and no letter.** They used to be lettered
  a, b, c in the order shown, the way a figure plate letters them; the owner
  asked for the letters to go (2026-10-06).
- **A mean marker appears only where a mean is a position.** With more than
  one target on screen, the mean landing falls between the clusters — where
  nothing landed — so the landing panel omits it.

Long series are thinned to at most 180 points before they are sent: more
points than a panel has pixels cost serialisation time and tell the reader
nothing. Thinning always keeps the first and the last point.

## Task-specific plots

Every task gets performance, reward, outcome, reaction-time, response and
saccade-landing panels. Panels tolerate missing fields and say what is
missing — "No rt_ms recorded yet" — so the same defaults work for tasks
without hand responses or gaze.

Add experiment-specific panels declaratively:

```python
from alhazen import LiveMonitorPanel, LiveMonitorSpec, Task


class MibTask(Task):
    live_monitor = LiveMonitorSpec(
        panels=(
            LiveMonitorPanel(
                kind="grouped_mean",
                title="MIB by coherence",
                value="mib_signed_dva",
                group="coherence",
                completed_only=True,
            ),
            LiveMonitorPanel(
                kind="stat",
                title="Median saccade latency",
                value="saccade_rt_ms",
                agg="median",
                completed_only=True,
            ),
        )
    )
```

Set `include_defaults=False` to replace rather than extend the standard
layout.

### The kinds

| kind | answers | drawn as |
| --- | --- | --- |
| `performance` | is the subject working? | running proportion over trials, with a 95% band and a moving window |
| `rewards` | how much has it earned, and is that still accruing? | cumulative step curve, failed deliveries marked |
| `outcomes` | how do attempts end? | horizontal bars, count and share |
| `responses` | which key is being pressed? | horizontal bars |
| `histogram` | what does one measurement's distribution look like? | binned columns with the median marked |
| `scatter` | where in space did the response land? | equal-aspect scatter with targets, the mean landing, and any regions the task outlines |
| `vectors` | how far, and which way, did the eye move? | every trial's displacement from one origin, on a polar grid |
| `series` | how does one quantity drift? | per-trial points with a moving mean |
| `grouped_mean` | does it differ across a condition? | group means ± s.e.m. (a 0/1 column: proportions with Wilson intervals), with *n*; several factors side by side, crossed, or one on the axis and one in the colour (an interaction plot) |
| `stat` | one number | the number |

`performance` needs nothing declared: it reads the row's own `success` when
the task scores its outcomes, and falls back to the completion rate when it
does not — labelling the axis with whichever it used, never quietly swapping
one for the other. `rewards` reads the event stream, so it also counts manual
deliveries, mid-trial drops (each once, when its `REWARD_DELIVERED` arrives),
fault rewards (a `REWARD` carrying `fault`, paid on a trial the eye tracker
cut short — see "System faults" in [architecture.md](architecture.md)),
unrewarded completions (`NO_REWARD`) and hardware failures (`REWARD_FAILED`).
A failure marked `"uncertain": true` may have delivered some or all of its
train: the juice panel then shows its total as a lower bound ("≥") beside the
count and commanded amount of the uncertain deliveries, and `session.json`'s
`reward.delivered` carries `lower_bound: true` and an `uncertain` block
(`deliveries`, `pulses`, `open_ms`, `volume_ul`) that is in no total. These
are commanded amounts, not measured intake, and the uncertain amount is not
an upper bound: a valve left open by the fault can pass more than was
commanded.

`scatter` and `vectors` are two questions about the same endpoints. `scatter`
plots them where they landed, with the targets marked, and answers *did it hit
the target*. `vectors` plots each one as a displacement from where the eye
started — every trial collapsed onto a single origin — and answers *how far,
and which way*. Amplitude and direction stay readable in the second even when
the fixation point moves between trials, which is what the origin columns are
for:

```python
LiveMonitorPanel(
    kind="vectors",
    title="Landing relative to fixation",
    x="endpoint_x_dva",
    y="endpoint_y_dva",
    origin_x="fixation_x_dva",   # optional
    origin_y="fixation_y_dva",
    completed_only=True,
)
```

`StimulusResponse` records that origin for you. On the frame gaze leaves the
window it writes `<depart_region>_x_dva`/`_y_dva` — the last sample verifiably
*inside* it, which is where the eye actually was, not where the fixation point
was drawn. A trial whose origin was never verified (gaze lost throughout) is
left out of the panel rather than measured from an invented one.

If no such column exists at all, the origin falls back to the screen centre —
where this framework's fixation point sits — and the panel says so under the
plot rather than assuming it silently. Point `origin_x`/`origin_y` at the
target columns instead and the same panel becomes an endpoint-error plot.

A landing is often judged against regions rather than a point, such as the
inducers of an averaging display. Name a record column in `shapes` and the
scatter outlines them:

```python
LiveMonitorPanel(
    kind="scatter",
    title="Landings by separation",
    x="landing_x_dva",
    y="landing_y_dva",
    color_by="separation",
    shapes="inducer_shapes_dva",
)
```

Each trial's value is a list of shapes, or that list as JSON text, in the
panel's own x/y units: `{"kind": "circle", "x": cx, "y": cy, "r": radius}` or
`{"kind": "rect", "x": cx, "y": cy, "width": w, "height": h}`. A rect is its
centre and size, axis-aligned. A shape many trials carry is drawn once, as an
outline under the points, in the colour of the one `color_by` level that
showed it; a shape several levels share belongs to none of them and is drawn
in grey. Shapes count toward the axis range and are never thinned with the
points. Past 64 distinct outlines the panel draws the first 64 and says how
many it left out. A malformed shape raises an error naming the trial and the
column, rather than the panel drawing less than the task described. `shapes`
on any kind other than `scatter` is refused when the panel is declared.

Bin edges, group ordering and error bars are chosen for you. Numeric group
labels sort as numbers — the string order `"0.2" < "0.4" < "10"` is wrong
exactly when a level reaches double digits.

## Conditions

The panels know what the experiment varies. The session runner collects the
condition factors from the conditions the paradigm actually served — not from
a declaration, so they cannot drift — and they reach the live monitor on their
own:

- **the spatial panels are coloured by the first factor**, so a landing cloud
  separates by condition at a glance;
- **each factor earns two panels**: `Accuracy by <factor>` and
  `Landing error by <factor>`.

A task that defines panels of its own in the **Conditions** group replaces the
second of these: `Accuracy by <factor>` and `Landing error by <factor>` are
not added, because the task has said which comparison it is run for (a bias
against contrast, say) and the generic pair would only stand beside it. The
spatial panels are still coloured by the first factor.

Nothing has to be declared for that to happen. To colour by a different
column, set `color_by` on the panel; to group by more, declare a
`grouped_mean` or `grouped_rate` panel of your own.

```python
LiveMonitorPanel(
    kind="scatter",
    title="Landings by coherence",
    x="endpoint_x_dva",
    y="endpoint_y_dva",
    color_by="coherence",
)
```

The categorical colours are **Okabe-Ito**, the colour-vision-deficiency-safe
set scientific figures have used for two decades. The same three hexes serve
the light and dark themes and clear every gate in both under the harder
all-pairs test that a scatter plot needs.

Colour follows the *kind* of factor, not the taste of the panel. Numeric
levels are ordered — 0.05 really is less than 0.4 — so they take one hue from
light to dark and the reader sees the order in the colour. Named levels
("left", "right") have no order to show, so they take separate hues. Both
palettes are validated against the surface they are drawn on, which is what
caps how many levels can be told apart: five ordered, three named. Beyond
that the tail folds into one grey series and the panel says how many levels
went into it — a sixth colour would be one nobody could distinguish, and an
indistinguishable legend entry is worse than an honest "other".

The first **two** factors get automatic panels. Every factor adds two, and a
live monitor nobody can take in at a glance has stopped being monitoring; declare
the rest explicitly when you want them.

The landing panel groups `endpoint_error_dva` — how far the response fell from
the target it was given, which `LandingSample` and `LandingCheck` record —
rather than the endpoint's coordinate. A task with left and right targets
averages its endpoint x to roughly zero, and a panel reporting that would be
reporting perfect aim.

Grouped panels draw as dots with whiskers by default, or as bars with
`style="bars"`. Bars grow from zero, so they suit a proportion or a distance;
a signed mean has no meaningful baseline to grow from, which is why the
default is a dot. `grouped_rate` is bars unless you say otherwise, and its
interval is Wilson's — asymmetric near 0 and 1, which is exactly where a level
with a handful of trials puts it.

A `grouped_mean` panel can take several factors. Side by side
(`group=("alignment", "separation")`), each factor is averaged on its own over
every trial, one colour per factor. Those are marginal means, and the panel
says so under the plot, because bars for several factors on one axis look like
the cells of a design. With `cross=True` it draws one bar per combination of
levels instead ("near / static"), each over the trials that had exactly that
combination and with its own *n*; a trial missing any of the factors sits in no
cell. `cross=True` on a panel with fewer than two factors, or on any other
kind, is refused when the panel is declared.

Neither of those shows an **interaction** — whether one factor's effect
changes with the other's — and that is often the claim an experiment makes.
For that, put one factor on the axis and the other in the colour:

```python
LiveMonitorPanel(
    kind="grouped_mean",
    title="P(occluder): alignment × separation",
    value="occluder_landing",
    group="separation",       # the x axis: near, far
    series="alignment",       # one coloured mark per level, at each x
    where={"stimulus": "bars"},
    completed_only=True,
)
```

Each level of `group` is one position on the axis; at each, one mark per
level of `series`, dodged a few pixels apart in that level's colour, with its
own *n* (printed under the axis as `n = 12 / 11`, in legend order). With dots
the marks of a series are joined across the axis, so an interaction reads as
two lines that are not parallel; bars are not joined. The legend is titled
with the series factor. `series` takes exactly one `group` column and is
refused on any other kind, with several group columns, or naming the group
column itself.

**A 0/1 column is a proportion.** When every value a `grouped_mean` panel
reads is 0 or 1 — a hit per trial — its mean is a proportion, and the panel
draws it as one: the whisker is a 95% Wilson interval (the standard error of
a proportion is zero at 0 of 7 and at 7 of 7, which is certainty about
nothing) and the axis is pinned to 0–1. The legend says "95% CI (Wilson)"
instead of "Mean ± s.e.m.".

## Panel filters

Two filters apply to any panel:

- `completed_only=True` — the panel reads only trials that completed. It uses
  the row's own `completed` column, which the engine stamps from the outcome,
  so an experiment's own incomplete outcome (a broken fixation) is excluded
  whatever it is called.
- `rolling_window=N` — the panel reads only the most recent N trials, and says
  so under the plot. Useful live: a running reaction-time histogram over the
  last 50 trials shows a subject tiring, where the same histogram over the
  whole session does not.

```python
LiveMonitorPanel(
    kind="histogram",
    title="Reaction time (last 50)",
    value="rt_ms",
    completed_only=True,
    rolling_window=50,
)
```

## Colour, contrast and theme

The page follows the reader's OS light/dark setting and carries a toggle that
overrides it. Both themes are chosen, not flipped: the two categorical colours
are validated in each mode for lightness, chroma, contrast against that mode's
surface, and separation under protanopia and deuteranopia. Identity never
rests on colour alone — every chart with more than one series carries a
legend, marks are direct-labelled at their endpoints, and the table view
carries every value in text.

The page is set in the workspace's Rams + Signal theme: the same tokens,
controls, surfaces and borders as the dashboard's Live session, Albert Sans
for text and JetBrains Mono for numbers. The two fonts ship in the package
(`live_monitor/assets/fonts/`, SIL Open Font License) and are served by the
session's own server, and embedded in the saved page, so the monitor looks the
same with no workspace running. The theme is chosen in this order: the
`?theme=light|dark` the dashboard puts on every monitor address it frames or
opens (the monitor is another origin, so storage cannot carry it), a theme
message from the framing dashboard, the choice made on the page itself, and
the system's. The trial picture keeps its light ground and the stimulus its
colours in both themes.

Reward failures are the one status colour on the page. They appear as a red
cross on the reward curve, with "delivery failed" in the legend and the count
in the panel's header — colour, shape and words, because a pump failure is not
something to leave to a hue.

## Live-analysis panels

A task's live analysis (`Task.live_analysis`, architecture §5.5 and
[live-spikes.md](live-spikes.md)) can add panels whose data does not come
from the trial records at all — the
[rf-mapping](https://github.com/sh4r11f/rf-mapping) experiment's
receptive-field maps are the first. They obey the same division of labour:
computed in Python between trials, delivered as finished payloads, appended
after the spec's panels under their own sidebar section.

They introduce one wire form of their own, `heatmap`: one or many cell
matrices on a shared colour scale (small multiples with one colourbar,
because per-map scales would quietly break the comparison), `null` cells
drawn muted as *not measured yet* — never as zero. The scale interpolates
the theme's own ordinal ramp, so it follows light and dark like every other
mark; the theme toggle repaints it. Hover reads out the cell's position,
value and flash count, and the table view lists every cell.

### The heatmap form

A receptive-field map has two axes in the same unit, degrees, and is read by
its shape. Other heatmaps are not like that. mbri's search shows a slice of
its posterior across two different parameters — speed, 4 to 32 dva/s on a log
scale, by dot density, 0.2 to 3 dots/dva² on a log scale — and its reader
needs to read real coordinates off the map. So a heatmap can say, per axis,
how its cells map to real values, and the page then draws real axes for it.
The fields marked *new* are what this adds; each changes nothing when it is
left out.

| field | | meaning |
| --- | --- | --- |
| `maps` | required | `[{name, matrix, centroid?}]`; `matrix[row][col]`, row 0 the **bottom** row; a cell is a finite number or `null` (not measured yet). Every map has the same shape. |
| `x_edges`, `y_edges` | required | the cells' boundaries in real units, strictly increasing: `cols + 1` and `rows + 1` of them |
| `x_scale`, `y_scale` | new; optional, both or neither | `"linear"` or `"log"`. Giving them draws the axes: ticks, tick labels and axis titles |
| `x_unit`, `y_unit` | new; optional | the unit the hover readout writes after a coordinate and the table's column head names (`"dva/s"`, `"°"`) |
| `vmin`, `vmax` | `vmin` new and optional; `vmax` as before | the colour range: `vmin` is the bottom of the colourbar (0 when left out), `vmax` its top. `vmin` needs `vmax` and must be below it |
| `x_label`, `y_label`, `value_label` | optional | the axis titles and the colourbar's caption |
| `flashes` | optional | a count per cell, shown in the hover readout and the table |

**The axes come from the edges and the scale — one mapping, used four
times.** The payload gives the cells' edges in real units and says whether
each axis is linear or logarithmic. From those two facts the page places the
cells, chooses and places the ticks, and writes the cell positions in the
hover readout and in the table. The alternative — the payload sending its own
tick positions and labels — was rejected: the cells would then be placed by
one description and labelled by another, and nothing would keep the two
agreeing. A slice drawn on a 0–1 grid with "4", "8", "16", "32" written under
it reads correctly at the ticks, while its hover and table still say 0.25 and
0.5. With edges and a scale there is no second description to drift.

```mermaid
flowchart LR
  P["payload axis<br/>x_edges + x_scale"] --> A["heatAxis()<br/>linear: v · log: log10 v"]
  A --> C["cells<br/>placed between edges"]
  A --> T["ticks<br/>chosen and placed on the same scale"]
  A --> H["hover readout<br/>cell centre + x_unit"]
  A --> B["table view<br/>cell centre + x_unit"]
```

- **A log axis places everything at `log10` of its value**, so equal ratios
  take equal lengths: 4 to 8 is as long as 16 to 32. Its edges must all be
  positive.
- **A cell's position is its centre on its own scale**: the midpoint of its
  edges on a linear axis, their geometric mean (√(a·b)) on a log one. That is
  where the cell sits on the drawn axis, so the hover and the table give the
  value a reader of the ticks would read there. A payload that evaluates each
  cell at its centre on the same scale (mbri's search does) gets back exactly
  the coordinates it computed.
- **Both ends of an axis are labelled** with their values, because the map's
  extent is data: the axis ends where the cells end, and the reader must not
  have to extrapolate along a log scale to find it. Between the ends, ticks
  sit at round values: on a linear axis steps of 1, 2, 2.5 or 5 times a power
  of ten, as on every other panel; on a log axis the densest of 1–9, 1–2–5,
  1–3 and whole decades (every second or third decade over a wide range) that
  fits the axis's length. A log axis spanning less than about a factor of
  two holds almost no such values, and is nearly straight anyway, so it takes
  the linear steps. A tick whose label would touch its neighbour's is
  dropped; an end label is never dropped.
- **Tick labels carry no unit**; the axis title does, as on every panel.
- **Aspect.** Cells keep the data's aspect ratio when both axes are linear
  and give the same unit (or neither gives one): a degree up is then as long
  as a degree across, as a receptive field needs. Otherwise there is no
  shared length to keep — a decade of speed is not a length of density — and
  each map is drawn square.

**The colour range.** `vmin` and `vmax` set the colourbar's two ends; a
payload that gives no `vmin` keeps today's scale from 0 to `vmax`. Narrowing
the range is how a quantity living in 0.30–0.49 gets the whole ramp. A value
outside the range is drawn in the colour of the end it passed, and is never
clipped in silence:

- the colourbar grows an arrow-head at that end;
- the legend says how many cells fell outside and how far, as in
  *3 cells below the colour range (lowest 0.12)*;
- the hover readout of such a cell says *below the colour range* (or above)
  and which colour it is drawn as; the table always holds the true value.

This applies to every heatmap, with or without `vmin`: before, a negative
value on a scale from 0 was drawn as 0 and the page said nothing.

**Units say what they are.** The hover readout writes `x_unit` after the x
coordinate and `y_unit` after the y coordinate (`11.3 dva/s, 0.775
dots/dva²`), and the table's column heads name them (`Speed (dva/s)`; a unit
the title already ends with is not repeated). An axis with no unit gets a bare
number. The one exception keeps existing pages as they are: a heatmap that
gives *none* of `x_scale`, `y_scale`, `x_unit`, `y_unit` reads out its
coordinates as 2.7 did — followed by "dva" whenever it has an `x_label` —
because the receptive-field maps it was written for are in degrees and rely on
it.

**Existing pages are unchanged.** A heatmap with none of the new fields, and
every value inside its colour range (every receptive-field map, by
construction: rates are never negative and `vmax` is their maximum), draws
exactly what 2.7 drew — the same cells, colours, titles, colourbar, legend,
hover and table, with no axes. `tests/js/heatmap.test.mjs` pins that against
drawings recorded from the 2.7.0 renderer. The only difference an old payload
can show is the out-of-range marking above, and only where cells fell outside
its range.

**Checked before it is sent — and a bad one never stops a session.**
`alhazen.live_monitor.heatmap.check_heatmap` says what a heatmap payload must
be, and refuses one with `SessionError` naming the field: maps of different
shapes or ragged rows, a cell that is not a finite number or `null` (JSON has
no NaN, and one NaN in an update breaks the page's reading of all of it),
edges that are not strictly increasing or are the wrong length for the
matrix, an unknown scale, one scale without the other, a log axis with an
edge at or below 0, a unit that is not text, and a colour range that is
empty, the wrong way round, or a `vmin` without a `vmax`.

`live_monitor_state()` runs that check on every heatmap among the extra
panels. What a failure does depends on who is asking:

- **In a session**, the runner passes `on_invalid_panel`, and a malformed
  heatmap is loud without stopping anything. session.log gets one ERROR
  naming the panel and the problem — once per panel and problem, not on
  every update it stays that way for — and the panel goes out as a red card
  saying *Malformed map:* and the same problem, in the live page and in the
  page saved to `figures/`. The trials go on being recorded. A payload can
  turn malformed through its data alone, in the middle of a recording (a
  flat surface whose colour range is its own minimum and maximum, a NaN), and
  the live monitor is a view of the data, not the data.
- **Called directly** — by a test, or a tool that builds a state itself —
  it raises `SessionError` naming the panel, as for any other malformed
  input.

`check_heatmap` stays strict and public so that an experiment can call it in
its own tests, on the payloads its live analysis builds: a test is where a
payload's mistakes should fail, since a session will only report them.

What mbri sends for its posterior slice — the edges in real units, and four
fields more than before:

```python
{
    "form": "heatmap",
    "maps": [{"name": "posterior mean", "matrix": matrix.tolist()}],  # row 0 = lowest density
    "x_edges": speed_edges,       # 22 edges, 4 ... 32, equal ratios
    "y_edges": density_edges,     # 22 edges, 0.2 ... 3, equal ratios
    "x_scale": "log",
    "y_scale": "log",
    "x_unit": "dva/s",
    "y_unit": "dots/dva²",
    "x_label": "speed (dva/s)",
    "y_label": "dot density (dots/dva²)",
    "value_label": "balanced accuracy",
    "vmin": 0.30,                 # optional: the colour range
    "vmax": 0.49,
}
```

## Eye-tracker panels

A session with a tracker gets an **Eye tracker** group from
`session/eyetracker.py`: the latest calibration's verdict as a `stat` tile
(red when the tracker reports failure), the latest validation as a `scatter`
of targets and measured gaze on a degree grid with the errors in its stats
strip, the latest drift correction as a `stat` tile, and — on a TRACKPixx3 —
the camera image. Like the live-analysis panels they are computed in Python
and delivered finished.

**The Calibration panel shows each calibrated eye.** After a TRACKPixx3
walk the panel's data has `eye_results`, one column per calibrated eye,
left before right, whether the session reads it or not: `eye` (*left eye*,
or *camera's left eye*), `role` (*read by the session* or *not read*),
`measured` (*5 of 5*), `mean` and `worst` fitted error (the worst with its
target), and `pupil` and `reflection`, the share of the walk's eye looks in
which the eye had a pupil, and a pupil with a reflection. The page draws
them as a table under the plot, the two eyes side by side. When the eye the
session does not read fitted better by a clear margin (a mean fitted error
under half the read eye's, with at least as many targets measured) the data
has `eye_note` and the page shows it under the table: which eye, both
errors, and the rig fields that read it (`eyetracker.eye`, and `monocular:
true` to calibrate that eye alone). The note is information; the verdict
does not follow it
([Both eyes after a calibration](eye-tracker.md#both-eyes-after-a-calibration)).

The Camera panel is also where the camera is set up: the image large, every
control in a fixed place beside it, and the procedures' last results under
it. What each control does on each tracker, what a press sends and what is
recorded are in [Camera setup](camera_setup.md). A session that sends no
`setup` in the panel's data (an older one) is drawn as before. `/api/camera`
sends `X-Frame-Format: gray8`, or `rgb8` (three bytes a pixel) when the page
asked with `?format=rgb` and the tracker supplied colour.

The camera is the one panel that is a picture, and it introduces the
`image` wire form: width, height and one grayscale byte per pixel, drawn
straight into a canvas with nearest-neighbour scaling (a blurred-up eye looks
out of focus, and focus is one of the things being checked). It is read only
while the session is paused or a procedure is running, and left out of the
copy saved to `figures/`; the saved panel says so in its place.

On the live page the image **streams**. A state publish carries a session's
worth of JSON and rebuilds every panel, so an image sent that way moved about
once a second. Frames go on their own channel instead. The session sends one
about fifteen times a second while paused (`CAMERA_STREAM_S` in
`session/eyetracker.py`) and on every progress report of a procedure, which
is ten a second through a TRACKPixx3 calibration. Each goes into a one-slot
queue, where a newer frame replaces one the server has not collected. The page
long-polls `/api/camera` for the frame after the last one it received, gets
the raw bytes with the size and time in headers, and redraws only the canvas.
The line under the image gives the frame rate, or says why no frame is
arriving.

**Eye markers travel with their frame.** A tracker that knows where it found
each eye fills `CameraFrame.eyes` (the TRACKPixx3 does), and the page draws a
circle of the expected iris size on each. On the stream they ride in one more
header of the same answer, `X-Frame-Eyes`: JSON, a list of `{eye, x, y,
iris_px}` in the frame's own px. An empty list means no eye was found, and
clears the circles. No header means the tracker cannot say, and the page
draws the picture alone. `eye` is the subject's eye where the tracker knows
it. A TRACKPixx3 whose rig file does not set `eyetracker.camera_left_is`
names the side of the camera image instead, and the panel's data then
carries `eye_names_note`, a sentence the page shows in the legend; the
letters are drawn the same way either way
([Which eye is which on a TRACKPixx3](eye-tracker.md#which-eye-is-which-on-a-trackpixx3)). A frame sent in the state instead (no live page, so
no stream) carries the same list as the panel's `eyes`. The circles are an
SVG laid over the canvas, in the image's px, so they are redrawn with every
frame and never sit on an older one.

**Grey levels travel with their frame too.** A tracker that measures them
fills `CameraFrame.grey` (the TRACKPixx3 does, from the full-resolution
frame it already read: `grey_levels()`), and the Camera panel shows, beside
the black threshold control, one line per frame: *left pupil 12 · iris 70
right pupil 14 · iris 66   image mean 92*. The numbers are grey levels of
the camera image, 0 (black) to 255 (white): the median inside each found
pupil, the median of the ring between the pupil and the iris circle, and
the mean of the whole image. A region with no pixel in the image shows –,
and a frame with no eye says *no eye found* beside the mean. On the stream
they ride in the header `X-Frame-Grey`: JSON, `{mean, eyes: [{eye, pupil,
iris}]}`, the eyes named as the markers are (the line says *camera's left*
when the rig file does not set `eyetracker.camera_left_is`). A frame sent
in the state carries the same object as the panel's `grey`. The panel's
data has `shows_grey` for a tracker that measures them and
`threshold_note`, the line under the levels: what the numbers are, and that
VPixx does not state the scale the pupil threshold is on.

**The illuminator note.** With the IR intensity under 8 on a rig whose
species is not `nhp`, the panel's data has `illuminator_note` and the page
shows it under the IR intensity control: *VPixx: leave the illuminator at 8
and set the brightness with the lens aperture ring.* It is advice: the
setting stays where the operator put it.

**The corneal reflection is marked too.** A tracker that reads where it
found each eye's corneal reflection (the TRACKPixx3, with a pypixxlib that
has the call) sets `CameraFrame.reflections_read` and gives each
`CameraEye` its `reflection_x` and `reflection_y`, in the frame's px and
scaled with the pupil's. Each eye in the list then has `reflection`: `[x,
y]`, or `null` for a pupil with no reflection. The page draws a small
diamond on the reflection, so the glint the tracker took can be seen, and
draws the iris circle dashed for a pupil that has none. The *eyes* tile
reads *both tracked*, *no reflection* (critical) or names what is missing,
and the alert under the image carries the eye line. An eye without the
`reflection` key comes from a tracker that does not read it, and is drawn
as a solid circle alone
([What a TRACKPixx3 calibration measured](eye-tracker.md#what-a-trackpixx3-calibration-measured)).

```mermaid
flowchart LR
  L["pause loop pass /<br/>procedure progress report"] --> M["EyeTrackerMonitor.stream_camera()<br/>at most every 1/15 s"]
  M -->|"tracker.camera_frame()"| F["CameraFrame<br/>8-bit grey + eyes"]
  F --> Q["LiveMonitorController.publish_camera()<br/>one-slot queue"]
  Q --> C["server child: /api/camera<br/>long poll: raw bytes,<br/>X-Frame-Eyes header"]
  C --> P["page: cameraLoop()<br/>redraws the canvas<br/>and the circles only"]
```

**Nothing above the camera's controls changes height.** The *eyes* value in
the strip above the image is one word. Under the image come the tracker's
controls, and only then the panel's alert (`alert` in its data: no eye in the
image) and the line that says whether the image is live. So the − and + of
the iris size stay under the pointer while an eye drops in and out, and the
alert never covers the picture.

```mermaid
flowchart TB
  S["stats strip: read at · eyes · iris size · IR intensity · black threshold<br/>one line, with or without an eye"]
  I["camera image, with the eye circles drawn over it<br/>height fixed by the image's shape"]
  C["Iris size −10 − value + +10, the suggestion and Apply<br/>IR intensity − value +<br/>Black threshold − value + auto"]
  A["alert: NO EYE IN THE CAMERA IMAGE<br/>only while no eye is found"]
  L["live line, key to the circle, note"]
  S --> I --> C --> A --> L
```

**The iris size has more than a − and a +** on a TRACKPixx3. The circle is
the iris the tracker is looking for, and the panel says: *Fit the circle to
the outer edge of the iris, not the pupil.*

- The control steps by 2 px (− and +) and by 10 px (−10 and +10), and its
  number field takes a typed value.
- Under it: *Suggested: N px (12 mm iris, 50 mm lens at 60 cm, as the device
  reports them)*, with an **Apply N px** button. The value comes from the
  lens type and distance the device reports. When the device's pixel density
  gives a size more than 10% away, the line shows both and says so. Nothing
  is sent until the button is pressed.
- A quiet note says when the value the device holds is under 70% or over
  130% of the suggestion.
- With `species: nhp` there is no suggestion and no button: the value is for
  a 12 mm human iris, and the line says so.

Two more lines sit under the controls when they apply: *search limits set:*
with the rectangle of each eye that has one set, and the notice for a rig whose `species` is not
set. The panel's data carries them as `iris_suggestion` (`px`, `text`,
`guidance`, `note`), `search_limits_note` and `species_note`.

**The − and + act on the press, not on the release.** The page rebuilds
every panel on each state the session publishes: about once a second while
paused, and at once after a setting changes. A press whose release came after
a rebuild landed on a button that was no longer on the page, and the browser
then reports no click, so steps went missing under repeated presses. Each
press also steps on from the value just sent rather than the one last
published. `click` is kept for the keyboard, which reports no press.

## A page that keeps still

Every region of the live page has room of its own, set from the window's
size and nothing else. What a region says is drawn inside that room and
scrolls there when it is longer. A region's bounds change when the window is
resized, when the sidebar's group is changed, or when the operator presses a
layout control (the Camera card's **Expand**, a table view opened), and not
because a camera frame arrived, a trial began or ended, a target advanced, a
procedure started, Resume or Pause was pressed, or the session answered a
button.

| Region | Its room |
| --- | --- |
| Procedure guide and calibration routine | In the dashboard frame the idle status stays compact. During a procedure the guide and routine open beside the Trial view when there is room. In a narrower frame they take space above it, so the targets and controls remain visible. Standalone, the guide scrolls inside a band reserved once the tracker advertises procedures. |
| Trial view head and banner | One line each; a long condition or banner is cut with an ellipsis. |
| The picture | A box whose height follows the window's height only. The screen is drawn in it at its own aspect, centred. |
| Under the picture | One room for the strips, the legend and the status line; it scrolls. |
| Operator buttons | Four fixed columns under the picture. Back, Reuse calibration and Accept calibration have a row of their own, kept while none is offered. Quit's confirmation is laid over the buttons. The session's answers scroll in a room of one height. |
| Camera card | See [Camera setup](camera_setup.md). |
| Other cards | A minimum height that a first result does not exceed. A card grows when its table view is opened, and may when a result is longer than that room. |

In the dashboard's frame the picture's height is the workspace's to give, as
before; the rest is the same.

## Trial view

The **Trial** entry in the sidebar (and the top of *All panels*) shows the
screen the subject is looking at, in degrees of visual angle, with the eye's
position over it: the trial's stimuli and gaze windows on a 5° grid, the
current gaze point, and a trail of the last 0.5, 1 or 2 seconds (or the whole
trial; the *Trail* menu, remembered per browser). The trail starts again with
every trial. A frame with no gaze sample (a blink, a lost eye) breaks the
trail and hides the point, and the line under the picture says so. Beside the
picture is the camera box. On TRACKPixx3, green circles with L or R mark the
pupils found in the displayed camera frame: the subject's left and right eye
when the rig file sets `eyetracker.camera_left_is`, and the sides of the
camera image when it does not, which the Camera panel then says beside its
legend. The camera is live while paused
or calibrating. Under the picture are the task controls (the same buttons as
the sidebar's, rendered into `<div data-controls-host>`). The saved copy in
`figures/` has no Trial view: it has no trial running.

When a session fails while a trial is starting or running, the head reads
"Trial N failed" with the number of trials completed and the session's
error: that trial was not completed and has no row.

### The picture

Every coordinate is in dva, centred on the screen, y up: the frame stimulus
placement already uses through `Screen.deg2px`. Seven shapes, in
`alhazen.display.schematic`:

| Shape | Geometry |
|---|---|
| `Circle(center, radius)` | a disc or ring |
| `Rect(center, size, angle_deg=0)` | a rectangle turned counter-clockwise about its centre |
| `Line(start, end)` | a segment |
| `Polygon(points)` | a closed outline through three or more points |
| `Dots(points, radius)` | a dot field |
| `Label(at, text)` | a short operator label at the page’s own size |
| `Text(at, text, height_dva)` | a stimulus string at its true size in dva |

Each also takes keyword-only `name=` (shown on hover), `role=`, `approximate=`,
`color=` (six-digit hex ink) and `phase=` (a frame name or tuple of names). The
role says how it is drawn: `stimulus` (on the subject's screen, filled),
`region` (a window a gaze is judged against, a dashed outline, never filled:
nothing is on the screen there) or `annotation` (the operator's mark, on no
screen; a thin solid outline, keyed *Outline or path* in the legend; a label
needs no key). `approximate=True` draws the outline dotted and puts *Approximate
outline* in the legend: a bounding shape, or the place a moving stimulus
starts from, is never passed off as exact. The hover shows `name` exactly as
given; `region_shapes` names each window after its key, `fixation` ->
*Fixation window*. A label's text is 12 px on a picture shown at least 480 px
wide (any desktop page) and shrinks with a narrower one to 10 px on a phone;
what still does not fit goes onto two lines split evenly, then ends in an
ellipsis with the whole text on hover, and a label near an edge is moved in so
the picture's border never cuts it. The 5° scale bar sits at the bottom left
unless a label is there; it then moves to the next corner clear of labels
(bottom right, top left, top right), preferring one clear of the shapes too,
so a label always keeps the place the task gave it. A shape checks itself when it is
built — finite numbers, positive sizes, at least three polygon points, a known
role, at most 5000 points per schematic — and raises `ValueError` naming the
field, so a malformed picture fails at `build_trial` on trial one.

**Where the picture comes from.** A task can hand over its own, exact picture
as `TrialPlan.schematic`, and the page draws exactly those shapes. The plan's
regions (the windows the phases judge gaze against) are added as dashed
outlines, converted from centred px with the session's own `Screen`, unless
the task's picture already carries a shape with role `region`: a task that
draws its windows itself, with `region_shapes` or its own shapes, gets exactly
what it drew and nothing is added. The windows are drawn over the stimuli, so
a dashed outline is never hidden under a filled disc.

```python
from alhazen.display.schematic import Circle, Dots, Rect
from alhazen.task.schematic import region_shapes


def build_trial(self, setup):
    ...
    return TrialPlan(
        phases=phases,
        stimuli=stimuli,
        regions=regions,
        schematic=[
            Dots(dot_positions_dva, radius=0.1, name="cylinder"),
            Rect((0.0, 0.0), (26.0, 14.0), name="aperture", role="annotation"),
            Circle((0.0, 0.0), 0.15, name="fixation"),
            *region_shapes(regions, setup.screen),  # the windows, drawn by the task
        ],
    )
```

Without one, the page shows **only the regions**, nothing derived from the
stimuli, and says once: *This task defines no picture of its stimuli, so only
its gaze windows are shown.* A renderer's own attributes do not say where its
ink is (a PsychoPy `ShapeStim`'s `size` is a scale factor, not a size), and a
confident outline in the wrong place is worse than none, so no stimulus is
guessed at, not even alhazen's own. A region the session cannot draw (a
non-finite centre, a zero radius) is named under the picture, with why, and
in the log, rather than ending the session over a picture; inside a task's
own picture `region_shapes` raises instead, because there it is the task's
bug. The picture is the trial as it starts: a stimulus that moves is drawn
where it begins, unless its task says otherwise.

It is computed between trials, from the plan, before the first frame
(`SessionRunner._publish_trial_view`), and travels as one small JSON on its own
channel, never in a state publish.

### The gaze

```mermaid
flowchart LR
  E["TrialEngine, after each flip<br/>on_frame_input(trial, frame, t, inputs)"] --> R["FrameInputBuffer.note<br/>(the record, first)"]
  E --> G["GazeFeed.note<br/>px → dva, ≤ 60 Hz, gaps once"]
  G -->|"≤ 30 batches/s, put_nowait"| Q["one-slot queue<br/>full → keep, drop oldest past 240"]
  Q --> C["server child<br/>last 600 samples, numbered"]
  C -->|"/api/gaze long poll"| P["page: gazeLoop()<br/>redraws the gaze layer only"]
```

The gaze is the one the phases use (`InputFrame.gaze`, drift correction
applied), taken from the engine's per-frame input hook, after the flip and
after the frame-input record. `GazeFeed` (`live_monitor/gaze.py`) converts it
to dva, skips a repeated sample (same `gaze_t`), keeps at most 60 a second, and
sends one gap marker per run of missing samples. About thirty times a second
it offers what it holds to the live monitor's gaze channel with a
non-blocking put. When the server child has not collected the last batch, the
samples stay with the feed and go with the next one. When a trial ends (the
engine's `on_trial_end`, right after the flip that takes its last frame off)
the feed offers what it still holds at once, so a trial's last samples reach
the page at its end and not with the next trial's first frame. Past 240 waiting samples
(four seconds) the oldest are dropped, so a stalled page loses the start of a
trail, never the newest point, and never holds up a frame. The feed is wired
only when the session has both a live monitor and an eye tracker.

**Cost.** Measured with `examples/saccade_to_target` on a simulated display
paced at 120 Hz by real sleeps (8.33 ms frames), the automated participant
giving a new sample every frame, the live monitor open in Chromium, and the
feed wired on even trials only, so on and off share the same minutes of a
shared machine's load. Two such sessions of 120 trials: `GazeFeed.note`
takes 16 to 17 µs per frame at the median, 111 to 147 µs at the 99th
percentile (1.3 to 1.8 % of a frame) and 1.1 to 1.6 ms at most, against 14
and 40 to 51 µs for the frame-input record beside it. Leaving out the first
four trials, whose drops fell on gaze-on and gaze-off trials alike while the
page loaded, frame intervals were 0 and 1 dropped of 2,940 frames with the
feed against 0 and 0 of 2,892 without, 99th percentile 8.44 to 8.54 ms
against 8.41 to 8.47 ms. The live monitor starts the channel's feeder thread
when it starts, outside any trial.

### A procedure

While a calibration, validation or drift correction runs, the Trial view shows
the procedure instead of the last trial: its target positions in dva, the one
on the subject's screen filled (markers are not to scale), the head saying
which target it is on, the camera box live, and, during a validation or drift
correction, the gaze measured through the current calibration, as a trial's
(a calibration has no gaze model yet, and says so). The picture is published
on the trial channel at the start, at each new target and at the end
(`session/procedure_control.py`). A tracker that lays out its own calibration
targets (the EyeLink) is shown without them.

The targets are drawn large, where the tracker put them, numbered in the
order shown: the one on the subject's screen filled, those done marked
collected (a calibration) or shown (a validation), the rest pending
(`procedure.targets`; `live_monitor/assets/target_map.js`). The picture's box
does not change size between targets or on pause and resume.

When a calibration or validation ends, its panel under Eye tracker draws the
result as the same map (`target_map` in the panel's data, built in
`session/eyetracker.py` from the result the tracker returned): each target at
its position, collected, missing or rejected in shape and words, the measured
gaze joined to its target, and the mean and worst error against the rig's
limits. Choosing a target, by pointer, tap or the arrow keys, shows it in a
loupe whose rings are a fixed scale in degrees, with the offset's size and
direction (right/left, up/down); *Find worst* goes to the largest error. A
binocular result keeps the left and right eye apart, each with its own
totals. Nothing is drawn that was not measured: a result without positions
(an EyeLink layout the Host PC owns, an older saved page) or without offsets
keeps its text and table, and no grid is assumed.

### Devices

*Devices*, in the side column, is a compact row of the devices this session uses,
in a fixed order: display, eye tracker, reward, event line, recording, probe.
Reward and event line that share one box (an NI-DAQ, a DATAPixx3) are one
drawing with both roles named. Each carries a short state in words and
shape; focus, hover or a tap opens its name, reading, evidence and next
action in place. The summary is built from what the session already holds
(`devices/device_status.py`) and is read between trials; nothing is opened,
probed, polled or written for it. What can be known:

| Device | States it can show | Why |
|--------|--------------------|-----|
| Display | live, simulated, ended | the session is drawing on it, or a stand-in is |
| Eye tracker | live, simulated, ended | samples are read this run, or the stand-in supplies gaze |
| Reward | not verified, simulated, fault, unused, ended | a pulse written is not juice seen to flow; a latched delivery fault is known |
| Event line | not verified, simulated, ended | nothing reads the line back |
| Recording | live, not verified, simulated, fault, ended | the recorder's stored answer; `verify: off` stays not verified |
| Probe | not verified, simulated, ended | the recorder saving says nothing of the probe |

A device the rig configures is never left out, whatever its state; one the
rig does not have is not shown. When the session stops answering, what was
live or not verified is shown as stale: the last report, not the present.
The Rig section of Session setup draws the same row before a run from the
rig and the run mode, where a real device is at most configured, not
verified.

While the pause menu is up, a banner over the picture says so (and, before
trial 1, that the session is waiting, with what it waits for), so the picture
of the last trial is never read as a live one.

### The camera

No supported tracker gives the session a camera image while it records, so
the camera box never shows a live picture during a trial:

- **EyeLink.** The camera image travels over the link only in camera setup:
  pylink hands it to the display PC through the `EyeLinkCustomDisplay` image
  callbacks (`setup_image_display`, `draw_image_line`, `exit_image_display`,
  "called to notify that all camera setup things are complete"), which run
  inside `doTrackerSetup`. Recording is a different tracker mode
  (`IN_RECORD_MODE` against `IN_SETUP_MODE`/`IN_IMAGE_MODE` in `eyelink.h`),
  and SR Research support states that "the video which can be accessed during
  camera setup is not available during recording"; during a trial the eye
  images are only on the Host PC's own display (bottom left). What the
  camera setup sends is routed here, never to the subject's screen (round 5):
  the backend's `camera_frame` is the newest image from a calibration's
  camera section, stamped when it arrived, so the box shows it with its age;
  before the first one the Camera panel says how to open it.
  Sources: SR Research, *EyeLink Programmer's Guide*, "Calibration Camera
  Image Presentation Example" and `eyelink.h`
  (sr-research.com/download/dispdoc); SR Research support on the PsychoPy
  forum, "EyeLink - Saving raw video" (discourse.psychopy.org/t/1588).
- **TRACKPixx3.** `TPxGetImagePtr` returns the current eye image from the
  DATAPixx3 at any time (VPixx `_libdpx`), and the backend reads it while
  paused or calibrating. It is not read during trials on purpose: each read
  is a `DPxUpdateRegCache` register round trip over USB on the device that is
  recording the samples, under the same lock as the sample drain, and a
  register-level read on this device has re-pointed its sample ring during a
  recording before (`recording_armed` in `devices/eyetracker/viewpixx.py`),
  which is lost samples. Doing it every frame would also cost the frame loop
  a USB round trip.
- **mouse_sim, scripted, the automated participant.** No camera.

A kept image (the EyeLink's) is sent on the camera channel once, when it is
new, not again on every refresh of a pause, so the page never counts a
still picture as a live stream.

What the box shows instead, honestly: on a tracker with a camera, the newest
real frame from the last pause or calibration (the camera channel keeps it),
with how long before the running trial it was taken, both times on the
session clock; while paused, the live stream. On a tracker without one, the
tracker's own sentence why (`camera_while_recording` on each backend, read by
`EyeTrackerMonitor.trial_camera`). Never a picture that is not the camera's.

The best alternatives, if a live eye image during trials is wanted:

1. **DATAPixx3 console output (VPixx rigs).** The DATAPixx3 can draw the
   tracker window beside the stimulus on its console video output
   (`DP3SetVidConsoleDisplay`, e.g. `FULL_STIMULI_HALF_TRACK`), in hardware,
   with no read by the session at all. A second monitor at the operator's
   desk then shows the live eye during every trial.
2. **EyeLink rigs:** the Host PC's display already shows it; a camera on, or a
   video capture of, the Host PC screen is the only route that does not touch
   the link.
3. A between-trials snapshot on the TRACKPixx3 during the ITI is possible in
   principle, but it is the same register read during the recording; it
   should be tried on the rig with the ring check above before it is offered.

### Switching streams off

Two of the page's streams cost the session work while they run: the gaze
traces (the feed above, during trials) and the eye camera (a device read and
a copy of the image about fifteen times a second while paused or
calibrating). On a slow machine either can be switched off, from the
sidebar's **Live streams** switches (Gaze traces, Eye camera), at any time,
from any page showing the session, the experiment workspace's embedded one
included. Off is a switch at the source, not a hidden panel:

| | Gaze traces off | Eye camera off |
|---|---|---|
| Session | `GazeFeed.note` returns after one check of a shared byte: no decimation, no batch, nothing on the gaze channel | `EyeTrackerMonitor.stream_camera` returns: no `camera_frame()` read, no copy, nothing on the camera channel; the Camera panel reads neither frame nor eye line |
| Server | nothing arrives to serve | the newest frame is forgotten, so a page opened later is not shown an old picture |
| Page | the gaze loop ends (its open request is aborted); the Trial view says "Gaze traces are off." | the camera loop ends; the Camera panel and the Trial view's camera box say "Eye camera is off." |

Neither switch changes the stimulus, its timing, the trial logic, fixation,
the calibration procedures or anything recorded: the tracker records every
sample to its own file, and the frame-input record (frames.csv, the
phases' gaze) is the same. On the EyeLink, the camera setup screen still
sends its image to the display PC while calibrating; only the copy for the
page stops.

How a session starts them is the rig's `live_monitor.gaze_traces` and
`live_monitor.camera` (both `true` by default), `--[no-]gaze-traces` and
`--[no-]eye-camera` for one run, or the workspace Run page's **Live monitor**
switches, which start from the rig's last launch there (kept in the
workspace's state folder, `live-streams.json`, never in the experiment's
files) and otherwise from the rig. session.log says how they started
(`live monitor streams: gaze traces on, eye camera off`) and each switch the
operator makes (`live monitor: gaze traces switched off from the page`), so a
slow session can be matched to them afterwards.

The switches are two shared bytes (`LiveMonitorController.streams`,
`set_stream`, `gaze_traces_on`, `camera_on`): the server child writes them
when the page asks (`POST /api/stream` with `{"stream": "gaze_traces" |
"camera", "on": true | false}`, accepted in every status, answered with both
switches) and the session reads them with no lock and no queue.
`GET /api/streams` answers both; every state publish carries them as
`streams`. Like the other channels they are optional capabilities of the
controller, looked up with `getattr`: a stand-in without them streams as
before. `eyetracker.camera_image: false` (TRACKPixx3) is different: it turns
the image off at the device for every reader, for the whole session.

**Benefit.** Measured as described in the PR (scripts and raw numbers in the
change's verification notes): see the CHANGELOG entry for the figures.

### Wire format

`GET /api/trial?token=…&after=<seq>&wait_ms=…` answers the newest picture
after `seq` (header `X-Trial-Seq`), or 204 when none came within the wait:

```json
{"trial_index": 12, "attempt": 1, "t": 812.4,
 "screen": {"width_dva": 30.0, "height_dva": 16.9},
 "source": "regions",
 "shapes": [{"kind": "circle", "role": "region", "name": "fixation",
             "center": [0.0, 0.0], "radius": 2.0}],
 "undrawn": [],
 "condition": {"side": "left"},
 "gaze": true,
 "camera": {"live": false, "has_frames": false, "reason": "…"}}
```

`source` is `task` when the task supplied `TrialPlan.schematic` and `regions`
when it did not; `undrawn` names a region the session could not draw, with
why (empty otherwise).

`GET /api/gaze?token=…&after=<seq>&wait_ms=…` answers the samples numbered
after `seq`, `[trial_index, t, x_dva, y_dva]` with `null` x and y for a gap,
`missed` counting those the server had already dropped, or 204:

```json
{"seq": 3827, "missed": 0, "samples": [[57, 812.43, -0.21, 0.08], [57, 812.45, null, null]]}
```

Both are guarded by the session token like every other endpoint, and both
channels are optional capabilities of the live monitor
(`LiveMonitorController.publish_trial`/`publish_gaze`, looked up with
`getattr`): a stand-in monitor without them runs the session with no Trial
view.

## Eye traces

The **Eye traces** panel (Gaze group, beside the landing plot) draws each
recent trial's gaze path as a line, every trial on one plot: a fan of paths
from fixation to the targets. The landing plot shows only where each saccade
ended; this one shows how the eye got there, so a curved path, a corrective
second saccade, an eye that drifted before it left or a misdirected saccade
that came back are visible at a glance. It follows the eye-trace figures of
Saleki (2024), Figure 4.2b: about a block of trials, thin translucent lines on
equal axes in degrees, coloured by condition, targets marked.

- **Axes.** Degrees of visual angle, centred on the screen, y up, one scale on
  both axes: the coordinates of the record's `*_x_dva` and `*_y_dva` columns,
  so a trace ends exactly where the landing plot puts its point. The limit is
  symmetric and covers the targets and 99.5% of the samples drawn; a wild
  sample beyond it (a blink's edge, a tracker glitch) is clipped at the frame
  and counted in the note rather than shrinking every path to a dot.
- **Which trials.** The most recent 100 (`rolling_window` sets another
  number), after `completed_only` and `where`. The newest is drawn last, on
  top, at full strength with a dot where it ended, so the trial that just ran
  is the one the eye finds; the others are thin and faint so a hundred of them
  read as a fan.
- **Which part of the trial.** By default from the onset event of the
  trial's gaze-response phase (`StimulusResponse(onset_event=...)`, the flip
  the reaction time is measured from) to the trial's last frame, so the eye
  arriving at fixation is not drawn. A trial with no gaze-response phase is
  drawn whole. `from_event` names another event (`"GO"` reads the record's
  `t_go`, the flip that showed the go cue) and `window_ms` cuts the trace
  that long after its start. The note under the plot says which window it
  shows.
- **Gaps.** A frame with no gaze sample breaks the line; it is never joined
  across a blink.
- **Colour.** By the first condition, as the landing plot is, with the same
  palette rules: ordered levels on one ramp, up to three named levels in
  separate colours, the rest in grey with a note.
- **Hover and table.** Pointing at a path highlights it and names its trial,
  level and duration; the table lists every trial with its start and end.

A task declares its own as any other panel:

```python
LiveMonitorPanel(
    kind="traces",
    title="Eye traces by motion",
    color_by="motion_dir",
    from_event="GO",
    window_ms=600,
    target_x="target_x_dva",
    target_y="target_y_dva",
)
```

**Where the paths come from, and what they cost.** The session already
records every displayed frame's gaze in the frame-input buffer (the gaze the
phases were handed: centred, drift-corrected). Between trials, when the live
monitor is published, `live_monitor/traces.py` reads only the frames added
since the last publish, converts them with the session's own conversion and
keeps the most recent 500 trials as three numeric columns each. Each trial's
drawable path (windowed, split at gaps, thinned to 150 points) is computed
once and cached. Nothing is added to the frame loop, a publish computes one
new trial's path, and the payload stays the same size in trial 4000 as in
trial 100. A state built from records alone (Measure rig, a tool) has no
paths, and leaves the default panel out; a task's own `traces` panel then
says so.

## Frame-timing panel

Every session gets a **Frame intervals** panel in the *Session* group, built
by the runner from its frame monitor rather than from the trial records: a
histogram of every flip-to-flip interval so far, in bins an eighth of a frame
period wide from zero to two and a half periods, with frames beyond that
counted in the note along with the longest. Its stats strip shows the frame
count, the median, the dropped count (red past one percent) and the number of
frames **under half a period** — red if there are any, because that is
physically impossible on a vsync-locked display and means the flip is not
waiting for vsync at all.

A count of dropped frames cannot show that. A headless rehearsal here had a
median interval of 8.343 ms (119.9 Hz, perfect on paper) and 338 frames under
4 ms; "308 dropped frames" hid it, and the histogram shows it as a second
mode at a glance. That shape is the difference between a genuine vsync miss
and a clock that is not locked to the panel.

## Figures for publication

Every chart panel has an **Export figure** row: an SVG at a journal's single
column (89 mm) or double column (183 mm), or a PNG at 600 dpi. The figure is
not a screenshot of the card. It is drawn again, off screen, in the light
theme and at a scale that sets tick labels at about 7 pt and prints a 1 px
line at 0.6 pt, whatever the reader's theme or window width. Each element's
computed style is written onto it, so the SVG needs no stylesheet and opens the
same in a vector editor as in a browser, and its text is set in Arial or
Helvetica. The legend is drawn inside the figure (no panel letter: a plate's
letters are the paper's to set), and a bar chart is cropped to its rows.

```mermaid
flowchart LR
  P["panel payload<br/>(already presented)"] --> D["redraw off screen<br/>light theme · 400 px per 89 mm"]
  D --> I["inline computed styles<br/>drop hover targets"]
  I --> L["legend<br/>drawn into the SVG"]
  L --> S["SVG<br/>89 or 183 mm"]
  S --> R["canvas at 600 dpi"]
  R --> G["PNG"]
```

A failed export says so in the page, with the reason, rather than quietly
saving nothing. File names carry the title and the width, such as
`saccade-latency-89mm.svg`.

## Saved output

At shutdown, the final state is saved as `figures/live_monitor_state.json` and a
self-contained `figures/live_monitor.html` (before 2.0: `dashboard_state.json`
and `dashboard.html`). Both are covered by the run manifest.
The saved page is the same page, with its snapshot baked in and nothing to
poll: it loads no fonts, scripts or styles from the network, so it still opens
years later on a machine with no internet.


## The juice panel

A session that pays through the reward line (a monkey's: an experiment
session or a training stage) gets one more panel, **Juice delivered**, in
the Reward section, whatever the task's live monitor spec says. Bars stack
payments at each trial index by what they paid for, including successful
calibration or validation targets. The right-hand axis shows the cumulative
total as a step line. The amounts are in
µL when the rig's reward calibration (`rig-<name>.reward.yaml`, the Measure
rig's Juice per pulse) covers every pulse width delivered, on the session's
line and at its voltage; otherwise in pulses, with the valve-open time in the
stats strip. Both axis titles carry the unit. The same numbers go into
session.json as `reward.delivered`, written at teardown from the same events
(`alhazen.live_monitor.juice`), and the workspace's History session details
draw the same plot.

Per-trial amounts and cumulative points are rounded to three decimal places
for display, independently: the cumulative total sums the unrounded volumes,
not the rounded bars, so rounding error does not accumulate across trials.


## Trial view: choices, sequences and adjustment (3.9)

These are optional operator-only annotations. A task that supplies none keeps
its existing regions-only view; none changes the stimulus, response rules or
recorded measurements. A disabled live monitor makes value publication a no-op.

`TrialPlan.choices` takes `Choice(key, label, correct=None, region=None)` objects.
Use the **recorded key name** (`"left"`, `"f"`, `"space"`), `"typed"` for a typed
report, or `"saccade"` plus a named plan region. `correct=None` is a judgment, not
a wrong answer. The response strip marks the correct alternative for the operator,
fills the chosen one, and keeps the result through the inter-trial interval.
The Responses panel gains display labels while its raw keys remain unchanged.
A trial answered by eye alone (its plan has a gaze-response phase such as
`StimulusResponse` or `LandingSample`, or a task's own phase with
`response_by_gaze = True`, and takes no key) reads `Saccade · correct · 212 ms`
once gaze has left fixation, and the outcome alone (`Fix break`) before that,
never `No response`. While every trial so far is of that kind, an empty
Responses panel reads *This task is answered by saccade; no key responses to
show* instead of waiting for a key press.
A task may supply `result_line(row)` for its own brief result sentence; otherwise
the monitor combines the reported alternative, outcome and reaction time.

`TrialPlan.frames` takes `Frame(name, duration=None, event=None)` objects. Names
are matched by a shape's optional `phase="Cue"` or `phase=("Cue", "Target")`;
`phase=None` means visible throughout the schematic. The filmstrip draws the
picture for each named frame. Emitting its `event` lights that frame. This is a
small state update on phase entry, not a publish per display frame.
`TrialPlan.stream` takes `StreamItem(text, mark=None)` objects; `mark` is `"target"`
or `"probe"`, for example in an RSVP series. The strip is the planned sequence,
not a claim to be the current display pixel image.

`TrialPlan.readout` takes
`Readout(name, label, unit, lo, hi, log=False, start=None, group=None, record_key=None)`.
An adjustment phase calls `ctx.publish_value(name, value)` as it changes its
setting. Values must be finite; updates are capped at 10 Hz and never block the
frame loop. The scale marks the start, current setting and the bounded history
of final settings in the same group. Set `record_key` to the measured column in
the trial row to retain the final setting. A counter can use the same method.
For logarithmic scales, bounds and values must be positive.

Pictures and results use `/api/trial`; the independent `/api/trial_state` channel
carries phase names and latest values. Both use `after` and `wait_ms` long-poll
parameters. Matching trial index **and attempt** prevents a delayed message from
updating a later trial. IPC only hands off bounded Python objects in the frame
loop; JSON encoding and HTTP live in the monitor child process.

### Keyboard rigs

A rig without an eye tracker says **Keyboard set: no eye tracker**. Its gaze
status, Trail control and camera are hidden; automatic landing/vector/error
panels are omitted. Explicit task-declared spatial panels are retained. A
simulated tracker is still a tracker. A task's tracker-required validation is
unchanged and can still refuse a keyboard-only set before trial one.

### Logarithmic grouped means

`LiveMonitorPanel(kind="grouped_mean", title="Sensitivity", value="sensitivity",
group="frequency_cpd", x_scale="log")` spaces numeric group levels on a true
logarithmic x axis. It takes one grouping column (optional `series` remains
available). Nonpositive or nonnumeric levels produce an explanatory empty
panel rather than silently dropping observations. Linear categorical grouping
is unchanged.

### Colour and true-size schematic text

Every shape accepts keyword-only `color="#rrggbb"` and `phase=None` (all frames),
a frame name, or a tuple of frame names. `Text((x, y), text, height_dva, ...)`
places a stimulus with height in degrees of visual angle; `Label` remains a
fixed-size operator annotation. Both are bounded to 80 characters. Colour is
the stimulus ink, not a new statistical colour mapping. Use
`psychopy_rgb_to_hex((r, g, b))` to convert a PsychoPy signed RGB triplet in
[-1, 1]; it does not accept a luminance or assume display calibration.

The helpers in `alhazen.task.schematic` all take geometry in dva and return
shapes: `fixation_mark`, `arrow`, `corner_marks`, `grating_bars`, `annulus`,
`letter_grid`, `dot_sample`, `probe_boxes`. Grating outlines preserve the given
period and orientation, but are explicitly approximate, bounded samples rather
than a reconstructed luminance image. Seed dot samples for repeatable pictures;
they are not the trial's stochastic movie. The existing 5000-point schematic
limit still applies to the sum of helper output and other shapes.

### Helper call signatures

Common keyword arguments are `name`, `role`, `phase`, and `color`.
For `letter_grid`, `color` accepts one colour or a per-cell grid.

- `fixation_mark(at=(0, 0), *, size_dva, style="dot", ...)`: `dot`, `cross`, `square`, `cross_dot`.
- `arrow(start, end, *, head_length_dva=None, head_width_dva=None, ...)`.
- `corner_marks(center, size, length_dva, *, offset_dva=0, angle_deg=0, ...)`.
- `grating_bars(center=(0, 0), *, cycles_per_degree, ori_deg=0, size=None, radius=None, aperture_angle_deg=0, spatial_phase_deg=0, draw="centres", max_bars=40, ...)`.
  Give exactly one of `size` or `radius`; `ori_deg` is PsychoPy’s clockwise grating orientation.
- `annulus(center, inner_radius, outer_radius, *, cycles=None, spatial_phase_deg=0, segments=96, ...)`.
- `letter_grid(rows, *, height_dva, spacing_dva, center=(0, 0), color=None, ...)`.
- `dot_sample(n_dots, *, dot_radius_dva, seed, center=(0, 0), radius=None, size=None, hole_radius=0, max_dots=300, ...)`.
- `probe_boxes(centers, size, *, labels="numbers", label_height_dva=None, approximate=False, ...)`.

Each helper stays within 1000 points, leaving room for composition; the full
schematic still validates the combined 5000-point budget. Gratings are capped
without changing their period, and their hover names state the sample size.

A `grouped_rate` panel may set `value="false_alarm"` (or another binary record
column). Only bools and numeric 0/1 values enter its denominator, and its
confidence intervals are Wilson 95% intervals. With no `value`, the existing
success/completion scoring is unchanged. Use `where` to choose the appropriate
trials before grouping, for example catch trials only.

### Response provenance (3.9.1)

A key mapping in `plan.record` is not a report. The runner excludes initial plan and condition columns from response matching, keeps canonical response fields and collects response phases' `key_record_key` fields. A custom phase that writes another report column declares it with `TrialPlan(response_fields=("detect_key",))`. Arbitrary `_key` suffix guessing is not used. Standalone `trial_result(row, choices, response_fields=("detect_key",), planned_fields=tuple(plan.record))` and `match_choice` accept the same keyword arguments. Planned fields always win the exclusion, even if explicitly declared. A no-response trial with only planned mappings has null chosen fields and no filled alternative.
