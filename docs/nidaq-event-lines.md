# NI-DAQ event lines into the recording

How alhazen marks task events on NI-DAQ digital lines that a recorder
samples (for example the NI stream of SpikeGLX), what a legacy
MATLAB/Psychtoolbox rig did on the same lines, and how to configure alhazen
to do the same.

**Nothing here has been run on hardware.** The NI-DAQ code is written
against the `nidaqmx` API and tested on a fake of it. What a rig must
confirm is listed [at the end](#rig-test).

## What the legacy rig did

Three digital output lines (`Port0/Line0:2`) were opened once per session as
one output word. An event was a **line index**, 1-based, not a binary code:
event 1 is line 1, event 2 is line 2. Only lines that exist can be used: the
"trial end" code 5 of that configuration cannot be written to three lines.
Every write was one software-timed scan of the whole word, made after the
flip returned.

Two encodings were in use on those lines.

| | Main task framework | Closed-loop task |
|---|---|---|
| Shape | **Level**: a line goes HIGH and stays HIGH | **Pulse**: one line HIGH, a hold, all lines LOW |
| Trial start | line 1 set at the trial's first flip, left HIGH | a pulse on line 1 |
| Stimulus / condition | the condition's line (2..) also set at target onset, left HIGH | a pulse on line 2 right after the stimulus flip |
| End | all lines written LOW at the end of the trial | each pulse ends itself, 5 ms nominal |
| Host times logged | none | rise and fall of each pulse |

In the level encoding the lines accumulate within a trial (line 1, then
line 1 and a condition line) and one write clears them all.

## What the recorder needs to decode each

- **Pulses.** Each event is a rising edge on its line. The pulse must be at
  least a few samples of the digital stream wide, and two pulses on one line
  need LOW samples between them, or they read as one. The fall carries no
  information.
- **Levels.** The event is the rising edge; the line then stays HIGH. A
  second event on a line that is already HIGH is invisible, so a level line
  marks one event per trial, and the trial end is the falling edge of line
  1 (all lines fall together). A decoder that counts HIGH samples, or that
  expects a fixed pulse width, misreads this encoding.
- **Both.** The decoder must know which bit of the recording's digital word
  each line is wired to. alhazen never assumes it: see `sync.lines` and
  `sync.recorded_bits` below.

## What alhazen does by default (unchanged)

`sync.backend: nidaq` with `sync.event_lines: {EVENT: line}` opens one task
per line and, for each mapped event, writes HIGH, sleeps `pulse_ms` and
writes LOW **on the thread that emitted the event**, which is the frame
loop. A 5 ms pulse is about 60% of a frame at 120 Hz, and two events of one
flip are two pulses one after the other. There are no levels and the write
times are not recorded. Existing rig files keep exactly this.

## Worker output (opt-in)

```yaml
devices:
  sync:
    backend: nidaq
    output: worker
    pulse_ms: 5.0
    # Every line this rig drives, in word order, each with the bit of the
    # recording's digital word it is wired to, or null if it is not recorded.
    lines:
      Dev1/port0/line0: 0
      Dev1/port0/line1: 1
      Dev1/port0/line2: 2
    # Pulses: event -> line (as before).
    event_lines:
      STIM_ON: Dev1/port0/line1
    event_pulse_ms:            # optional, per event
      STIM_ON: 5.0
    # Levels: the event sets the line HIGH; a clear_on event takes it LOW.
    event_levels:
      TRIAL_START:
        line: Dev1/port0/line0
        clear_on: [TRIAL_END]
    recorded_bits:
      STIM_ON: 1
      TRIAL_START: 0
```

(`Dev1` and the bit numbers are placeholders: state the rig's own.)

- All lines are opened once as **one task**; every write is the whole word.
- The caller only enqueues. One **output thread** writes the words in the
  order they were queued, so an event costs the frame loop microseconds
  whatever the pulse width.
- The events of **one flip are one word**: lines that mark the same flip
  change in the same write.
- A pulse falls `pulse_ms` after its rise was written, and its line then
  stays LOW for one more pulse width before it may rise again. Two pulses
  asked for too close together on one line are therefore two pulses in the
  recording, the second one late (and the outputs queued behind it wait).
  The low time counts from the write that lowered the line, so a worker
  that reaches a fall late still writes the fall first and the next rise a
  full width after it.
  Lines that are free are not held up.
- **Timing is software.** The choice is recorded (`timing:
  software_worker` in every `SYNC_OUTPUT` row and in the log at open).
  Hardware-timed digital output (a sample-clocked buffer) is **not
  implemented**, and no device is asked whether it supports one.
- A **failed write stops the session**, as before. The worker keeps the
  error and writes nothing more; the session thread raises it at its next
  event, its next flip, at the trial's end, and at teardown.

### What is refused at config load

`sync.lines` missing, a line that is not `<device>/port<N>/line<M>`, lines
on two devices, two lines on one recorded bit; an event on a line not in
`sync.lines`; a level with no `clear_on`, or that clears itself; a line that
carries both a pulse and a level, or two levels; an event that is both;
a recorded line whose event is missing from `recorded_bits` or has another
bit there; two events sharing a recorded line (they cannot be told apart in
the recording; an unrecorded line may be shared); worker settings without
`output: worker`; the DATAPixx backend or `sync.visual_trigger` with it.
Event names are checked against the experiment when the session is built.

### Reproducing the legacy encodings

Level encoding (main framework), with the experiment's own event names for
the first flip and the target onset:

```yaml
event_levels:
  FIX_ON:    {line: Dev1/port0/line0, clear_on: [TRIAL_END]}
  TARGET_ON: {line: Dev1/port0/line1, clear_on: [TRIAL_END]}
```

This writes `100`, then `110`, then `000`, the last as one write. A
condition-dependent line needs one event name per condition, each with its
own line: alhazen maps event names to lines and does not compute a line
from a trial's value.

Pulse encoding (closed loop): `pulse_ms: 5.0` and the events in
`event_lines`.

Differences from the legacy code, on purpose: the level is cleared by the
`TRIAL_END` event, which alhazen emits after the blank flip that ends the
trial, not at the end of a MATLAB loop; and the pulse hold is the worker's
sleep, not the frame loop's.

## The record: `SYNC_OUTPUT`

Every output becomes one `SYNC_OUTPUT` row in the run's events table:

| key | meaning |
|---|---|
| `kind` | `pulse`, `level_on`, `level_off` |
| `lines`, `events` | the lines of the output and the events that asked for it |
| `event_t` | the event's own time: the flip's timestamp for a visual event |
| `t_rise`, `t_fall` | session clock when the write that made the edge returned; null if not written |
| `rise_write_ms`, `fall_write_ms` | how long that write call took |
| `delay_ms` | first edge minus `event_t` |
| `pulse_ms` | the width asked for (pulses) |
| `timing` | `software_worker` |
| `note` | why no edge was written, when none was |

The row's own `t` is when the row was made, later than the edges. Rows are
made on the session thread at the next event or flip; `TRIAL_END` waits for
the trial's outputs (a pulse width at most, with the screen already blank),
so a trial's rows precede its `TRIAL_END`. An output asked for between
trials after the last `TRIAL_END` of a run is written to the lines but may
miss the events table.

## Which item: a strobed code word (opt-in)

An event line carries an event's *name*, so every `STIM_ON` of a session is
the same pulse in the recording. Which item each one was is recovered offline
by order from the session's presentation table
([`verify-recording --presentations`](spikeglx-verification.md#which-item-recovery-by-order)),
and that needs no line beyond the event's own. A rig with spare lines can
also write the item's code beside the pulse, so the recording itself says
which item it was and the two can be checked against each other.

```yaml
sync:
  backend: nidaq
  output: worker
  pulse_ms: 2.0
  lines:                       # every line, with its recorded bit
    Dev1/port0/line0: 0
    Dev1/port0/line1: 1
    Dev1/port0/line2: 2
    Dev1/port0/line3: 3
    Dev1/port0/line4: 4
    Dev1/port0/line5: 5
  event_lines:
    STIM_ON: Dev1/port0/line0
    STIM_OFF: Dev1/port0/line1
  code_word:
    lines:                     # the word, least significant bit first
      - Dev1/port0/line2
      - Dev1/port0/line3
      - Dev1/port0/line4
    strobe: Dev1/port0/line5   # optional
    events:
      STIM_ON: code            # the payload key written with this event
    pulse_ms: 5.0              # optional; default: sync.pulse_ms
    holdoff_ms: 5.0            # optional; default: the word's pulse width
```

What it does:

- **What is written.** The integer under the named payload key of the named
  event (`code` of `STIM_ON`: positive, unique to the item within the
  session, 0 for "no item"). Bit *k* of the value is the *k*-th line of
  `code_word.lines`. A set bit is a HIGH pulse; a clear bit stays LOW.
- **One write.** The word's lines, the strobe and the event's own pulse are
  raised by the same driver write that the worker makes for that flip, so
  the frame loop does not wait for it. On one NI port the lines change
  together; across ports, or on a device that updates lines one at a time,
  they may not, and the bench check below is what tells you.
- **Strobe.** The strobe line rises with every word, the word 0 included,
  and falls with it. Without one, the event's own line is what says when to
  read, so an event that writes a word must then have a line in
  `event_lines` (refused at config load otherwise).
- **Minimum width.** Every line of a word is HIGH for at least
  `code_word.pulse_ms`. As for any pulse, the hold is a software sleep and
  overshoots.
- **Hold-off.** After a word falls, *every* code line and the strobe stay
  LOW for at least `holdoff_ms` before the next word rises, whichever lines
  that word uses. Two words can therefore never overlap into their union. A
  word asked for sooner waits (its `delay_ms` shows it), and with it the
  event pulse of the same flip.
- **Overflow.** `n` code lines carry 0 to 2ⁿ−1. A value outside that, or
  one that is not a whole number, raises `SyncError` on the session thread
  before anything is written, the event's own pulse included: a truncated
  word would name another item. An event whose payload has no such key
  writes 0 and says so on the record (`word_note`).
- **One word per flip.** Two events of one flip that ask for different
  words are refused.
- **Recorded bits.** The decoder reads each code line and the strobe on the
  bit `sync.lines` states for it, as it does for event lines. A code line
  with a `null` bit is written but cannot be decoded, and the report says so.

Refused at config load: a word without `output: worker`; a code or strobe
line missing from `sync.lines`; a line that is both a code line and an
event's line; the strobe among the code lines; no strobe and an event with
no line; `SYNC_OUTPUT` as the event.

The word's output is its own `SYNC_OUTPUT` row, beside the event pulse's,
with three more keys: `word` (the value written), `holdoff_ms`, and
`word_note` when the payload had no code.

The session builder checks `code_word.events` against the task's event
schema, like `event_lines`.

**DATAPixx.** The visual trigger (`sync.visual_trigger`) is unchanged: its
word still carries event bits and the trial number, not a payload value.
Adding one was not small: the trigger schedules its word before the flip,
from the names of the events queued on it, and the engine's pre-flip hook
does not carry their payloads. On a DATAPixx rig, items are recovered by
order.

## Timing, and what it does not tell you

A visual event is queued on a frame and emitted **after the flip that shows
it**, stamped with the flip's timestamp (the session clock read once when
`flip()` returned). Its line is written after that, so the mark trails the
flip by `delay_ms`: the queue hand-off, the thread wake-up and the driver
write.

What remains uncertain:

- **Flip timestamp to photons.** The timestamp is when the call returned,
  not when the panel lit. The display's latency and where on the screen the
  stimulus is are not in it.
- **Write returned to edge.** `t_rise` is read after the driver call
  returns. The edge lies somewhere in the `rise_write_ms` before it, plus
  whatever the driver and device add that the host cannot see.
- **Thread scheduling.** The worker is a thread of the Python process. It
  can be delayed by the interpreter lock or the operating system; a delayed
  output shows as a large `delay_ms`, never silently.
- **Pulse width.** The hold is a software sleep and overshoots.

**A photodiode on the screen, recorded by the same recorder, is the ground
truth for visual onset.** The event lines say which event and roughly when;
alignment of neural data to stimulus onset should use the photodiode edge,
with the event line identifying it. `SYNC_OUTPUT` lets an offline check
compare host edge times with the recorded edges.

## Bench job: `sync.lines`

`alhazen measure` job `sync.lines` (worker output only, operator-confirmed)
writes a known sequence and the file `sync_bench_expected.json`
(`alhazen.devices.sync_bench_schema`):

1. on the k-th line of `sync.lines`, k pulses (which line is which);
2. pulses on the first line with the gap after each shrinking: 8, 4, 2, 1,
   0.5 and 0 pulse widths (how close two pulses can be and still be two);
3. every line in one write, twice (do they change together);
4. a level on the first line: set, held, cleared.

It measures nothing by itself. The file holds, per event, the lines and the
host time of the rise and fall (seconds from the start of the bench; null
when that write did not happen), to compare with the recording.

## Rig test

Not done. On the rig, with the recorder sampling the lines:

1. **Wiring and bits.** Run `sync.lines`. Pass: line k shows exactly k
   pulses in part 1, on the bit `sync.lines` states, and no other bit moves.
2. **Polarity and idle state.** Pass: every line reads LOW before the
   sequence and after it; pulses are HIGH-going.
3. **Simultaneity.** Pass: in part 3 all lines rise in the same recorder
   sample or the next one, and fall likewise. If the lines are on different
   ports, note the skew.
4. **Minimum gap.** Pass: all pulses of part 2 are separate pulses in the
   recording. If the shortest are merged, raise `pulse_ms`.
5. **Pulse width.** Pass: recorded widths are at least `pulse_ms` and at
   least 3 recorder samples; note the overshoot.
6. **Host times against recorded edges.** Fit recorded edge times to
   `t_rise_host_s`. Pass: residuals within 1 ms after a linear fit, with no
   outliers; note the largest.
7. **Level.** Pass: part 4 is one rise and one fall, HIGH throughout.
8. **Frame timing.** Run a task with `output: worker` at the rig's refresh
   rate and the same task with sync off. Pass: no more late frames with it
   on; `delay_ms` in `SYNC_OUTPUT` under 1 ms at the median, and its largest
   value noted.
9. **Onset.** With a photodiode recorded: photodiode edge minus event-line
   edge per trial. Pass: a stable offset (note its median and spread); use
   the photodiode for onset.
10. **Failure.** Unplug the device mid-session. Pass: the session stops
    with a sync error and does not continue unmarked.

### Code word

Not done; nothing here has run on a device. The encoder is tested on a
recording writer and on a fake `nidaqmx` module only. On the rig, with
`sync.code_word` configured and the recorder sampling every line:

10. **Bit order and bits.** Emit codes 1, 2, 4, … (one line each). Pass:
    code 2ᵏ raises only the *k*-th code line, on the bit `sync.lines`
    states, and the strobe.
11. **Simultaneity.** Emit the largest code. Pass: all code lines, the
    strobe and the event line rise within one recorder sample of each other,
    and fall likewise. If they do not (lines on different ports), read the
    word a fixed number of samples after the strobe, and note the skew:
    `verify-recording` pairs a code line with an onset within 2 samples.
12. **Width.** Pass: every line of a word is HIGH for at least
    `code_word.pulse_ms` and at least 3 recorder samples.
13. **Hold-off.** Emit two different codes on consecutive frames at the
    rig's refresh rate. Pass: two separate words, every code line LOW
    between them for at least `holdoff_ms`, and the second word's `delay_ms`
    noted. If `pulse_ms + holdoff_ms` exceeds the shortest onset-to-onset
    interval of the task, shorten them.
14. **Overflow.** Ask for a code one above the largest. Pass: the session
    stops with the `SyncError`, and no line moved.
15. **Against the table.** Run a short session of a task with several items
    per trial and `alhazen verify-recording --presentations`. Pass: every
    word agrees with the presentation table.
16. **Frame timing with the word on.** As check 8, with `code_word`
    configured.
