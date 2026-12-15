# Camera setup

The live monitor's **Camera** panel (the *Eye tracker* group, during *Live
session → Camera setup*) shows the tracker's camera image in a frame of a
fixed size, with the camera's controls beside it and the last result of each
procedure under it.
It is the same panel for an EyeLink 1000 CL and a TRACKPixx3, at startup and
when recalibrating from the pause screen. The image and the controls are on
the operator's page only; nothing here draws on the subject's display.

Camera tuning is all this panel does. **Calibrate**, **Validate** and
**Drift check** are the procedure controls the monitor already had
([Eye tracker procedures](eye-tracker.md#from-the-pause-screen-and-the-live-monitor)),
and they decide what they decided before.

## What the panel shows

Every control has a fixed place, in this order, whichever tracker is
connected:

| Place | What stands there |
|---|---|
| Eye | The eye the session records, and the image being inspected. They are separate lines: looking at the other eye never changes the recorded one. |
| Tracking | Pupil + CR, and the modes that are not available with the reason. |
| Pupil fit | Ellipse or centroid, where the tracker has the choice. |
| Illuminator | The IR level. |
| Pupil threshold | Fixed value or automatic. |
| CR threshold | Where the tracker has one. |
| Size | Measured sizes as readouts; the expected iris size on a TRACKPixx3. |
| Search limits | The per-eye boxes and whether they are in use. |
| Overlay | What is drawn over the image. |
| Advanced | Rate, species, calibration eyes, tracked-eye lock. |

A control that cannot be used stays in its place, grey, with a short reason:
*Not verified on this rig*, *Locked by this mount*, *Change in camera
setup*, *Locked while trials run*, *No CR threshold in this SDK*, *Not
offered by this tracker*. A measured value is a readout, not a disabled
slider. A value nobody read is shown as *unknown*, never as off or zero.

The image stands in a 4:3 frame 400 to 520 px wide on a desktop window
(smaller in a narrow one), whole and at its own shape whatever size the
tracker sends; the controls have the rest of the card's width. **Expand**
puts the image over the controls at up to 960 px, and **Compact** puts it
back: that button is the only thing in the card that changes its layout.
Each place keeps one line for the reason its buttons are off, the stale-fit
notice keeps its line, and the results and the tracker's answers scroll in a
room of one height under the image, so a frame, an answer or a phase change
moves nothing ([Live monitor: a page that keeps still](live_monitor.md#a-page-that-keeps-still)).

Above the image, **Full / Left / Right** and the zoom crop the picture on
the page. They change nothing on the tracker. A click in the image lands on
the same camera pixel at every zoom and in either layout. The line under the image gives
the frame's age; an image that is not arriving is labelled *showing the last
frame*, never *live*.

## What a press does

A press sends a **named action** with a request id, the setup generation,
the phase and (for a per-eye control) the eye. Arbitrary commands and
keystrokes are not accepted by `/api/tracker`. The session process, which
owns the tracker, checks the request again when it takes it:

- A request made in another phase or for an older generation is **not
  sent**: a click that arrives after a procedure started is discarded.
- A request id seen before is not run again. Nothing is retried.
- During trials no device write is made.
- A per-eye rectangle is written for that eye only, and the other eye's is
  read before and after.

The line under the controls says what became of each request:

| Outcome | Meaning |
|---|---|
| confirmed | Written, read back, and the reading matches. |
| sent, not verified | Sent; the tracker gives nothing to read back, or the action is a bench check. Look at the tracker. |
| not sent | Refused, with the reason. |
| sent, no reply | No answer in time. The state is unknown; it is not retried. |

### Tracking changes and display changes

A **tracking** change (illuminator, thresholds, iris size, search limits,
tracking mode, pupil fit) changes what the tracker measures, so the current
fit no longer describes it. The panel says the fit is stale and to
calibrate again before trials, a calibration walk in progress stops and
its targets are discarded (targets are never pooled across settings),
**Resume** is refused, and the stale state ends only with a fresh
calibration. Validation and its gate are unchanged: a failed validation
blocks trials as before.

A **display** change (page crop and zoom, the EyeLink's image request, view,
crosshairs and threshold colours) leaves the fit alone.

### What is recorded

Each request that reached the tracker is a `TRACKER_SETTING` event with the
action, requested and observed values, status, source (`live monitor`), time,
phase, eye, setup generation and whether it made the fit stale. The
run's `session.json` carries `eyetracker.camera_setup` (generation, stale
state and the changes made). Machine and rig files are never rewritten.

## Bench verification: `eyetracker.camera_bench_actions`

An action that has not been verified against the hardware is grey (*Not
verified on this rig*). A rig file opts in for a bench session:

```yaml
eyetracker:
  camera_bench_actions: true   # default false; eyelink and viewpixx only
```

With it, those actions can be pressed and always report **sent, not
verified**; none of them reports *confirmed* on this flag alone. The flag
never enables CR-only tracking and never writes the species. Leave it off
for data collection until the procedure below has been run on that rig.

## TRACKPixx3

| Control | State |
|---|---|
| IR intensity, black threshold (fixed / automatic), iris size | Working as before, with readback. Bounds are unchanged: IR 1 to 8, 1 to 15 only for a rig that declares a monkey ([Species and the IR illuminator](eye-tracker.md#species-and-the-ir-illuminator-trackpixx3)). Automatic threshold is a request: the device has no reading that confirms the mode. |
| Recorded eye, calibration eyes | Readouts of the rig's `eye` and `monocular`. Both sensor channels keep running. |
| Tracking | *Pupil + CR*. *CR only* is disabled: `eyes_detected()` and calibration acceptance use pupil presence, so the mode needs its own tests first. The mode is read (`TPxTrackingMode(0, 0)`) only with the bench flag and shown as *unknown* when the wrapper returns nothing or a value that is not a known mode. |
| Species | Readout only (`TPxSpecies(0, 0)`, bench flag). Never written here. |
| Search limits | Each eye's rectangle is read (`TPxGetSearchLimits`) and drawn on the image once the image scale is known. Setting, clearing and switching (`TPxSetSearchLimits`, `TPxEnableSearchLimits`, `TPxDisableSearchLimits`) need the bench flag. *In use* is shown only when `TPxIsSearchLimitsEnabled` answered; otherwise the box is dashed and labelled *unknown*. Eyes are mapped through `eyetracker.camera_left_is`, not array position. |
| Size | Fitted pupil axes are a readout. The adjustable size is the expected **iris** diameter, not a pupil limit. |
| Pupil fit, CR threshold | Not in the SDK: grey, with that reason. |
| Overlay | Landmarks the tracker measured, drawn on the page. No segmentation mask is imitated. |

A function the installed wrapper and DLL do not have, a read that fails and
a write the device does not hold are all refused or shown as unknown; none
is treated as mode 0 or as *off*.

## EyeLink 1000 CL

Alhazen's calibration owns the tracker's setup (`doTrackerSetup()`) and is
the one thing that sends it keys ([eye-tracker.md](eye-tracker.md)). The
camera is worked inside that calibration, from this panel and from nowhere
else on the page:

1. **Calibrate**. Until the last target is taken, *Show camera* is offered.
2. *Show camera* puts the calibration aside and opens the tracker's camera
   image. The calibration does this itself; no key is queued for it.
3. While that camera section is open, a named action is handed over at
   pylink's key poll as the one Host key documented for it.
4. **Resume** calibrates from the first target; **Pause** leaves without
   calibrating. Both stay the procedure's own buttons.

The Host PC's own keyboard always works.

| Action | Host key | Effect |
|---|---|---|
| Show camera | Enter | display |
| ◀ View / View ▶ | ← / → | display |
| Pupil-CR / pupil only | P | tracking |
| Ellipse / centroid | Q | tracking |
| Illuminator: next level | I | tracking |
| Pupil threshold: Auto, +, − | A, ↑, ↓ | tracking |
| CR threshold: +, − | +, − | tracking |
| Search limits: on/off, move, resize | U, Shift + arrows, Alt + arrows | tracking |
| Click in image | mouse | tracking |
| Crosshairs, threshold colours | X, T | display |
| Tracked-eye lock | K | tracking; refused on a monocular rig |
| Sample rate | F | never sent: Host PC only |

- **All report *sent, not verified*.** A key press has no reply, and a
  documented Host shortcut is not proof that the key travels over the link
  on a given Host version and mount.
- *Show camera*, *View ▶* and the pupil and CR threshold keys (Auto, +, −)
  are offered without the bench flag: they are the keys the calibration's
  own camera section sent before this panel replaced it. **Every other
  action needs the bench flag.**
- They are taken only while the calibration has its camera section open
  **and** the Host PC itself reports its setup menu or camera image
  (`getTrackerMode()`). While targets are shown, a fit is being accepted, in
  a validation or a drift check, between procedures and during trials they
  are refused and nothing is sent. A request quoting an earlier phase or
  setup generation is discarded as late.
- A key never leaves at the same poll as a key of the calibration's own. A
  key still waiting when the camera section closes, or for more than a
  second, is dropped; nothing waits for the next calibration.
- No procedure key (C, V, D, accept, cancel, ESC) is among the actions.
- Nothing reads a Host variable inside the callbacks. The values the Host
  reported at the session's offline read (`reported_settings()`: tracking
  mode, pupil fit, illuminator power, pupil size units, rate, mount) are
  shown as readouts marked *at the last offline read*.
- **Size** is empty. On the CL the blue pupil and the CR patch grow and
  shrink with the thresholds; that is not a size limit, and no size key was
  found. Compare the Host screen and its F1 help before adding one.
- The image arrives in the Host PC's colours, with its overlays, beside the
  grey frame older monitors read. A click on it is mapped back to the exact
  pixel of the frame it was made on; a click made on a frame of another
  size, or one the Host PC is no longer sending, is discarded.
- After a tracking action the fit counts as fresh only when the Host PC
  entered calibration afterwards.

## Verifying on hardware

Use an idle rig, an isolated rig file with `camera_bench_actions: true` and
a test experiment pinned to the build under test. Note the baseline of every
setting first and restore it after each step.

**EyeLink 1000 CL**

1. On the Host PC note the active mount, recording mode, the Camera Setup
   screen's controls and its F1 page.
2. Start a session, open the guide and enter the Host's setup. Before any
   image arrives, press **Show camera**; the Host should show its image and
   the page should receive it.
3. For each row of the table above, press the control once and compare with
   the Host screen. Record for each: reached the Host or not; visible only
   on the Host, in the image or caption, or in a variable at the next
   offline read.
4. Click on the pupil in the image at full view and zoomed; the Host's
   selection must land on the same feature.
5. Compare the image, threshold colours and search limits on the page with
   the Host's.
6. Run calibration, validation and a short recording from the existing
   controls. Compare the recorded eye, rate and pupil units with the Host
   and the EDF.
7. List what remained Host-only.

**TRACKPixx3**

1. Refresh the device and read first: the tracking mode and species
   readouts, each eye's limits and *in use*. Note which read as *unknown*.
2. Repeat the cover test ([cover one eye](eye-tracker.md#the-rig-test-cover-one-eye))
   so the boxes are named for the right eye.
3. Set a box for one eye; the other eye's must not change. Resize the
   preview and check both boxes still sit on the same features. Switch the
   limits off and on; clear them.
4. Check IR and iris readback at their bounds, and fixed against automatic
   threshold.
5. Run monocular and binocular sessions with a fresh validation; confirm a
   lost required eye cannot pass.

**Both**: no camera image on the subject's display; a stopped image is
labelled as the last frame; a tracking change requires a new fit; a failed
validation blocks trials; frame intervals are unchanged with the panel open.

An action is moved out from behind the bench flag in code, one at a time,
once its row is verified.

## Where this meets the EyeLink procedure work

This feature is stacked on the EyeLink calibration repair. It does not enter
or leave `doTrackerSetup()`, send procedure keys, capture phases or results,
gate validation, draw trials or touch EDF/ASC handling. The repair's small
camera section among the procedure buttons is replaced by this panel: the
`camera_*` procedure commands are no longer offered to the page or taken
from it, so there is one route to the camera. It touches the EyeLink backend
at these points only:

| File | Point | What was added |
|---|---|---|
| `devices/eyetracker/calibration.py` | `make_calibration_graphics(...)` signature | optional `camera_input=` |
| | `get_input_key()` | after the keyboard's keys, appends `camera_input.take_keys()` |
| | `get_mouse_state()` | returns `camera_input.mouse(image_size)` when given |
| | end of `draw_image_line()` | hands the colour frame to `camera_input.colour_frame()` before the grey sink |
| `devices/eyetracker/eyelink.py` | `configure()` call of `make_calibration_graphics` | `on_poll=self._host_polled` (which calls `watch_host_setup()` first, unchanged), `camera_input=` |
| | `_drive_keys()` | tells the camera setup where the drive stands (closed, reachable, open), services the page's requests, turns *Show camera* into the drive's own `camera_image`, and passes camera keys only when the drive sent nothing at that poll |
| `devices/eyetracker/eyelink_result.py` | `ResultReader.poll()` | keeps the mode it read, so the mode is read once per poll |
| `live_monitor/controls.py`, `session/operator_commands.py`, `session/procedure_control.py`, page JS/CSS | procedure buttons | the camera commands and their folded section are removed |
| | `_camera_image_arrived()` | fills `CameraFrame.rgb` |
| | `reported_settings()` | passes the values read to the camera setup |
| | new methods | `_host_polled`, `set_idle_hook`, `camera_capabilities`, `camera_action`, `camera_phase`, `camera_fit_is_fresh` |
| `session/eyetracker.py` | `_calibrate()` | sets the idle hook beside the progress hook |

Procedure buttons (Calibrate, Validate, Drift check, Resume, Back, Pause)
belong to the procedure controls, never to `eyelink_camera.HOST_KEYS`.
