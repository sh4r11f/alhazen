# Analog event pulses (backup trial markers)

Short voltage pulses on one NI-DAQ analog-output channel, played at named
task events so that a recording system which samples that channel has a
second copy of the trial markers, beside the
[digital event lines](nidaq-event-lines.md). Opt-in, off by default.

**Nothing here has been run on hardware.** No NI-DAQ device was available.
The code is written against the `nidaqmx` API and the NI documentation
cited below, and tested on a fake of the driver. What a rig must confirm is
listed [at the end](#bench-checklist); until it has been, treat every
statement about the device as unverified.

## What the legacy rig did

One NI-DAQ device carried two analog outputs: the reward on `ao0` (10 V,
1000 samples per second, 100 samples high and 300 low per pulse, see
[NI-DAQ reward](nidaq-reward.md)) and the backup markers on `ao1`.

| | Value |
|---|---|
| Channel | `ao1`, voltage output, 1000 samples per second |
| Level | 10 V, resting at 0 V |
| Trial start (the trial's first frame) | 30 samples |
| Trial end (after the frame loop) | 20 samples |
| Buffer written | one 0 V sample, the pulse, five 0 V samples |
| How | the output stopped, the buffer preloaded, the output started in the background |
| With a reward | the output was stopped before the reward was written: the two never overlapped |
| When | only on sessions with a recording and the backup markers switched on |

## Configuration

```yaml
devices:
  reward:
    backend: nidaq
    device: dev2
    channel: ao0
    voltage: 10.0
  analog_events:
    enabled: true          # false, or no section: no pulses, no device opened
    backend: nidaq         # or simulated
    device: dev2
    channel: ao1
    rate_hz: 1000
    voltage: 10.0
    pulses:
      trial_start: {event: FIRST_DISPLAY, samples: 30}
      trial_end: {event: LOOP_OVER, samples: 20}
    reward_wait_ms: 0      # optional
    max_start_delay_ms: 500  # optional
```

These are the legacy values. The event names are the task's own; the two
above are examples.

| Field | Meaning | Limits |
|---|---|---|
| `enabled` | plays pulses only when `true` | default `false` |
| `backend` | `nidaq`, or `simulated` (the same pulses on no device) | default `nidaq` |
| `device` | NI-DAQ device name | required; the name alone, no channel |
| `channel` | analog output | required; `ao<N>`; never the reward's channel on the same device |
| `rate_hz` | sample clock of the buffer | required; above 0 |
| `voltage` | level of a pulse | required; above 0 V, at most 10 V (the range the channel is opened for) |
| `pulses` | name → `event` and one of `samples` or `ms` | required, at least one; length above 0; `ms` must be a whole number of samples; one pulse per event; the event must be one the task declares |
| `reward_wait_ms` | how long a reward waits for a queued or playing pulse before the pulse is stopped | default 0 (stopped at once, as the legacy rig did); 0 to 1000 |
| `max_start_delay_ms` | a pulse held up by a reward for longer than this is not played | default 500; 0 to 10000 |

`device`, `channel`, `rate_hz`, `voltage` and `pulses` have no default: a
value that is right on one rig is wrong on the next. A rig file that breaks
a limit is refused when it is read, before anything is opened.

`--simulate` with `sync` among the simulated devices switches the backend
to `simulated`, with the event lines.

## Sharing the device with the reward

**What the driver does.** On NI multifunction devices (60xx, 61xx, 62xx,
63xx; PCI, PCIe, PXI and USB) there is one hardware-timed analog-output task
per device, because the analog outputs share one timing engine; a second
hardware-timed task started while one runs is refused with error -50103
("the specified resource is reserved"), also when the two tasks use
different channels. A CompactDAQ chassis likewise runs one hardware-timed
analog-output task at a time, and one C Series output module cannot be used
by a hardware-timed and a software-timed task at once. Sources: NI,
"Number of Parallel DAQmx Tasks on NI Multifunction Devices"; "Error -50103
When Using NI-DAQmx"; NI-DAQmx manual, "Timing Considerations for C Series
Devices". An analog output keeps its last value when its task is stopped or
cleared (NI, "DAQ Device Continues to Output Voltage or Current After
Closing Device Session").

So a marker buffer on `ao1` and a reward train on `ao0`, both timed by the
device's clock, cannot run at once: left alone, whichever started second
would fail, and that could be the reward.

**What alhazen does.** The two stay separate tasks, as on the legacy rig,
and never run at once. Every use of the device's analog outputs by the
markers and by an analog reward on the same device (trains and 0 V writes
alike) takes one gate, which one side holds at a time.

The gate is not handed over on a timer. The marker side gives it back only
after its driver calls have returned and every task it opened has been
closed without error, which is when the driver's documentation says the
task's resources are released. alhazen cannot see the device's reservation
itself, so "the one close call a task gets returned without error" is the
evidence it goes by.

A close that raises is never retried and never taken back. In `nidaqmx`
(1.6.0, the version pinned here) `Task.close` drops the task's handle even
when the driver's clear failed, and a second `close` on the same object
only warns and returns; that return says nothing about the device. So the
first failed close of a marker task is a fault for the rest of the session
(below), whatever any later call returns.

| Order | What happens |
|---|---|
| Reward asked for while a pulse is queued or playing | the reward waits for the pulse for `reward_wait_ms`. When that has passed (at once, by default) the pulse is told to stop; it is stopped, its channel written to 0 V and its tasks closed, and then the reward starts. A pulse asked for before the reward and not yet started is dropped. Both are recorded `stopped_for_reward` (the dropped one with no `write_started`), and neither is played after the reward |
| Pulse asked for while a reward plays (after the reward told the markers to stop) | the pulse waits for the reward to end and then plays; its record shows how late it started (`waited_s`). Held up for more than `max_start_delay_ms`, it is not played (`skipped`) |

**A pulse at the end of a trial and that trial's reward.** A pulse asked
for as a trial ends and the reward for that trial are asked for within
microseconds of each other, pulse first. What happens is decided by
`reward_wait_ms` and by nothing else; no trial event waits for a pulse.

| `reward_wait_ms` | The pulse | The reward |
|---|---|---|
| 0 (default; the legacy rig stopped the marker before a reward) | cut at whatever sample it had reached, or, if its buffer had not started yet, not played at all. It is never played after the train: an end marker there would be a stale one. The legacy rig did the same (it stopped the marker output before the reward and did not write the pulse again) | not held: starts after the stop, 0 V write and close calls, if any |
| at least the pulse's buffer (`samples` + 6, in ms at 1000 Hz) plus a few ms | plays out whole | later by what was left of the pulse and the calls that end it: at most 26 ms plus those calls for a 20-sample pulse at 1000 Hz |

The time each reward was held is in its own record (the reward's
`requested` to `hardware_start`), and the session's closing log line for
the markers gives the longest. In the tests, against a fake driver whose
calls take no time, a reward asked for right after a 20-sample pulse with
`reward_wait_ms: 100` was held between 26 and 100 ms; on a device the
driver calls add to that, by an amount not measured here.

**The bound on a reward, and what happens past it.** A reward is held for
at most `reward_wait_ms` + 250 ms. The 250 ms is what a pulse is given,
once told to stop, to stop its buffer, write 0 V and close its tasks. If
the gate has not come back by then, or a marker task could not be closed at
any time, the device is in a state alhazen cannot vouch for: a marker call
may still be in the driver, or the analog output may still be reserved.
Then:

- the reward is **not started**. Nothing is written for it, so it cannot
  collide with the marker and cannot be half delivered. It fails with
  `AnalogOutputFaultError`, a reward error that says nothing was written;
- it is not retried, and every later reward on that output is refused the
  same way, at once. The session stops on the reward error like on any
  other reward fault;
- no further pulse is played;
- **nothing more is opened or written on the device's analog outputs in
  that session, not even 0 V**: not by the markers, not by the reward at
  close, not at abort or interpreter exit. A write on a device that another
  call may still be using could collide with it or wait behind it, and
  would prove nothing about the line. A marker call that comes back late
  finishes the call it was in and writes nothing after it;
- the log says, as errors, that the level of **both** lines (the marker
  channel and the reward channel) is **not verified**, at the fault and
  again for each line at close;
- closing down is bounded: about 1.5 s when a marker call is still in the
  driver, no wait when a close had failed.

**What the operator does then.** Treat both lines as possibly active:
check the valve and the marker channel by hand (a meter or the scope),
power-cycle or reset the device before the next session, and report the
device model and the logged error. Software cannot make this safe: only a
hardware cut-off on the valve (a watchdog or interlock on the valve
driver, a normally closed valve on its own supply) covers a driver that
does not answer, as it covers a killed process or a lost cable. A rig
without one should not run a reward and the markers on one device
unattended.

On a session with no such fault, both lines are written to 0 V at close as
before.

So a marker cannot cost a reward silently and cannot make one run against
it; what a marker fault that leaves the device in doubt does cost is the
rest of the session, loudly. A marker call that fails but whose task
closes (the ordinary failure: a refused write, an unplugged device that
still answers the close) leaves the gate usable, and the next reward is
delivered once, as usual.

**Not covered.** The gate guards the markers' tasks. A *reward* task whose
own close fails is handled as on every rig (the reward's fault latch and
its 0 V write in a fresh task); it does not fault the gate, so a pulse
after it may be refused by the driver, which is recorded as a failed pulse.

A single task owning both channels was the alternative. It was not chosen:
every reward buffer would then also write the marker channel and every
marker the reward channel, so a fault in the markers would be a fault in the
reward task, and the reward's existing behaviour (its own task per train,
its fault latch and 0 V write) would have had to change for every rig.

A reward on another device, a digital reward line or a DATAPixx3 reward
shares nothing with the markers and takes no gate. A reward object handed
to `build_session` that is on the same device's analog outputs and has no
`ao_gate` attribute to take the gate with refuses the session before either
output is used.

## A task that must not play them

The pulses belong to the rig file, so every task run on that rig plays them
on the events they name. A task for which that is wrong sets
`analog_event_pulses = False` on its `Task` class: for its sessions the
output is not opened, nothing is played and no `ANALOG_EVENT_OUTPUT` row is
written, on the same rig file.

## Failures

A pulse that fails never stops the session and never raises into the task.
It is logged as an error, recorded as an `ANALOG_EVENT_OUTPUT` row with
`status: failed` and the reason, and counted in the summary logged at the
end of the session (a warning when any pulse was not `completed`). The next
pulse is tried as usual. After a failure the channel is written to 0 V; if
that fails too the row says `final_level: unknown`.

The one exception is above: a marker task that cannot be closed, or a
marker call that does not return while a reward is due. The pulse is still
only recorded as failed, but the reward that needs the device is refused,
and that stops the session.

Two things are refused before the session starts, while nobody is in the
chair: `nidaqmx` missing, and a channel that cannot be written to 0 V when
it is opened.

## What is recorded

One `ANALOG_EVENT_OUTPUT` row in `events.csv` per pulse asked for, played
or not. Its own `t` is when the row was made; the payload carries:

| Key | Content |
|---|---|
| `name`, `event`, `channel`, `samples` | which pulse, the event that asked, where, how long |
| `status` | `completed`, `stopped_for_reward`, `skipped` or `failed` |
| `timing.requested` | the event's time (a flip time for an event emitted on a flip) |
| `timing.queued` | when the request was handed to the worker |
| `timing.write_started` | `{not_before, not_after}`: clock reads either side of the call that started the buffer; `null` if it never started |
| `timing.completed` | the read after the buffer was seen played out, or was stopped |
| `waited_s` | how long the pulse waited for a reward to end |
| `final_level` | `0 V`, or `unknown` |
| `note` | why it was stopped, skipped or failed |

All times are on the session clock and are times of commands and driver
reports, not measurements of the channel. A row is written at the first
event after its pulse ended, so it can sit a few rows below the event that
asked for it; `trial_index` and `timing` are the pulse's own. The last
trial's pulses are waited for (5 s at most) before the tables are written.

## 0 V at rest

The channel is written to 0 V when it is opened, after a pulse that was
stopped or failed, on abort and at close; a pulse that plays out ends on its
own five 0 V samples. An interpreter exit without a close (an unhandled
error, Ctrl+C) writes 0 V too.

A killed process (task manager, `kill -9`, power loss, a lost USB link)
runs none of this. The driver then stops the task and the channel keeps the
sample it had reached, which is 10 V if the kill landed inside a pulse; it
stays there until the next session opens the channel and writes 0 V, or the
device is reset. alhazen cannot act on that case.

## Bench checklist

None of these has been done. Each needs the device and an oscilloscope on
the marker channel; the last two need the recording computer.

| # | Step | Pass |
|---|---|---|
| 1 | Scope on the marker channel. Start a session | 0 V from the moment the session opens the device |
| 2 | Amplitude: trigger on a pulse | `voltage` (10 V), flat top |
| 3 | Width: measure the start and the end pulse | `samples / rate_hz` each (30 ms and 20 ms), within one sample |
| 4 | Rest level: look between pulses and after the last one | 0 V, no residual level |
| 5 | Count over 20 trials | one start and one end pulse per trial; the session's summary line agrees |
| 6 | Second probe on the reward channel; run rewarded trials | no reward train missing, cut or doubled; no overlap of a pulse and a train; note the gap between the end pulse and the train |
| 7 | Give a manual reward at the moment a trial starts | the reward is whole; the pulse is cut and returns to 0 V, or follows the reward; `events.csv` says which |
| 7a | Check what stops the valve if the software cannot (interlock, watchdog, valve supply) | there is one, and it was tried |
| 8 | Read `session.log` after a session | no -50103, no "analog output fault" and no other DAQ error; if there is one, stop and report the device model |
| 8a | Time the gap between asking for a reward and its train with a pulse just before it, for the `reward_wait_ms` in use | within the bound above; note the driver's share |
| 9 | Quit mid-trial from the operator's controls, and with Ctrl+C | 0 V afterwards |
| 10 | Kill the process during a pulse; unplug the device during a pulse | record what the channel does and how long it stays there. This decides whether the recording must tolerate a stuck-high channel |
| 11 | Unplug the device mid-session with the pump disconnected | the session goes on; failed pulses are in `session.log` and `events.csv` |
| 12 | On the recording computer: record the channel during 20 trials | every pulse is present at the expected amplitude and width at the recorder's sample rate, and the decoded start and end times agree with the digital event lines |
| 13 | On the recording computer: compare each pulse's rising edge with `timing.write_started` | a stable offset; note its size and spread |
