# Rig testing tasks

Six tasks that ship with alhazen and check that a rig works, on any rig.
Each is a real alhazen task: it runs trials through the same session, device
and event code an experiment uses, then its run is read back into one report
that shows, per device, what was commanded next to what was observed.

They add to the two checks alhazen already has:

| | Answers | Runs trials |
|---|---|---|
| `alhazen check-rig --pulse` ([pre-session checkout](pre-session-checkout.md)) | Does each device open and fire once? | No |
| `--mode measure` ([measure rig](measure-rig.md)) | Calibration: refresh, photon latency, geometry, gamma, juice per pulse, tracker accuracy | No |
| `alhazen rig-test` | Do the devices work together, inside trials, at session timing? | Yes |

```text
alhazen rig-test --rig lab --all                                   # bench, all six
alhazen rig-test --rig lab --test rt1 --recording D:/sglx/rt1_g0   # find the diode's input
alhazen rig-test --rig lab --test rt3 --reward-train 2,100,300     # the rig's own train
alhazen rig-test --rig lab --test rt6 --tester                     # a person at the screen
alhazen rig-test --rig lab --test rt4 --analyze <run dir> --recording <SpikeGLX run>
```

Nothing in a test belongs to one lab. Lines, channels, voltages and the
photodiode corner come from the rig file; the reward train from
`--reward-train`. A device the rig does not configure, or one stood in for,
is reported **unavailable** with the reason, never as measured.

## Bench or tester

**Bench** (the default) needs nobody at the rig. The eye tracker is stood in
for by the autopilot, which looks at the fixation point and then the target;
every other device is the rig's own. Put the pump on a dummy load: the
reward tests fire the real line. **`--tester`** uses the rig's own eye
tracker in RT2 and RT6, calibrated first, with a person at the screen.

Both start each test as `alhazen run --mode test` would, so the data goes to
the rig's rehearsal root (`<data_root>-rehearsal/`) and never among subjects,
under subject `rigtest` (`--sub`).

## The tests

**RT1, display and timing.** A timing trial of 300 frames showing a 10°
ruler bar and a checkerboard, with the photodiode patch flashing every 30th
frame; then trials that flash it 1, 2 and 3 times. Checks: refresh rate
against the rig file (±0.1 Hz) and dropped frames after the first second.
The patch is the rig's own (`display.photodiode`), and each flash is the
rig's own armed event (STIM_ON on most rigs), so its sync line pulses with
it. With a recording, RT1 **finds the diode's input**: the one NI analog
channel whose bursts of edges follow the 1, 2, 3 codes. Then it measures
flip to photodiode (median, MAD; MAD over 1 ms fails). A rig with no
`display.photodiode` block reports the patch unavailable: add one with the
corner the sensor is taped over.

**RT2, eye tracker.** Fixate a central point, saccade to one of 8 targets
on a circle, land. Checks: at least 80% of attempts CORRECT, target onset to
gaze leaving fixation, and, with gaze traces on and a real tracker, how
fresh the samples were and the longest gap between new ones. Accuracy in
degrees is `tracker.accuracy` in measure mode, not this.

**RT3, reward.** Trials that pay the configured train and trials that pay
nothing, in a fixed order (paid, withheld, paid, paid, withheld, paid, twice).
No gaze: the outcome is the trial's condition, so the reward path is tested
alone. Checks: every paid trial paid once with that train and no withheld
trial paid; no failed, cancelled or latched reward; on a backend that
reports hardware start and end (NI-DAQ, DATAPixx3), the played train against
the commanded one (±2 ms); the session's totals against the events. With a
recording, the REWARD line against it. A played buffer is not fluid
delivered: volume is `reward.volume`.

**RT4, event lines.** Each trial sends every event the rig maps to a line
(`sync.event_lines`), one at a time, six frames apart. TRIAL_START goes out
on its own; REWARD is RT3's and RT6's. Checks: each line's count of events
over the trials and, with a recording, every logged event against its NI
bit: a missing, extra or swapped pulse is reported by event, bit and trial.

**RT5, recording.** RT4's pattern for 20 trials with the recorder on.
Checks: the recording pointer, the recording verified against the session
(alhazen's own `verify-recording`), and its stream rates. The recorder's
settings are only read, never changed.

**RT6, dress rehearsal.** RT2's trials with everything on at once, paying
the train on CORRECT. For every trial the report answers three questions:
what reward was requested and what was played, when the target was shown,
and at which recording sample each of its events landed (NI and each probe
stream). With `--diode-channel`, the diode's latency too.

## The report

`<data_root>/rig-tests/rig-<name>_<time>.json`, and a `.txt` beside it to
read; never over an earlier one (`--out DIR` puts it elsewhere). States are
measure mode's: passed and failed for a check with a right answer, measured
for a fact, unavailable, blocked and error. Every check says what it cannot
claim. The command exits 0 only when nothing failed or raised. Two reports
compare leaf by leaf (the JSON is written sorted), so a line that is
drifting shows before a session fails on it.

## A recording

Give the SpikeGLX run folder recorded during one test with `--recording`
(one `--test` at a time), or let the run's recording pointer name it. Bits
come from the run's own `sync.recorded_bits`; `--sync-bit EVENT=BIT` sets
them where the rig file does not. `--analyze RUN_DIR` reads an earlier run
again, for example once the recording has been copied off the acquisition
machine.

## What these do not test

- Volume, and the pump's or valve's own timing: `reward.volume`, a beaker.
- Tracker accuracy in degrees: `tracker.calibration` and `tracker.accuracy`.
- The panel's response at other luminances or positions: `monitor.luminance`.
- The manual reward key, and stopping a reward in mid-train: not yet part of
  these tests.
