"""The sync-line bench: a known sequence on the rig's sync lines, and the
file that says what was asked and when the host wrote it.

For a rig whose lines are written by the output worker (``sync.output:
worker``; docs/nidaq-event-lines.md). With the recorder running, the
operator confirms and the job writes, in this order:

1. line identification: on the k-th line of ``sync.lines``, k pulses;
2. adjacent pulses on the first line, the gap between them shrinking to
   nothing (the worker then keeps the line low one pulse width);
3. every line in one write, twice (simultaneous lines);
4. a level on the first line: set, held, cleared.

It measures nothing by itself: the result is ``sync_bench_expected.json``
(devices/sync_bench_schema.py), to be compared with what the recording
shows. ``ok`` is False when a write failed and None otherwise.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

from alhazen.config.models import RigConfig, SyncHwConfig
from alhazen.core.clock import MonotonicClock
from alhazen.devices.sync import (
    LEVEL_OFF,
    LEVEL_ON,
    PULSE,
    LineCommand,
    LineKind,
    LineOutput,
    LineSync,
)
from alhazen.devices.sync_bench_schema import (
    SYNC_BENCH_FILENAME,
    SyncBenchEvent,
    SyncBenchExpected,
)
from alhazen.errors import SyncError
from alhazen.modes.measure import Measurement, write_new
from alhazen.modes.measure_jobs import (
    JobContext,
    JobDuration,
    JobUnavailable,
    MeasurementJob,
    OperatorCancelled,
)

# Low time asked for between the adjacent pulses, in pulse widths.
ADJACENT_GAPS = (8.0, 4.0, 2.0, 1.0, 0.5, 0.0)
# Between the pulses that identify a line, and between the simultaneous
# words: wide enough to count by eye on a scope.
_COUNT_GAP_WIDTHS = 10.0
_MIN_COUNT_GAP_S = 0.02
# Between the parts of the sequence, and how long the level is held.
_PART_GAP_S = 0.25
_LEVEL_HOLD_S = 0.25
_DRAIN_S = 5.0


@dataclass(frozen=True)
class BenchStep:
    """One event of the sequence, and the pause asked for after it."""

    kind: LineKind
    lines: tuple[str, ...]
    then_s: float


def bench_sequence(cfg: SyncHwConfig) -> list[BenchStep]:
    """The sequence for this rig's lines and pulse width."""
    lines = tuple(cfg.lines)
    pulse_s = cfg.pulse_ms / 1000.0
    gap = max(_COUNT_GAP_WIDTHS * pulse_s, _MIN_COUNT_GAP_S)
    steps: list[BenchStep] = []
    for k, line in enumerate(lines, start=1):
        steps += [BenchStep(PULSE, (line,), gap) for _ in range(k - 1)]
        steps.append(BenchStep(PULSE, (line,), _PART_GAP_S))
    steps += [BenchStep(PULSE, (lines[0],), widths * pulse_s) for widths in ADJACENT_GAPS]
    steps.append(BenchStep(PULSE, (lines[0],), _PART_GAP_S))
    steps += [BenchStep(PULSE, lines, gap), BenchStep(PULSE, lines, _PART_GAP_S)]
    steps += [
        BenchStep(LEVEL_ON, (lines[0],), _LEVEL_HOLD_S),
        BenchStep(LEVEL_OFF, (lines[0],), 0.0),
    ]
    return steps


def sequence_seconds(cfg: SyncHwConfig) -> float:
    steps = bench_sequence(cfg)
    pulses = sum(step.kind == PULSE for step in steps)
    return sum(step.then_s for step in steps) + pulses * 2 * cfg.pulse_ms / 1000.0


def run_bench(sync: LineSync, cfg: SyncHwConfig) -> tuple[SyncBenchExpected, SyncError | None]:
    """Write the sequence and return what to expect of it, with the error
    that stopped it, if one did. Events after a failure keep null times."""
    steps = bench_sequence(cfg)
    pulse_s = cfg.pulse_ms / 1000.0
    outputs: list[LineOutput | None] = [None] * len(steps)
    error: SyncError | None = None
    # Times from the start of the bench.
    sync.use_clock(MonotonicClock())
    try:
        for n, step in enumerate(steps):
            commands = [LineCommand(step.kind, line, pulse_s) for line in step.lines]
            (outputs[n],) = sync.submit(commands)
            # The pause is from the end of this event to the next request.
            if not sync.drain(_DRAIN_S):
                raise SyncError(f"the sync output was still busy {_DRAIN_S:g} s after an event")
            sync.raise_if_failed()
            if step.then_s > 0:
                time.sleep(step.then_s)
    except SyncError as e:
        error = e
    sync.take_done()
    events = [
        SyncBenchEvent(
            i=n,
            kind=step.kind,
            lines=list(step.lines),
            t_rise_host_s=output.t_rise if output is not None else None,
            t_fall_host_s=output.t_fall if output is not None else None,
        )
        for n, (step, output) in enumerate(zip(steps, outputs, strict=True))
    ]
    expected = SyncBenchExpected(
        created_utc=datetime.now(timezone.utc).isoformat(),
        pulse_ms=cfg.pulse_ms,
        lines=dict(cfg.lines),
        events=events,
    )
    return expected, error


def _unavailable(rig: RigConfig, _inputs: Mapping[str, str]) -> str | None:
    cfg = rig.devices.sync
    if cfg is None or cfg.backend == "none":
        return "no sync output configured on this rig"
    if cfg.output != "worker":
        return (
            "the rig's sync lines are pulsed inline, one per event: this sequence needs "
            "sync.output: worker and sync.lines (docs/nidaq-event-lines.md)"
        )
    return None


def _timed(rig: RigConfig, _inputs: Mapping[str, str]) -> float:
    cfg = rig.devices.sync
    return sequence_seconds(cfg) if cfg is not None and cfg.lines else 0.0


def _sync_lines(ctx: JobContext) -> Measurement:
    cfg = ctx.rig.devices.sync
    assert cfg is not None  # _unavailable
    lines = list(cfg.lines)
    if not ctx.confirm(
        "emit",
        f"WRITE THE TEST SEQUENCE to {len(lines)} sync line(s) ({', '.join(lines)})? About "
        f"{sequence_seconds(cfg):.0f} s of pulses and one held level. The recorder should be "
        "recording these lines now, and nothing that acts on them should be connected. Yes "
        "writes it once; no cancels.",
    ):
        raise OperatorCancelled("not confirmed: no line was written")
    sync = ctx.devices.get("sync")
    if not isinstance(sync, LineSync):
        raise JobUnavailable("the rig's sync output is not a line output worker")
    expected, error = run_bench(sync, cfg)
    path = write_new(ctx.output_dir / SYNC_BENCH_FILENAME, expected.to_json())
    written = sum(
        e.t_rise_host_s is not None or e.t_fall_host_s is not None for e in expected.events
    )
    detail = {
        "expected_file": path.name,
        "events": len(expected.events),
        "events_written": written,
        "pulse_ms": cfg.pulse_ms,
        "lines": dict(cfg.lines),
        "timing": sync.timing,
        "stand_in": sync.is_stand_in,
        "notes": [
            "Nothing was measured: the times are the host clock as each write returned, "
            "not the lines' edges. Compare the file with the recording of the lines.",
            *(["The lines are simulated: no line was driven."] if sync.is_stand_in else []),
        ],
    }
    if error is not None:
        return Measurement(
            "sync lines",
            f"stopped after {written} of {len(expected.events)} events: {error}. The rest "
            f"were not written ({path.name} has null times for them)",
            False,
            {**detail, "error": str(error)},
        )
    return Measurement(
        "sync lines",
        f"{written} events written to {len(lines)} line(s), software-timed; expected "
        f"sequence in {path.name}. Not measured: compare it with the recording",
        None,
        detail,
    )


def sync_jobs() -> list[MeasurementJob]:
    return [
        MeasurementJob(
            "sync.lines",
            "Sync",
            "Sync line test sequence",
            "Writes a known sequence to the rig's sync lines (k pulses on line k, pulses "
            "at shrinking gaps, all lines at once, a held level) and the file of what to "
            "expect in the recording.",
            16,
            _sync_lines,
            affects=("sync lines", "recorded bits"),
            needs=frozenset({"sync", "operator", "display"}),
            unavailable=_unavailable,
            duration=JobDuration(_timed, "the sequence for the rig's lines and pulse width"),
        )
    ]
