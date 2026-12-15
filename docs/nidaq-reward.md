# NI-DAQ reward: parity with a legacy rig, and the digital line

!!! warning "Status: implemented against a fake driver, not verified on hardware"
    Nothing on this page has been tried on a device, a pump or a valve.
    Every claim about alhazen below is about what it asks the NI-DAQmx
    driver for, and is tested against a stand-in for `nidaqmx`
    (`tests/unit/test_reward_nidaq_parity.py`). Passing those tests does not
    show that a pin changes level, that a pump runs, or that liquid comes
    out. The checks that must be made at the rig are listed under
    [Rig test needed](#rig-test-needed). Do not connect an untested line to
    an animal.

This page compares how a legacy MATLAB rig delivered reward through an NI-DAQ
with how alhazen does, says which differences are deliberate, and documents
the two NI-DAQ hookups alhazen drives:

- an **analog output** driving a pump or solenoid driver (`backend: nidaq`,
  the default `output: analog`), unchanged for existing rigs;
- a **digital line** driving a pump's TTL input (`backend: nidaq` with
  `output: digital`), new and opt-in.

## The legacy behavior

Five pieces of earlier code were studied. They are quoted only as far as
needed to pin the behavior.

**1. Analog train, main task.** Analog output `ao0`, 1000 samples per second,
10 V. One delivery is a finite buffer, per pulse 100 samples at the reward
voltage and 300 at zero, repeated `n_pulses` times (2 by default). The manual
reward key plays one pulse. A delivery stops whatever the session is playing
and starts the new buffer:

```matlab
signal1 = repmat([ones(100,1)*expsetup.ni_daq.reward_voltage; zeros(300,1)], n_pulses, 1);
stop(ni.session_reward);
preload(ni.session_reward, signal1);
start(ni.session_reward);
```

**2. Analog train, closed-loop variant.** The same path with 100 samples low
instead of 300, inside a `try`/`catch` that prints a warning:

```matlab
signal1  = repmat([ones(100,1)*expsetup.ni_daq.reward_voltage; zeros(100,1)], n_pulses, 1);
try
    stop(ni.session_reward); preload(ni.session_reward, signal1); start(ni.session_reward);
catch err
    warning('Reward delivery failed: %s', err.message);
end
```

**3. Digital line, a small class.** A separate task family drives a syringe
pump from one digital line. Construction writes 1 ("primed"); a reward writes
0; the line is written back to 1 only once 100 ms have passed since the
reward:

```matlab
write(obj.d,1);            % constructor: idle high
write(obj.d, 0);           % give_rew
if obj.state == 0 && (GetSecs - obj.rew_time)*1000 > obj.rew_gap   % prime_rew, rew_gap = 100
    write(obj.d,1);
```

**4. Digital line, a utility for the same pump.** The opposite polarity:

```matlab
write(d,1); pause(.05); write(d,0); pause(.05);
```

So the two pieces of code that drive the same kind of pump disagree about
which level is active. The polarity of a digital pump line is a fact of the
pump and its wiring, and nothing in the code settles it.

**5. An earlier Python implementation.** The same analog waveform (5 V,
200 ms high, 200 ms low, 2 pulses, 1000 Hz, channel range 0–10 V) written as
a finite hardware-timed task and waited for; a failure prints a warning.

**Bookkeeping.** The main task logs a reward's size as `n_pulses*0.02` "ms"
and `n_pulses*0.06` "ml". Neither describes the buffer (100 ms per pulse),
and neither is a measurement.

## Comparison

Each difference from alhazen is marked:

- **configuration** — alhazen reproduces it when configured to;
- **missing capability** — alhazen could not do it before this change (and
  whether it can now);
- **apparent legacy defect** — the legacy behavior looks unintended, and
  alhazen deliberately does not copy it;
- **unknown, needs rig** — cannot be settled without the hardware.

### Waveform and timing

| | Waveform | Timing source | Difference from alhazen |
|---|---|---|---|
| Legacy analog, main | per pulse 100 samples at 10 V, 300 at 0 V; × `n_pulses` (2; manual key 1) | device sample clock, 1000 Hz, finite buffer | **configuration**: `voltage: 10.0`, `RewardPulses(n, pulse_ms=100, inter_pulse_ms=300)` writes the same buffer, sample for sample |
| Legacy analog, closed loop | per pulse 100 samples at 10 V, 100 at 0 V | same | **configuration**: `inter_pulse_ms=100` |
| Legacy digital class | one edge to 0 per reward; back to 1 no sooner than 100 ms later, whenever the task next calls `prime` | software (two separate calls; the active time is however long the task takes to call back) | **missing capability**, now added as `output: digital`. alhazen's pulse has a set width (`pulse_ms`); the legacy active time was not controlled. **Unknown, needs rig**: whether the pump acts on the edge or on the level, and so whether the width matters |
| Legacy digital utility | 1 for 50 ms, then 0 for 50 ms | software (`pause`) | **configuration**: `active_level: high`, `pulse_ms: 50`, `inter_pulse_ms: 50` |
| Earlier Python | per pulse 200 ms at 5 V, 200 ms at 0 V; × 2 | device sample clock, 1000 Hz, finite | **configuration**: these are alhazen's defaults (`voltage: 5.0`, `RewardPulses()`) |
| alhazen `NidaqReward` | `build_reward_waveform`: per pulse `pulse_ms` at `voltage`, `inter_pulse_ms` at 0 V; one more 0 V sample if the buffer would end high | device sample clock, 1000 Hz, finite; channel opened for 0–10 V | — |
| alhazen `NidaqDigitalReward` | per pulse `pulse_ms` at the active level, `inter_pulse_ms` at idle | device sample clock when the line accepts one (asked at open, verified, never started); otherwise software, with the reads either side of every edge kept | — |
| alhazen `DatapixxReward` | TTL gate on a DATAPixx3 digital or analog output at the declared polarity | the DATAPixx3's own schedule | not an NI-DAQ path; see [DATAPixx3 reward](datapixx-reward.md) |

### Idle level, cancellation, failure

| | Idle and final level | A request while one is running | A failure |
|---|---|---|---|
| Legacy analog (both) | buffer ends with zeros; nothing writes 0 V at start-up, after an error, or at exit | `stop()` then `start()`: the running train is cut wherever it is and the new one starts | main task: an error ends the task with the output wherever it was. Closed loop: a warning, and the trial is recorded as unrewarded even though part of the train may have played |
| Legacy digital class | 1 at construction; nothing at exit | a second reward while the line is at 0 writes 0 again: no new edge, and it prints "reward failed! not primed..." | none handled |
| Legacy digital utility | 0 after each pulse; whatever the line was before the first | not applicable (blocking) | none handled |
| Earlier Python | buffer ends with zeros | blocking: one at a time | a printed warning |
| alhazen `NidaqReward` | buffer always ends at 0 V; 0 V written in a fresh task after any fault and at close | never reached concurrently: `QueuedReward` serialises | before the train can have started: `RewardError`. After: 0 V forced, `RewardUncertainError` |
| alhazen `NidaqDigitalReward` | idle written at open (the line is not armed if that fails), at the end of every train, after any fault or abort, at close, and at interpreter exit | same queue | same two errors; the idle write's outcome is in the error and the record |
| alhazen `QueuedReward` | — | the train on the line is **never cut short**; a later request waits and is then delivered whole. The manual key cancels drops still waiting, not the running train | an uncertain delivery latches the queue: everything waiting is cancelled, every new request is refused without touching the line, until the operator resets the fault |

Differences:

- Cut-and-restart on a new request: **apparent legacy defect**, deliberately
  not copied. A train cut part-way delivers an unknown fraction of a reward
  that was already recorded as given. alhazen finishes the first and then
  plays the second, so both are delivered as recorded. The visible
  consequence: two rewards requested close together take the sum of their
  lengths, where the legacy rig would have taken the second's length from
  the moment it was requested.
- No 0 V or idle write after an error or at exit: **apparent legacy defect**.
- A failure that only warns, with the trial recorded as unrewarded:
  **apparent legacy defect**. alhazen records such a delivery as uncertain
  (`rewarded` is unknown, `REWARD_FAILED` with `uncertain=True`), never as
  "nothing delivered", and stops rewarding until the operator has looked.
- Digital polarity: **unknown, needs rig**. The two legacy sources disagree,
  so alhazen has no default: `active_level` must be stated.
- Whether the legacy pump needs 100 ms at idle before it accepts another
  pulse, or the 100 ms was a guess: **unknown, needs rig**. alhazen takes it
  as a required setting (`rearm_ms`).
- Whether a given device can clock its digital line: **unknown, needs rig**.
  On many NI devices only one port is clocked. alhazen asks the driver at
  open and records which timing was used.

### Bookkeeping

| | What is recorded |
|---|---|
| Legacy | `n_pulses*0.02` "ms" and `n_pulses*0.06` "ml" per trial, constants unrelated to the buffer; one software timestamp |
| Earlier Python | nothing beyond the call |
| alhazen `RewardPayer` | the pulses commanded; `rewarded` true, false or unknown; `REWARD`, `NO_REWARD`, `REWARD_FAILED`; the delivery's id |
| alhazen `RewardTrace` | requested, queued, dispatched, returned; the interval the output command was issued in and the interval its end was seen in; for the NI-DAQ backends an `output` block: what timed the train, its pulse count, widths and gaps, the level last commanded, and for a software-timed train each pulse's rise and fall |
| alhazen calibration | µL per pulse, measured into a beaker for one pulse width at one spacing on one line (`<rig>.reward.yaml`) |

- The legacy constants: **apparent legacy defect**, not copied. alhazen
  reports a volume only from a measurement (Measure rig, Juice per pulse) of
  the same pulse width, spacing, line and settings.
- None of alhazen's records is a measurement of the pump or of fluid. They
  are the commands and the driver's answers.

## Configuring the analog line as the legacy rig did

In the rig file:

```yaml
devices:
  reward:
    backend: nidaq
    device: Dev1        # the device's name in NI MAX
    channel: ao0
    voltage: 10.0
```

and the task's reward as `n_pulses`, `pulse_ms: 100`, `inter_pulse_ms: 300`
(main task) or `inter_pulse_ms: 100` (closed-loop variant). The buffer is
then the legacy one exactly, for any `n_pulses`.

`voltage` must be above 0 V and at most 10 V, the range the channel is
opened for. A value outside it is refused when the line is opened, before
anything is written.

Existing rig files are unaffected: `output` defaults to `analog`, and an
analog line's calibration identity is what it was.

## The digital line

```yaml
devices:
  reward:
    backend: nidaq
    output: digital
    device: Dev1
    channel: port0/line0   # one line, as wired
    active_level: low      # or high — there is no default
    pulse_ms: 50
    inter_pulse_ms: 100
    rearm_ms: 100
```

Every field is required. None has a default, because each one, if wrong,
either runs a pump when it should be stopped or fails to run it:

| Field | Meaning |
|---|---|
| `device`, `channel` | the line, `port<N>/line<M>`. Recorded as `Dev1/port0/line0` |
| `active_level` | `high`: the line rests LOW and a pulse is HIGH. `low`: the line rests HIGH and a pulse is LOW |
| `pulse_ms` | how long the line is held at the active level for one pulse |
| `inter_pulse_ms` | how long the line rests after every pulse, the last included |
| `rearm_ms` | the least time the line must rest before another pulse. `inter_pulse_ms` must be at least this |

`voltage` does not apply and is refused. The four timing and level fields are
refused on an analog line and on a DATAPixx3 gate.

Behavior:

- **Open.** The idle level is written first. If that write fails the line is
  not armed and the session does not start.
- **Timing.** At open, a finite sample-clocked task on the line is
  configured and verified, never started, and nothing is written. If the
  driver accepts it, each train is one buffer played by the device's clock at
  1000 Hz (`timing: hardware`). If not, each edge is a write and each width a
  wait in the reward worker thread (`timing: software`); the record then
  carries, for every pulse, the clock reads either side of the rising and
  the falling write.
- **The pulse is the rig's.** A reward whose `pulse_ms` or `inter_pulse_ms`
  differs from the rig's is refused before anything is written. The task's
  reward therefore states the same two numbers as the rig, and chooses
  `n_pulses` (or `volume_ul`, which the calibration turns into a count).
- **Re-arm.** A delivery that follows a fault or an abort sooner than
  `rearm_ms` after the last falling edge waits out the difference.
- **End.** Every train ends at idle. After any fault, abort or interrupt
  the idle level is written again in a fresh task, and whether the driver
  accepted that write is in the error and in the record
  (`final_level: idle (HIGH)` or `unknown`).
- **Close and exit.** `close` writes idle. If the interpreter exits without
  `close`, an exit handler writes idle.
- **Queue, latch, trace, calibration.** The same as the analog line. A
  calibration made on a digital line is valid only for that line at that
  `active_level` and `rearm_ms`; an analog calibration is never used for a
  digital line.

What this cannot do: a killed process, a lost USB link, an unplugged device
or a power cut runs none of the code above, and a line can then stay at the
active level. A pump driven by level rather than by edge needs its own
limit (a volume or time limit set on the pump, or a hardware interlock).

## What happens when the outcome is uncertain

A delivery that fails after the train may have started is not known to have
been delivered, in part or whole. alhazen then:

1. writes 0 V (analog) or the idle level (digital) in a fresh task, and
   reports whether the driver accepted it;
2. raises `RewardUncertainError`; the trial's `rewarded` is unknown and a
   `REWARD_FAILED` event with `uncertain=True` is recorded;
3. never retries the delivery;
4. latches the reward queue: waiting rewards are cancelled, new ones are
   refused without touching the line, and the session shows the reward-line
   fault until the operator resets it after inspecting the pump.

A human session never opens the reward line at all, whatever the rig says;
that rule is unchanged.

## Bench run: Juice per pulse

Measure rig → Reward → **Juice per pulse** (`reward.volume`) runs a number
of deliveries of one profile into a beaker or a dummy load. Nothing is
written until the operator confirms the arm prompt at the rig, which names
the line, the level or voltage, and the plan. On a digital line the pulse
width and gap are the rig's and are not asked for.

The saved report (`detail` of the job's record) now also has:

| Key | Content |
|---|---|
| `counts` | `requested`, `started` (handed to the device) and `completed` (returned without error) deliveries |
| `deliveries` | per delivery: what was commanded; whether it completed, and the error if not; what timed it; pulse count, widths and gaps as read back from the buffer (hardware-timed) or measured between writes (software-timed); edge times for a software-timed train |
| `final_level` | the level the line was last commanded to: `0 V`, `idle (HIGH)`, `idle (LOW)`, or `unknown` when the safe write failed |
| `volume_ml` | the volume the operator entered; `null` when the run stopped early |

A run that fails part-way stops, is not retried, asks for no volume and
stores no calibration, as before.

## Rig test needed

None of these has been done. Each needs the device; the pump ones need the
pump with water and no animal.

| # | Step | Pass |
|---|---|---|
| 1 | Analog: scope on `ao0`. Configure 10 V, 100/300 ms, deliver 1, 2 and 4 pulses from Juice per pulse | each pulse 100 ms ± 1 ms at 10 V, 300 ms apart, correct count, 0 V before and after |
| 2 | Analog: repeat with 100/100 ms | same, 100 ms apart |
| 3 | Analog: set `voltage: 12` | refused before any output; scope stays at 0 V |
| 4 | Analog: unplug the device during a long train | the session shows the reward-line fault and stops rewarding; note what the output does (alhazen cannot command it) |
| 5 | Digital: with the pump disconnected, scope on the line; start a session or the bench job | line goes to the idle level at open and stays there |
| 6 | Digital: deliver 1, 2 and 4 pulses | pulses at the active level, of `pulse_ms`, `inter_pulse_ms` apart, ending idle. Note whether the record says hardware or software, and for software compare the recorded widths with the scope |
| 7 | Digital: settle the polarity. Read the pump's manual for its input; with `active_level` set accordingly, connect the pump | the pump is still at idle and runs only during pulses. If it runs at idle, stop, disconnect, and correct `active_level` |
| 8 | Digital: find the least `rearm_ms`. Deliver trains at decreasing `inter_pulse_ms` | every pulse produces one dispense; use the smallest value at which none is missed, with margin |
| 9 | Digital: quit mid-session from the operator's controls, and separately with Ctrl+C | line idle afterwards in both cases |
| 10 | Digital: kill the process during a pulse (task manager, or closing its terminal window); unplug the device during a pulse | record what the line and the pump do. alhazen cannot act here; this decides whether a hardware limit is required |
| 11 | Either: two rewards in quick succession (manual key during a reward) | two whole trains, one after the other, none cut short |
| 12 | Either: run Juice per pulse into a beaker on a scale | the report's counts match what was seen; the stored µL per pulse matches the weighed volume |
