# Live spikes and live analysis

*A neural stream read during the session, and the seam that lets a task
compute on it between trials. These are framework capabilities — any
experiment can use them; the worked example is the
[rf-mapping](https://github.com/sh4r11f/rf-mapping) experiment, which
turns them into live receptive-field maps.*

## The spike source: `devices.spikes`

`devices/recording.py` answers "where will the recording's files be
afterwards"; the spike source answers "what is the probe seeing right
now". One protocol (`SpikeSource`), one real backend, one simulated
sibling, a factory — the same shape as every device seam (architecture
§4):

```yaml
devices:
  spikes:
    backend: spikeglx
    host: 192.168.1.50     # the acquisition machine
    port: 4142             # SpikeGLX: Options > Command Server Settings
    stream: imec0          # imec<N>, obx<N>, or nidq
    channels: all          # or "0:383", "0:127,256:383", "5,9,12"
    fetch_interval_ms: 200
    threshold_sigmas: 4.5
    car: true              # needs ≥16 monitored channels; refused otherwise
```

A background thread fetches the stream, `alhazen.neural.detect` turns it
into threshold crossings (optional median common-average reference, a
moving-average high-pass, −kσ crossings against a robust noise estimate,
chunk-boundary-safe), and `alhazen.neural.timebase` places them on the
**session clock**. The consumer's contract is `drain()`: everything
detected since the last drain, plus `covered_until` — the session time up
to which detection is *complete*, so a consumer counting spikes in a
window can wait rather than silently undercount the newest events. The
batch also says what the source knows it did not get (see
[Gaps](#gaps-what-a-batch-says-it-did-not-get)). A
fault in the fetch thread re-raises from the next `drain()` on the
session's own thread: a silently dead stream would read as "the neurons
stopped responding", which is a scientific claim, not a connection
status.

**The clock mapping, honestly.** Live alignment is a minimum-offset
estimate over recent fetches — sub-millisecond on a lab LAN, a few
milliseconds worst case, drift bounded by a sliding window. Fine inside
the tens-of-milliseconds windows a live analysis counts in; not what a
spike-timing analysis should use. The offline path aligns with the TTL
pulses (`alhazen.analysis.sync`), as always.

**The SDK.** The `spikeglx` backend uses the official SpikeGLX-CPP-SDK
Python bindings (`sglx_pkg`), which ship with the SDK rather than on
PyPI — put its `Python/sglx_pkg` package on the rig's `PYTHONPATH` with
the built `SglxApi` library beside it. The backend names exactly this if
the import fails. `connect()` runs at session build and refuses a
SpikeGLX that is reachable but not acquiring; `alhazen check-rig` performs
the same connection and reports the stream, rate and channel count.

**The simulated sibling** runs the whole pipeline with no hardware. It is
a bus subscriber: when the configured stimulus event fires, each
simulated channel emits a Poisson burst scaled by the Gaussian distance
between the event's payload position (`x_dva`/`y_dva`) and that channel's
ground-truth receptive-field centre:

```yaml
devices:
  spikes:
    backend: simulated
    sim_channels: 6
    sim_respond_to: PROBE_ON        # validated against the task's events
    # sim_rf_centers_dva: [[-4.0, -3.0], [3.0, 2.0], ...]  # or auto-spread
    sim_rf_sigma_dva: 1.5
    sim_peak_hz: 120.0
    sim_baseline_hz: 3.0
```

Seeded and deterministic, which is what lets a test assert *known field
in, same field out* rather than "a map appeared". Simulate mode counts a
real spike source as hardware and refuses it, exactly as it refuses a
real tracker.

## Sorted streams: `backend: sorted_stream`

The `spikeglx` backend detects its own threshold crossings, so its rows
are *channels*. When a real-time spike sorter is already running, the
useful unit of analysis is a *unit*, and this backend subscribes to one:

```yaml
devices:
  spikes:
    backend: sorted_stream
    address: tcp://192.168.1.50:5556   # the sorter's ZeroMQ PUB endpoint
    fetch_interval_ms: 20              # how often the reader thread polls
    heartbeat_timeout_ms: 2000         # silence past this is a fault
```

Install the transport with `pip install 'alhazen-vision[zmq]'`; the
backend imports `zmq` lazily and names this extra if it is missing.

**Rows are units, and the row map only grows.** A unit first seen in the
tenth minute of a session gets a new row rather than renumbering the
existing ones, so a consumer's per-row history stays valid for the whole
session. `channel_ids` maps a row back to its unit id. A unit that spikes
before it has been announced still gets a row, because dropping it would
undercount the newest unit at exactly the moment it appears.

### The wire contract

The sorter is a ZeroMQ `PUB` socket; alhazen subscribes. Every message is
a multipart frame whose first frame is a JSON header. Three types:

```jsonc
// "units" — MUST be sent first, whenever the set changes, AND at least
// once a second thereafter even when nothing has changed.
{"type": "units", "unit_ids": [3, 9, 14], "labels": ["good", "good", "mua"],
 "sample_rate_hz": 30000}

// "spikes" — three frames: this header, then k int64 sample indices,
// then k int32 unit ids.
{"type": "spikes", "stream": "imec0", "covered_until_sample": 90300, "n": 2,
 "seq": 41}

// "heartbeat" — at least every 200 ms, so silence is distinguishable
// from a quiet brain.
{"type": "heartbeat", "covered_until_sample": 90600, "seq": 42}
```

Four rules the consumer enforces, each because the alternative fails
quietly:

- **The sample rate rides on `units`, which must be re-announced at least
  every 1000 ms.** Nothing can be placed on a clock without it, and a
  timebase built on a rate of zero would stack every spike at one instant.
  Announcing it once at startup is not enough, because *every* subscriber to
  a `PUB` socket joins a stream already in progress — `alhazen check-rig`
  always does, and a session's own source does whenever the sorter was
  started first. A contract met only by the first message would make a
  `FAIL spikes` on a perfectly healthy rig the normal outcome. So the
  announcement is periodic, and the consumer treats timed messages arriving
  before it as normal: it **holds** them, and places them once the rate
  arrives, so a late joiner loses nothing and nothing is placed on a clock
  that does not exist yet. A stream that publishes for **2000 ms** — two
  periods, so one announcement dropped by the socket is not a fault, and
  never less than this stream's own `heartbeat_timeout_ms` — while never
  announcing `units` is refused by name, as a sorter that never re-announced
  units. A rate that changes mid-session is refused too.

  *Why 1000 ms:* short against the 2000 ms default `heartbeat_timeout_ms`,
  so a joiner hears an announcement inside one silence budget and check-rig
  hears one, usually two, inside its own wait; long against the 200 ms
  heartbeat period, so re-announcing costs one message in five and a few
  tens of bytes a second. A sorter with a large unit set may send `labels`
  only when the set actually changes; `unit_ids` and `sample_rate_hz` are
  what the periodic message exists to carry.
- **`covered_until_sample` is on every timed message**, including
  heartbeats. It is what lets a consumer wait for a window to be complete
  instead of counting early, and a silent stretch must still make
  progress.
- **`seq` is optional but strongly recommended.** A `PUB` socket discards
  messages for a slow subscriber without telling either end, so a lost
  `spikes` message would otherwise just undercount a decoder's features.
  Given a sequence number, the source counts the gap, logs it, reports it
  in `describe()` and hands it to the consumer on the next batch (see
  [Gaps](#gaps-what-a-batch-says-it-did-not-get)); without one it says
  `drops undetectable (no seq)` and the batch says `gaps_known: False`,
  because "no drops seen" and "cannot see drops" are different claims. It
  must be a whole number that goes up by one per timed message.
- **`stream` names the SpikeGLX stream the sample indices count**
  (`imec0`), on `units` or on any timed message. Optional, and needed for
  the delay to be measured (below).
- **`n` must match the array frames.** A header disagreeing with its own
  payload is refused rather than truncated.

`alhazen check-rig` **listens** for this backend rather than only opening
the socket: a SUB socket connects successfully to an endpoint nobody is
publishing on, so a connect-only check would give a dead sorter a clean
bill of health. It waits for a `units` message — a *re-announcement*, since
it is a late joiner by construction — and reports the unit count, the
sample rate and the lag: the sorter's delay, measured as below, or
`lag unknown` and why.

### The sorter's delay

How far behind the acquisition the sorter's output is decides whether a
between-trials decode can finish in time. It is the time between a sample
being acquired and the sorter's `covered_until_sample` for it arriving
here. Two numbers that look like it are not, and are never reported as it:

- **The age of the last message.** The live timebase places the sorter's
  samples on the session clock by when its own messages arrive, so a sorter
  that is always 300 ms behind reads as 0 ms behind. (check-rig's `lag`
  used to be this; its record keeps the number as `message_age_ms`.)
- **A time the sorter stamps on its messages.** That is the sorter's word
  about itself, on the sorter's clock. The contract has no such field and
  one that is sent is ignored.

Measuring it takes the acquisition's own position, asked of the
acquisition:

```yaml
devices:
  spikes:
    backend: sorted_stream
    address: tcp://127.0.0.1:5556
    delay_reference:
      source: spikeglx      # SpikeGLX's command server
      host: 127.0.0.1
      port: 4142
      stream: imec0         # the stream the sorter's sample indices count
      poll_ms: 200
```

A separate thread asks SpikeGLX for the stream's sample count
(`getStreamSampleCount`) and reads the session clock on either side of each
query. That places the stream's sample clock on the session clock with
nothing from the sorter in it; the least-late query in a sliding window is
used, and its round trip is the uncertainty. Then
`delay = arrival of the message − acquisition of the sample it covers`,
both on the session clock.

The delay is **unknown**, with the reason, and no number is given, when:
no `delay_reference` is set (the default); the reference cannot be reached,
its bindings are missing, SpikeGLX is not acquiring or the stream has no
samples; its last reading is older than the message by three poll periods
(2 s at least); the sorter has not named its `stream` or names another; the
sample rates differ by more than 0.1%; or the sorter covers a sample the
acquisition had not reached (not the same sample count). A failing
reference never faults the spike source.

It is reported on every batch (`batch.delay`: `known`, `delay_ms`,
`uncertainty_ms`, `worst_ms` and the counts of messages measured and not
since the last drain, `reason`, `provenance`), in `describe()`, by
check-rig (`lag_ms`, `lag_uncertainty_ms`, `lag_provenance`, or
`lag_unknown_because`), and for the session in `session.json` under
`spikes.sorter_delay` (messages measured and not, min/median/max, the
reasons, the provenance).

Limits. The measurement assumes the sorter counts samples of the named
stream from the start of the same SpikeGLX run; that is the sorter's
statement, checked only so far as a sorter ahead of the acquisition is
refused. Where spikes are placed on the session clock is unchanged: they
are still placed by message arrival, so their session times are late by
about the delay's steady part. Not checked on hardware.

### Gaps: what a batch says it did not get

Every `SpikeBatch`, with or without spikes, carries:

- `gaps`: the gaps the source learned of since the previous drain. Each has
  a `kind`, the sample range (`start_sample`, `end_sample`) and the same on
  the session clock (`start`, `end`), and a `count` with its `unit`.
  - `dropped_messages` (sorted stream): `seq` skipped; the gap runs from the
    coverage of the last message heard to that of the next, and `count` is
    the number of messages missing.
  - `sequence_restarted` (sorted stream): `seq` went back or repeated;
    `count` is `None`, because how much is missing is not known.
  - `ring_buffer` (SpikeGLX): the recorder's buffer moved past the fetch
    cursor; `count` is samples.
- `gaps_known`: whether the source can see gaps at all. False, with
  `gaps_unknown_reason`, when the sorter sends no `seq` or stops sending
  it, before the first timed message or fetch, and for any source that
  does not speak of gaps. An empty `gaps` then means nothing.

A gap is handed over once. To ask about a window later,
`source.gaps_between(start, end)` returns every gap of the session touching
it, or `None` when gaps cannot be seen. `session.json` gets the totals
under `spikes` (`gaps_known`, `gaps`, `dropped_messages`,
`sequence_restarts`, or `samples_lost`). The live `heatmap` panel does not
yet mark gaps. The recording on disk is unaffected by any of this.

If subscriber setup fails, its socket is closed immediately; the shared
ZeroMQ context remains available to other users in the process.

`alhazen sim-sorter` publishes this contract, so a consumer — check-rig
included — can be exercised with no sorter and no probe, and so a sorter
being written against this page has something to be compared against. Point
the same consumer at both: if the simulated one works and yours does not, the
difference is in your publisher. `--fault` makes it break each rule on
purpose (`silent`, `announce_once`, `never_units`, `no_seq`), which is how
the failures below get rehearsed rather than trusted. It is a *transport*
simulator: the spike times are Poisson noise with no receptive fields and no
stimulus coupling, and `backend: simulated` above is the one that models
responses.

It distinguishes the two ways that wait can end badly, because they send
the experimenter to different places:

- nothing arrives at all within `heartbeat_timeout_ms` (floor 0.5 s) — the
  sorter is not running, or nothing is bound to that endpoint;
- messages arrive but no `units` within 2000 ms (or the silence budget, if
  that is longer) — the sorter is running and publishing, and is
  non-conformant: it never re-announced units, so no subscriber that did not
  witness its startup can recover the timebase.

## The live-analysis seam: `Task.live_analysis`

Architecture §5.5 states the contract; the shape of an implementation:

```python
class MyLiveAnalysis:
    def on_event(self, event):        # optional; bus-called MID-TRIAL:
        ...                           # take notes only, never compute

    def on_trial(self, record):       # between trials: the real work
        batch = self.spikes.drain()   # times on the session clock
        ...

    def panels(self):                 # finished live monitor payloads
        return [{"title": "...", "section": "...", "data": {...}}]

    def finish(self, run_dir):        # teardown, before the manifest:
        ...                           # save the artifact
```

The builder wires it like a device: the task's hook receives a
`LiveWiring` carrying the spike source the *rig config* built (or None —
say so on a panel, never crash and never stay quiet), the screen and the
session clock. The runner drives `on_trial` after each scored row is
written and before the live monitor publish, so the panels in that publish
already include the trial; `finish` runs before the manifest is written
and before the spike source closes, so the artifact is hashed and one
last drain is possible.

## The `heatmap` panel form

Live analyses introduced one wire form of their own, drawn by the
live monitor page like every other (live_monitor.md): one or many cell matrices
on a shared colour scale — small multiples with a single colourbar,
because per-map scales would quietly break the comparison — cells at the
data's own aspect ratio, and `null` cells drawn muted as *not measured
yet*, never as zero. The scale interpolates the theme's own ordinal ramp,
so it follows light and dark like every other mark.

A heatmap whose axes are not both degrees — two different parameters, or a
log scale — can give each axis a scale and a unit and its colourbar a range;
the page then draws real axes with ticks. The fields, and how a map that
gives none of them keeps looking as it always has, are in
[live_monitor.md](live_monitor.md#the-heatmap-form).
