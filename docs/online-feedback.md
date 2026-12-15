# Online neural feedback over UDP

This is an opt-in device and replay seam, not a closed-loop experiment.
Existing rigs do not open a feedback socket. A future session caller owns the
receiver and log, connects once before trials and closes it at teardown. No
task, condition assignment, sorter control, or recording configuration is
changed here.

## Wire formats

Configure one schema per socket; there is no header, version byte, or
autodetection. Fields below are packed, little-endian, with no padding.

| Schema | Size | Fields in byte order |
| --- | ---: | --- |
| `prestim_classifier_v1` | 13 bytes | signed int8 class at offset 0, float32 confidence at offset 1, uint64 neural sample at offset 5 |
| `fs_rs_states_v1` | 16 bytes | signed int32 FS state at offset 0, signed int32 RS state at offset 4, uint64 bin-end neural sample at offset 8 |

The legacy classifier excerpt flushes the pending queue and waits for a new
classifier value before fixation. The new receiver **does not wait** for either
schema. The legacy FS/RS excerpt drains pending datagrams and keeps the newest
complete packet; that is the behavior when the queue drains within one
poll. The FS/RS sender described in the reference emits one packet per 100 ms
bin. Both schemas reject lengths other than the exact size; non-finite confidence
and FS/RS values outside `-1, 0, +1` are also malformed. The classifier excerpt
uses native typecasting; confirm the actual sender uses the specified little-endian
layout on the bench.

## Configuration and polling

`devices.feedback` defaults to absent. If present, set `backend` (`udp` or
`simulated`), `packet_schema`, `max_age_ms`, `sample_rate_hz`,
`expected_bin_samples`, `restart_backjump_bins` (positive integer), and
`suspected_restart_count` (at least two) explicitly. Determine the sample
rate and expected packet stride from the sender (rate × bin period at a
fixed cadence).
UDP also requires an explicit `port`; confirm sender and receiver agree.
`required: true` makes a failed bind fatal. Otherwise the failure is logged
and polls yield no packets. Bind is to loopback by default;
`bind_scope: all_interfaces` explicitly permits other hosts. UDP provides no
sender authentication: use all-interfaces only on an isolated, trusted
network. There is no UDP port for the simulated backend.

Pass the session clock and an open `FeedbackLog` to `make_feedback`, then
call `connect()`. Each `poll_latest()` reads from a non-blocking socket
and returns only the newest newly accepted packet, or `None`. It stops at
the `poll_limit` datagram budget (default 128); a poll that hits the budget
returns no state rather than making a decision from a possibly incomplete
drain. Repeated overruns mean the stream cannot safely serve the frame loop
at that rate. Socket receive errors are logged and raised, not silently
treated as silence.

Counts cover all datagrams read from the socket, not every packet sent.
A sample more than `restart_backjump_bins × expected_bin_samples` below
the high-water mark is logged and counted as a restart, even when the
first packet after reset lands several bins into the new epoch. This
resets sample and duplicate tracking. Otherwise, a repeated sample is a
duplicate and a previously unseen sample below the high-water mark is
out of order. If the out-of-order streak reaches `suspected_restart_count`,
it increments the `suspected_restart` stat once for that streak and logs an
event linked to the packet that crossed the threshold; it does not reset
sample tracking. Duplicates, malformed packets, and empty polls leave the
streak unchanged; forward progress or a classified restart clears it.

The wire has no sequence number or epoch marker, so old reordered packets
can resemble a reset, and a small reset might not generate enough evidence.
Choose thresholds against measured reordering and the expected bin size.
Either a restart or a suspected restart latches early release off for that
receiver, with reason `stream_restarted` or `suspected_restart` in otherwise
eligible decision frames. Verify alignment before starting a new receiver and
log. An independent reference must report unknown if continuity or alignment
cannot be verified. Missing bin counts are estimates from forward sample
jumps and assume the configured cadence; they are not reduced when a late
packet arrives. Silence causes no release
and cannot yield a count of missing bins until a later forward jump.

## Freshness and the release rule

The legacy delay loop updated `last_fs` and `last_rs` only on receive but
tested those values every frame. A matching old pair could therefore release
after the minimum delay even if the stream went silent or the bin preceded
the current delay. `evaluate_early_release` polls itself and **never** reuses
a prior poll's state. It must own polling for a decision frame.

During the interval from the minimum delay (inclusive) to the nominal delay
(exclusive), preassigned condition 1 releases for FS=+1/RS=-1 and condition 2
for FS=-1/RS=+1. Conditions 3 (control) and 0 (train) never release. The
legacy timing excerpt used 0.15 s and 1.5 s respectively; pass both timings
explicitly. The helper does not draw from a balanced bag or perform a release
itself. A future task owns completed-trial balancing and the trial loop.

The packet's host receive age must be strictly less than `max_age_ms` and its
neural sample strictly newer than the window-opening sample. User-space receive
time is stamped on the session clock immediately after the read, not at wire
arrival; a packet waiting in the kernel can look new by receive time alone.
The caller must therefore supply independently determined upper sample bounds
at window opening and at evaluation (including uncertainty through the poll),
in the same sorter epoch as the datagram. A bin ahead of the current bound or
whose neural age upper bound reaches `max_age_ms` cannot release. Pass
`None` when the mapping is unknown. Do not infer the acquisition clock from
the packet arrivals themselves: a consistently delayed sorter would look
current. As with sorter delay measurement, use an independent acquisition
reference and account for query and alignment uncertainty. The receiver does
not open a SpikeGLX connection or estimate absolute sorter delay.

## Session log and replay

Create an exclusive `feedback.jsonl` file in the run directory using
`FeedbackLog`. Version 1 records the config, receive time on the session
clock, raw payload hex, decoded fields, classification and gap estimate for
each datagram read. Decisions record the clock time, condition, window,
current sample bound, result and packet ID (null if no candidate); a release
links by ID to the exact triggering packet. Bind and receive failures and
budget exhaustion have separate records. No sender addresses are recorded.
The neural sample remains an integer. It links to the corresponding
SpikeGLX stream, **not necessarily to the raw file index**: the sorter can
start its count at stream connection while the file starts at a different
sample. Measure and retain the mapping/offset for the correct recording and
sorter epoch; re-measure after either starts a new epoch. Do not assume zero.

Polling and decisions buffer records without disk I/O. Flush at checkpoints
outside the frame loop and close the log at teardown; a crash can lose records
since the last flush. The simulated sender can schedule either schema or raw
payloads. `replay_packet_log` schedules all logged datagrams (including
malformed ones) at their recorded receive times. To reproduce decisions, use
a simulated clock and repeat the original poll schedule, configuration,
window/condition, and independent sample bounds.

## Bench and rig test needed

No hardware behavior has been verified. Before any task uses this source:

- Replay normal streams, silence straddling the earliest release, a stale
  burst that arrives late, reordering, duplicates, wrong lengths, and continuous
  high-rate traffic. Replay a reset whose first received packet is past bin one
  and require a restart record and tracking to resume at the new count. Check
  that short reorders are only out of order, while a sustained run crosses the
  suspicion threshold and logs a `suspected_restart` event and decision.
  Require zero releases except for new matching states strictly within both
  freshness bounds and the allowed interval, with control/train always
  staying at nominal timing.
- Use both real sender formats on the bench and confirm signed values, byte
  order, exact lengths, the configured receive port, and the cadence/sample
  rate against a capture. Occupy the receive port and confirm required setup
  fails without entering trials.
- Measure frame timings under silence, normal traffic and overload with
  log writes outside the frame loop. Require no socket waits and no missed
  frame budget; on overload require explicit overrun rows and no release
  on budget-exhausted polls.
- Send independently recorded synchronization events to measure the
  sorter-to-file offset and uncertainty; verify the matching decision packet
  joins to the correct bin-end sample in the recording, including after a
  reconnect. Require release to stay disabled when alignment is unknown or
  a restart is detected or suspected.
