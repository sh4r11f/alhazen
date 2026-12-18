"""Worker sync output (sync.output: worker): config validation, the ordered
output worker, level and pulse semantics, the bus subscriber and the bench.

No hardware: the lines are a recording writer, or a fake nidaqmx module.
"""

from __future__ import annotations

import csv
import json
import statistics
import sys
import threading
import time
import types

import pytest
from pydantic import ValidationError
from test_builder import build
from test_measure_jobs import Operator, rig

from alhazen.config.models import SyncHwConfig
from alhazen.core.clock import MonotonicClock
from alhazen.core.events import RESERVED_EVENTS, Event, EventSchema
from alhazen.devices.sync import (
    LEVEL_OFF,
    LEVEL_ON,
    NOTE_ALREADY_HIGH,
    NOTE_FAILED,
    PULSE,
    WORKER_TIMING,
    LineCommand,
    LineSync,
    LineSyncSubscriber,
    NidaqLines,
    NidaqSync,
    NullSync,
    SimulatedLines,
    SimulatedSync,
    line_commands,
    make_sync,
)
from alhazen.devices.sync_bench_schema import SYNC_BENCH_FILENAME, SyncBenchExpected
from alhazen.errors import ConfigError, SyncError
from alhazen.modes import measure_sync
from alhazen.modes.measure_jobs import CANCELLED, FAILED, UNAVAILABLE, Devices, run_jobs

L0, L1, L2 = "Dev1/port0/line0", "Dev1/port0/line1", "Dev1/port0/line2"
LINES = {L0: 0, L1: 1, L2: 2}


def worker_cfg(**kwargs) -> SyncHwConfig:
    kwargs.setdefault("backend", "simulated")
    kwargs.setdefault("lines", LINES)
    kwargs.setdefault("pulse_ms", 2.0)
    return SyncHwConfig(output="worker", **kwargs)


# The legacy main-framework encoding: the trial's first flip sets line 1 and
# leaves it HIGH, target onset sets a condition line, the end clears all.
LEGACY = {
    "event_levels": {
        "FIX_ON": {"line": L0, "clear_on": ["TRIAL_END"]},
        "TARGET_ON": {"line": L1, "clear_on": ["TRIAL_END"]},
    },
    "recorded_bits": {"FIX_ON": 0, "TARGET_ON": 1},
}


class Writer:
    """Records every word with the time it was written; can be slow, and
    can fail on the n-th write."""

    is_stand_in = True

    def __init__(self, write_s=0.0, fail_on=None):
        self.words: list[tuple[bool, ...]] = []
        self.at: list[float] = []
        self.threads: set[str] = set()
        self.write_s, self.fail_on = write_s, fail_on
        self.closed = False

    def write(self, states):
        if self.fail_on is not None and len(self.words) + 1 == self.fail_on:
            raise SyncError("the device went away")
        if self.write_s:
            time.sleep(self.write_s)
        self.words.append(tuple(states))
        self.at.append(time.perf_counter())
        self.threads.add(threading.current_thread().name)

    def close(self):
        self.closed = True


@pytest.fixture
def opened():
    made = []

    def open_(cfg=None, **writer):
        sync = LineSync(cfg or worker_cfg(), Writer(**writer), MonotonicClock())
        made.append(sync)
        return sync, sync._writer

    yield open_
    for sync in made:
        sync.close()


def bits(word):
    return "".join("1" if b else "0" for b in word)


class TestExistingRigsAreUnchanged:
    def test_the_default_output_is_inline(self):
        cfg = SyncHwConfig(backend="simulated", event_lines={"STIM_ON": L0})
        assert cfg.output == "inline" and cfg.lines == {} and cfg.event_levels == {}
        assert type(make_sync(cfg)) is SimulatedSync

    def test_an_inline_nidaq_rig_still_gets_the_inline_backend(self, monkeypatch):
        fake_nidaqmx(monkeypatch)
        sync = make_sync(SyncHwConfig(backend="nidaq", event_lines={"STIM_ON": L0}))
        assert type(sync) is NidaqSync
        sync.close()

    def test_none_stays_a_no_op_whatever_the_output(self):
        assert type(make_sync(worker_cfg(backend="none"))) is NullSync

    @pytest.mark.parametrize(
        "extra",
        [
            {"lines": LINES},
            {"event_levels": {"FIX_ON": {"line": L0, "clear_on": ["TRIAL_END"]}}},
            {"event_lines": {"STIM_ON": L0}, "event_pulse_ms": {"STIM_ON": 5}},
        ],
    )
    def test_worker_settings_without_worker_output_are_refused(self, extra):
        with pytest.raises(ValidationError, match="need sync.output: worker"):
            SyncHwConfig(backend="simulated", **extra)


class TestInvalidMappingsAreRefused:
    def refused(self, match, **kwargs):
        with pytest.raises(ValidationError, match=match):
            worker_cfg(**kwargs)

    def test_worker_output_needs_the_line_list(self):
        self.refused("needs sync.lines", lines={})

    def test_a_line_must_be_one_nidaq_line(self):
        self.refused("not one NI-DAQ line", lines={"Dev1/port0/line0:2": 0})

    def test_lines_are_on_one_device(self):
        self.refused("2 devices", lines={L0: 0, "Dev2/port0/line1": 1})

    def test_a_recorded_bit_is_stated_for_every_line(self):
        with pytest.raises(ValidationError):
            worker_cfg(lines=[L0, L1])

    def test_two_lines_cannot_share_a_recorded_bit(self):
        self.refused("same recorded bit", lines={L0: 0, L1: 0})

    def test_an_event_on_a_line_the_rig_does_not_drive(self):
        self.refused("not in sync.lines", event_lines={"STIM_ON": "Dev1/port0/line4"})
        self.refused(
            "not in sync.lines",
            event_levels={"FIX_ON": {"line": "Dev1/port0/line4", "clear_on": ["TRIAL_END"]}},
        )

    def test_a_level_needs_a_clearing_event(self):
        self.refused("no clear_on", event_levels={"FIX_ON": {"line": L0, "clear_on": []}})
        with pytest.raises(ValidationError):
            worker_cfg(event_levels={"FIX_ON": {"line": L0}})

    def test_a_level_cannot_clear_itself(self):
        self.refused(
            "both sets and clears", event_levels={"FIX_ON": {"line": L0, "clear_on": ["FIX_ON"]}}
        )

    def test_a_pulse_and_a_level_cannot_share_a_line(self):
        self.refused(
            "both a pulse and a level",
            lines={L0: None, L1: None},
            event_lines={"STIM_ON": L0},
            event_levels={"FIX_ON": {"line": L0, "clear_on": ["TRIAL_END"]}},
        )

    def test_two_levels_cannot_share_a_line(self):
        self.refused(
            "more than one event",
            lines={L0: None},
            event_levels={
                "FIX_ON": {"line": L0, "clear_on": ["TRIAL_END"]},
                "TARGET_ON": {"line": L0, "clear_on": ["TRIAL_END"]},
            },
        )

    def test_one_event_is_a_pulse_or_a_level(self):
        self.refused(
            "one event, one mark",
            lines={L0: None, L1: None},
            event_lines={"FIX_ON": L0},
            event_levels={"FIX_ON": {"line": L1, "clear_on": ["TRIAL_END"]}},
        )

    def test_recorded_bits_must_cover_every_recorded_output(self):
        self.refused("set recorded_bits.STIM_ON: 0", event_lines={"STIM_ON": L0})

    def test_recorded_bits_must_agree_with_the_line(self):
        self.refused("says bit 3", event_lines={"STIM_ON": L0}, recorded_bits={"STIM_ON": 3})
        self.refused(
            "is not recorded",
            lines={L0: None},
            event_lines={"STIM_ON": L0},
            recorded_bits={"STIM_ON": 3},
        )

    def test_two_pulsed_events_cannot_share_a_recorded_line(self):
        self.refused(
            "cannot be told apart",
            event_lines={"STIM_ON": L0, "STIM_OFF": L0},
            recorded_bits={"STIM_ON": 0},
        )

    def test_an_unrecorded_line_needs_no_bit(self):
        cfg = worker_cfg(lines={L0: None}, event_lines={"STIM_ON": L0, "STIM_OFF": L0})
        assert cfg.recorded_bits == {}

    def test_pulse_widths_are_for_pulsed_events_and_positive(self):
        self.refused("does not pulse", event_pulse_ms={"STIM_ON": 5})
        self.refused(
            "must be > 0",
            lines={L0: None},
            event_lines={"STIM_ON": L0},
            event_pulse_ms={"STIM_ON": 0},
        )

    def test_the_record_event_cannot_drive_a_line(self):
        self.refused("cannot drive a line", lines={L0: None}, event_lines={"SYNC_OUTPUT": L0})

    def test_datapixx_and_the_visual_trigger_are_refused(self):
        self.refused("NI-DAQ lines", backend="datapixx")
        self.refused("cannot be combined", visual_trigger={"event_bits": {"FIX_ON": 0}})

    def test_the_legacy_encoding_is_accepted(self):
        cfg = worker_cfg(**LEGACY)
        assert cfg.event_levels["FIX_ON"].clear_on == ["TRIAL_END"]

    def test_event_names_are_checked_against_the_experiment(self, tmp_path):
        cfg = worker_cfg(
            lines={L0: None}, event_levels={"FIX_ONN": {"line": L0, "clear_on": ["TRIAL_END"]}}
        )
        with pytest.raises(ConfigError, match="sync.event_levels"):
            build(tmp_path, EventSchema(("FIX_ON",)), rig_sync=cfg)
        cfg = worker_cfg(
            lines={L0: None}, event_levels={"FIX_ON": {"line": L0, "clear_on": ["TRIAL_ENDD"]}}
        )
        with pytest.raises(ConfigError, match="clear_on"):
            build(tmp_path, EventSchema(("FIX_ON",)), rig_sync=cfg)


class TestTheCallerDoesNotWait:
    @pytest.mark.timing
    def test_a_pulse_returns_in_well_under_a_millisecond(self, opened):
        # 5 ms pulses on a device whose every write takes 2 ms: inline, each
        # call would cost the caller 9 ms.
        sync, writer = opened(worker_cfg(pulse_ms=5.0), write_s=0.002)
        took = []
        for _ in range(20):
            t0 = time.perf_counter()
            sync.pulse(L0)
            took.append(time.perf_counter() - t0)
            time.sleep(0.004)
        assert statistics.median(took) < 0.00025
        assert max(took) < 0.001
        assert sync.drain(10.0)
        assert len(writer.words) == 40
        assert writer.threads == {"sync-lines"}

    @pytest.mark.timing
    def test_submitting_a_word_does_not_wait_either(self, opened):
        sync, _ = opened(worker_cfg(pulse_ms=5.0), write_s=0.002)
        t0 = time.perf_counter()
        sync.submit([LineCommand(PULSE, line, 0.005) for line in LINES])
        assert time.perf_counter() - t0 < 0.001
        assert sync.drain(5.0)


class TestTheWorkerWritesInOrder:
    @pytest.mark.timing
    def test_a_pulse_rises_then_falls_after_its_width(self, opened):
        sync, writer = opened()
        (out,) = sync.submit([LineCommand(PULSE, L1, 0.01)])
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["010", "000"]
        assert writer.at[1] - writer.at[0] >= 0.01
        assert out.done and out.kind == PULSE and out.lines == (L1,)
        assert out.t_fall - out.t_rise >= 0.01
        assert out.rise_write_s >= 0 and out.fall_write_s >= 0

    def test_lines_submitted_together_are_one_word(self, opened):
        sync, writer = opened()
        (out,) = sync.submit([LineCommand(PULSE, L0, 0.002), LineCommand(PULSE, L2, 0.002)])
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["101", "000"]
        assert out.lines == (L0, L2)

    def test_batches_are_written_in_the_order_submitted(self, opened):
        sync, writer = opened(write_s=0.001)
        outs = [sync.submit([LineCommand(PULSE, line, 0.02)])[0] for line in (L2, L0, L1)]
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words[:3]] == ["001", "101", "111"]
        assert outs[0].t_rise < outs[1].t_rise < outs[2].t_rise
        assert [o.i for o in outs] == [0, 1, 2]

    def test_a_pulse_on_one_line_does_not_hold_up_another(self, opened):
        sync, _ = opened()
        (a,) = sync.submit([LineCommand(PULSE, L0, 0.05)])
        (b,) = sync.submit([LineCommand(PULSE, L1, 0.002)])
        assert sync.drain(5.0)
        assert b.t_rise < a.t_fall and b.t_fall < a.t_fall

    @pytest.mark.timing
    def test_two_pulses_too_close_on_one_line_stay_two_pulses(self, opened):
        sync, writer = opened()
        a, b = (sync.submit([LineCommand(PULSE, L0, 0.005)])[0] for _ in range(2))
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["100", "000", "100", "000"]
        # LOW for at least one more width between them.
        assert b.t_rise - a.t_fall >= 0.005

    @pytest.mark.timing
    def test_a_fall_reached_late_does_not_swallow_the_lines_next_pulse(self, opened):
        # The line's second pulse is already waiting when the worker is held
        # in another line's fall for longer than the first pulse's width
        # plus its low time. When it comes back the first fall is overdue
        # and the second pulse looks free: written together they would
        # change nothing, and the second pulse would be lost.
        sync, writer = opened(worker_cfg(pulse_ms=5.0))
        write = writer.write

        def stalled(states):
            if len(writer.words) == 2:
                time.sleep(0.03)
            write(states)

        writer.write = stalled
        sync.submit([LineCommand(PULSE, L1, 0.002)])
        (a,) = sync.submit([LineCommand(PULSE, L0, 0.005)])
        (b,) = sync.submit([LineCommand(PULSE, L0, 0.005)])
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["010", "110", "100", "000", "100", "000"]
        assert a.done and b.done and not a.note and not b.note
        # LOW for the pulse's width, counted from the write that lowered it.
        assert b.t_rise - a.t_fall >= 0.005
        assert b.t_fall - b.t_rise >= 0.005

    def test_pulses_of_two_widths_in_one_word_fall_separately(self, opened):
        sync, writer = opened()
        short, long_ = sync.submit([LineCommand(PULSE, L0, 0.002), LineCommand(PULSE, L1, 0.03)])
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["110", "010", "000"]
        assert short.t_rise == long_.t_rise and short.t_fall < long_.t_fall

    def test_stamps_are_on_the_clock_it_was_given(self, opened):
        sync, _ = opened()

        class At:
            def now(self):
                return 1234.5

        sync.use_clock(At())
        (out,) = sync.submit([LineCommand(PULSE, L0, 0.001)])
        assert sync.drain(5.0)
        assert out.t_rise == out.t_fall == 1234.5

    def test_an_unconfigured_line_is_refused_on_the_callers_thread(self, opened):
        sync, _ = opened()
        with pytest.raises(SyncError, match="no sync line"):
            sync.pulse("Dev1/port0/line7")

    def test_close_zeroes_and_releases_and_refuses_more(self):
        sync = LineSync(worker_cfg(), Writer())
        sync.submit([LineCommand(LEVEL_ON, L0)])
        sync.close()
        sync.close()
        assert sync._writer.closed
        with pytest.raises(SyncError, match="closed"):
            sync.pulse(L0)


class TestLevels:
    @pytest.mark.timing
    def test_a_level_stays_up_until_it_is_cleared(self, opened):
        sync, writer = opened()
        (on,) = sync.submit([LineCommand(LEVEL_ON, L0)])
        assert sync.drain(5.0)
        time.sleep(0.02)
        assert [bits(w) for w in writer.words] == ["100"]
        (off,) = sync.submit([LineCommand(LEVEL_OFF, L0)])
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["100", "000"]
        assert on.t_rise is not None and on.t_fall is None
        assert off.t_fall is not None and off.t_rise is None

    def test_a_pulse_on_another_line_leaves_the_level_up(self, opened):
        sync, writer = opened()
        sync.submit([LineCommand(LEVEL_ON, L0)])
        sync.submit([LineCommand(PULSE, L1, 0.002)])
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["100", "110", "100"]

    def test_setting_a_level_that_is_up_writes_nothing_and_says_so(self, opened):
        sync, writer = opened()
        sync.submit([LineCommand(LEVEL_ON, L0)])
        (again,) = sync.submit([LineCommand(LEVEL_ON, L0)])
        assert sync.drain(5.0)
        assert len(writer.words) == 1
        assert again.t_rise is None and again.note == NOTE_ALREADY_HIGH


class TestAFailedWriteStopsTheSession:
    def test_the_error_reaches_the_caller_and_nothing_more_is_written(self, opened):
        sync, writer = opened(fail_on=2)
        (first,) = sync.submit([LineCommand(PULSE, L0, 0.002)])
        (second,) = sync.submit([LineCommand(PULSE, L1, 0.002)])
        assert sync.drain(5.0)
        with pytest.raises(SyncError, match="went away"):
            sync.raise_if_failed()
        with pytest.raises(SyncError, match="went away"):
            sync.pulse(L2)
        assert len(writer.words) == 1
        assert second.done and second.t_rise is None and second.note == NOTE_FAILED
        assert first.done

    def test_the_subscriber_raises_it_at_the_next_event_flip_and_teardown(self, opened):
        sync, _ = opened(worker_cfg(lines={L0: None}, event_lines={"STIM_ON": L0}), fail_on=1)
        sub = LineSyncSubscriber(sync, sync_cfg(sync), clock=MonotonicClock())
        sub(Event("STIM_ON", 0.0, 1))
        assert sync.drain(5.0)
        with pytest.raises(SyncError):
            sub(Event("OTHER", 0.1, 1))
        with pytest.raises(SyncError):
            sub.after_flip(0.2)
        with pytest.raises(SyncError):
            sub.flush()

    def test_a_session_whose_line_fails_stops(self, tmp_path):
        cfg = worker_cfg(
            lines={L0: None}, event_levels={"TRIAL_START": {"line": L0, "clear_on": ["TRIAL_END"]}}
        )
        sync = LineSync(cfg, Writer(fail_on=1, write_s=0.0))
        runner = build(tmp_path, EventSchema(()), rig_sync=cfg, sync=sync)
        with pytest.raises(SyncError, match="went away"):
            runner.run()


def sync_cfg(sync: LineSync) -> SyncHwConfig:
    return worker_cfg(lines={L0: None}, event_lines={"STIM_ON": L0})


class TestTheSubscriber:
    def make(self, opened, cfg):
        sync, writer = opened(cfg)
        seen: list[Event] = []
        clock = MonotonicClock()
        sync.use_clock(clock)
        return LineSyncSubscriber(sync, cfg, clock=clock, emit=seen.append), sync, writer, seen

    def test_commands_clear_before_they_set(self):
        cfg = worker_cfg(**LEGACY)
        commands = line_commands(cfg)
        assert [(c.kind, c.line) for c in commands["TRIAL_END"]] == [
            (LEVEL_OFF, L0),
            (LEVEL_OFF, L1),
        ]
        assert [(c.kind, c.line) for c in commands["FIX_ON"]] == [(LEVEL_ON, L0)]

    def test_the_legacy_level_encoding(self, opened):
        """Line 1 HIGH from the trial's first flip, a condition line from
        target onset, every line cleared at the end of the trial."""
        sub, sync, writer, seen = self.make(opened, worker_cfg(**LEGACY))
        for trial in (1, 2):
            sub.after_flip(1.0 * trial)
            sub(Event("FIX_ON", 1.0 * trial, trial))
            sub.flip_done()
            sub.after_flip(1.5 * trial)
            sub(Event("TARGET_ON", 1.5 * trial, trial))
            sub.flip_done()
            sub(Event("TRIAL_END", 1.9 * trial, trial))
            # TRIAL_END waited: the whole trial is on the record already.
            assert len(seen) == 4 * trial
        sub.flush()
        assert [bits(w) for w in writer.words] == ["100", "110", "000"] * 2
        rows = [e.payload for e in seen]
        assert all(e.name == "SYNC_OUTPUT" for e in seen)
        assert [(r["kind"], r["lines"], r["events"]) for r in rows[:4]] == [
            ("level_on", [L0], ["FIX_ON"]),
            ("level_on", [L1], ["TARGET_ON"]),
            ("level_off", [L0], ["TRIAL_END"]),
            ("level_off", [L1], ["TRIAL_END"]),
        ]
        # Both lines were cleared by one write.
        assert rows[2]["t_fall"] == rows[3]["t_fall"]
        assert rows[0]["event_t"] == 1.0 and rows[0]["t_rise"] is not None
        assert rows[0]["timing"] == WORKER_TIMING
        assert [e.trial_index for e in seen[:4]] == [1, 1, 1, 1]

    @pytest.mark.timing
    def test_the_events_of_one_flip_are_one_word(self, opened):
        cfg = worker_cfg(
            event_lines={"STIM_ON": L0, "CUE_ON": L2}, recorded_bits={"STIM_ON": 0, "CUE_ON": 2}
        )
        sub, sync, writer, seen = self.make(opened, cfg)
        sub.after_flip(3.0)
        sub(Event("STIM_ON", 3.0, 1))
        sub(Event("CUE_ON", 3.0, 1))
        assert writer.words == []  # nothing before the flip's events are all out
        sub.flip_done()
        sub.flush()
        assert [bits(w) for w in writer.words] == ["101", "000"]
        (row,) = [e.payload for e in seen]
        assert row["lines"] == [L0, L2] and row["events"] == ["STIM_ON", "CUE_ON"]
        assert row["event_t"] == 3.0 and row["pulse_ms"] == 2.0
        assert row["t_fall"] - row["t_rise"] >= 0.002

    def test_an_event_outside_a_flip_goes_out_at_once(self, opened):
        cfg = worker_cfg(lines={L0: None}, event_lines={"STIM_ON": L0})
        sub, sync, writer, _ = self.make(opened, cfg)
        sub.after_flip(3.0)
        sub.flip_done()
        sub(Event("STIM_ON", 3.2, 1))
        assert sync.drain(5.0)
        assert [bits(w) for w in writer.words] == ["1", "0"]

    @pytest.mark.timing
    def test_an_event_has_its_own_pulse_width(self, opened):
        cfg = worker_cfg(
            lines={L0: None}, event_lines={"STIM_ON": L0}, event_pulse_ms={"STIM_ON": 20.0}
        )
        sub, sync, writer, seen = self.make(opened, cfg)
        sub(Event("STIM_ON", 0.0, 1))
        sub.flush()
        assert writer.at[1] - writer.at[0] >= 0.02
        assert seen[0].payload["pulse_ms"] == 20.0

    def test_unmapped_events_and_its_own_record_do_nothing(self, opened):
        sub, sync, writer, seen = self.make(opened, worker_cfg(**LEGACY))
        sub(Event("SOMETHING", 0.0, 1))
        sub(Event("SYNC_OUTPUT", 0.0, 1))
        sub(Event("TRIAL_END", 0.0, 1))  # nothing to clear
        sub.flush()
        assert writer.words == [] and seen == []

    def test_the_record_event_is_reserved(self):
        assert "SYNC_OUTPUT" in RESERVED_EVENTS


class TestInASession:
    def test_levels_are_written_and_recorded(self, tmp_path):
        cfg = worker_cfg(
            lines={L0: 0, L1: None},
            event_levels={"TRIAL_START": {"line": L0, "clear_on": ["TRIAL_END"]}},
            recorded_bits={"TRIAL_START": 0},
        )
        runner = build(tmp_path, EventSchema(()), rig_sync=cfg)
        sync = runner._sync
        assert isinstance(sync, LineSync)
        runner.run()
        writer = sync._writer
        assert isinstance(writer, SimulatedLines)
        assert [bits(w) for w in writer.writes] == ["00", "10", "00"]
        with next(tmp_path.rglob("*_events.csv")).open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        outputs = [row for row in rows if row["event"] == "SYNC_OUTPUT"]
        assert len(outputs) == 2
        text = json.dumps(outputs)
        assert "level_on" in text and "level_off" in text and "t_rise" in text


# ----------------------------------------------------------------------
# NI-DAQ, on a fake nidaqmx
# ----------------------------------------------------------------------


class FakeDaqError(Exception):
    pass


class FakeTask:
    made: list[FakeTask] = []
    fail_write_after: int | None = None

    def __init__(self):
        self.chans: list[tuple[str, object]] = []
        self.writes: list[object] = []
        self.started = self.closed = False
        self.do_channels = types.SimpleNamespace(add_do_chan=self._add)
        FakeTask.made.append(self)

    def _add(self, line, line_grouping=None):
        self.chans.append((line, line_grouping))

    def start(self):
        self.started = True

    def write(self, value):
        if FakeTask.fail_write_after is not None and len(self.writes) >= FakeTask.fail_write_after:
            raise FakeDaqError("-200088: the task is invalid")
        self.writes.append(value)

    def close(self):
        self.closed = True


def fake_nidaqmx(monkeypatch):
    FakeTask.made = []
    FakeTask.fail_write_after = None
    module = types.ModuleType("nidaqmx")
    module.Task = FakeTask
    module.DaqError = FakeDaqError
    constants = types.ModuleType("nidaqmx.constants")
    constants.LineGrouping = types.SimpleNamespace(CHAN_PER_LINE="per-line")
    module.constants = constants
    monkeypatch.setitem(sys.modules, "nidaqmx", module)
    monkeypatch.setitem(sys.modules, "nidaqmx.constants", constants)


class TestNidaqLines:
    def test_one_task_one_channel_per_line_low_at_setup(self, monkeypatch):
        fake_nidaqmx(monkeypatch)
        sync = make_sync(worker_cfg(backend="nidaq"))
        assert isinstance(sync, LineSync) and not sync.is_stand_in
        (task,) = FakeTask.made
        assert task.chans == [(line, "per-line") for line in LINES]
        assert task.started and task.writes == [[False, False, False]]
        sync.submit([LineCommand(PULSE, L0, 0.002), LineCommand(PULSE, L2, 0.002)])
        assert sync.drain(5.0)
        sync.close()
        assert task.writes[1:3] == [[True, False, True], [False, False, False]]
        assert task.writes[-1] == [False, False, False] and task.closed

    def test_a_driver_error_is_a_sync_error_on_the_callers_thread(self, monkeypatch):
        fake_nidaqmx(monkeypatch)
        sync = make_sync(worker_cfg(backend="nidaq"))
        FakeTask.fail_write_after = 1
        sync.pulse(L0)
        assert sync.drain(5.0)
        with pytest.raises(SyncError, match="-200088"):
            sync.raise_if_failed()
        sync.close()  # never raises
        assert FakeTask.made[0].closed

    def test_a_failed_setup_releases_the_task(self, monkeypatch):
        fake_nidaqmx(monkeypatch)
        FakeTask.fail_write_after = 0
        with pytest.raises(SyncError, match="setup failed"):
            NidaqLines(list(LINES))
        assert FakeTask.made[0].closed

    def test_without_the_driver_it_refuses(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "nidaqmx", None)
        with pytest.raises(SyncError, match="not installed"):
            NidaqLines(list(LINES))


# ----------------------------------------------------------------------
# The bench
# ----------------------------------------------------------------------


def run_bench_job(tmp_path, cfg, sync=None, confirms=(True,)):
    (job,) = measure_sync.sync_jobs()
    rig_file = tmp_path / "rig-test.yaml"
    rig_file.write_text("monitor: {}\n", encoding="utf-8")
    factories = {"display": lambda stack: object(), "operator": lambda stack: object()}
    if sync is not None:
        factories["sync"] = lambda stack: sync
    report = run_jobs(
        rig(sync=cfg),
        str(rig_file),
        [job],
        devices=Devices(factories),
        operator=Operator(confirms=confirms),
        inputs=None,
        output_dir=tmp_path / "out",
        status=None,
        echo=lambda _line: None,
    )
    return report.records[0]


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(measure_sync, "_PART_GAP_S", 0.0)
    monkeypatch.setattr(measure_sync, "_LEVEL_HOLD_S", 0.005)
    monkeypatch.setattr(measure_sync, "_MIN_COUNT_GAP_S", 0.0)
    monkeypatch.setattr(measure_sync, "_COUNT_GAP_WIDTHS", 1.0)


class TestTheBench:
    CFG = worker_cfg(lines={L0: 0, L1: 4, L2: None}, pulse_ms=1.0)

    def test_the_sequence(self):
        steps = measure_sync.bench_sequence(self.CFG)
        kinds = [(s.kind, s.lines) for s in steps]
        n_gaps = len(measure_sync.ADJACENT_GAPS)
        assert kinds[:6] == [(PULSE, (L0,))] + [(PULSE, (L1,))] * 2 + [(PULSE, (L2,))] * 3
        assert kinds[6 : 7 + n_gaps] == [(PULSE, (L0,))] * (n_gaps + 1)
        assert kinds[7 + n_gaps :] == [
            (PULSE, (L0, L1, L2)),
            (PULSE, (L0, L1, L2)),
            (LEVEL_ON, (L0,)),
            (LEVEL_OFF, (L0,)),
        ]
        gaps = [s.then_s for s in steps[6 : 6 + n_gaps]]
        assert gaps == sorted(gaps, reverse=True) and gaps[-1] == 0.0

    @pytest.mark.timing
    def test_the_file_matches_the_contract_and_the_writes(self, tmp_path, quick):
        writer = Writer()
        sync = LineSync(self.CFG, writer)
        record = run_bench_job(tmp_path, self.CFG, sync)
        sync.close()
        assert record.state not in (FAILED, CANCELLED, UNAVAILABLE)
        path = tmp_path / "out" / SYNC_BENCH_FILENAME
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert list(raw) == ["schema", "created_utc", "pulse_ms", "lines", "events"]
        assert raw["schema"] == "alhazen.sync-bench/1"
        assert raw["pulse_ms"] == 1.0 and isinstance(raw["pulse_ms"], float)
        assert raw["lines"] == {L0: 0, L1: 4, L2: None}
        assert raw["created_utc"].endswith("+00:00")
        steps = measure_sync.bench_sequence(self.CFG)
        assert [e["i"] for e in raw["events"]] == list(range(len(steps)))
        assert [(e["kind"], tuple(e["lines"])) for e in raw["events"]] == [
            (s.kind, s.lines) for s in steps
        ]
        for event in raw["events"]:
            assert set(event) == {"i", "kind", "lines", "t_rise_host_s", "t_fall_host_s"}
            if event["kind"] == "pulse":
                assert event["t_fall_host_s"] - event["t_rise_host_s"] >= 0.001
            elif event["kind"] == "level_on":
                assert event["t_rise_host_s"] is not None and event["t_fall_host_s"] is None
            else:
                assert event["t_fall_host_s"] is not None and event["t_rise_host_s"] is None
        # From the start of the bench, in order.
        firsts = [
            e["t_rise_host_s"] if e["t_rise_host_s"] is not None else e["t_fall_host_s"]
            for e in raw["events"]
        ]
        assert firsts == sorted(firsts) and 0 <= firsts[0] < 1.0
        # The words, in order: each pulse is its word then all LOW.
        expected_words = []
        for step in steps:
            word = tuple(line in step.lines for line in self.CFG.lines)
            if step.kind == PULSE:
                expected_words += [word, (False,) * 3]
            else:
                expected_words.append(word if step.kind == LEVEL_ON else (False,) * 3)
        assert writer.words == expected_words
        assert SyncBenchExpected.read(path).to_json() == path.read_text(encoding="utf-8")
        assert record.detail["events_written"] == len(steps)

    def test_a_failed_write_leaves_null_times_and_fails(self, tmp_path, quick):
        sync = LineSync(self.CFG, Writer(fail_on=4))
        record = run_bench_job(tmp_path, self.CFG, sync)
        sync.close()
        assert record.state == FAILED
        expected = SyncBenchExpected.read(tmp_path / "out" / SYNC_BENCH_FILENAME)
        assert len(expected.events) == len(measure_sync.bench_sequence(self.CFG))
        assert expected.events[0].t_fall_host_s is not None
        assert expected.events[1].t_rise_host_s is not None
        assert expected.events[1].t_fall_host_s is None  # rose; the fall failed
        assert all(e.t_rise_host_s is None and e.t_fall_host_s is None for e in expected.events[2:])

    def test_nothing_is_written_until_the_operator_confirms(self, tmp_path):
        writer = Writer()
        sync = LineSync(self.CFG, writer)
        record = run_bench_job(tmp_path, self.CFG, sync, confirms=(False,))
        sync.close()
        assert record.state == CANCELLED and writer.words == []
        assert not (tmp_path / "out" / SYNC_BENCH_FILENAME).exists()

    def test_an_inline_rig_cannot_run_it(self, tmp_path):
        cfg = SyncHwConfig(backend="simulated", event_lines={"STIM_ON": L0})
        record = run_bench_job(tmp_path, cfg)
        assert record.state == UNAVAILABLE and "sync.output: worker" in record.summary

    def test_it_is_one_of_alhazens_jobs(self):
        from alhazen.modes.measure_builtin import builtin_jobs

        assert "sync.lines" in [job.key for job in builtin_jobs()]


class TestTheBenchSchema:
    def test_it_refuses_what_the_contract_does_not_allow(self):
        good = {
            "schema": "alhazen.sync-bench/1",
            "created_utc": "2026-01-01T00:00:00+00:00",
            "pulse_ms": 5.0,
            "lines": {L0: 0},
            "events": [
                {
                    "i": 0,
                    "kind": "pulse",
                    "lines": [L0],
                    "t_rise_host_s": 0.1,
                    "t_fall_host_s": None,
                }
            ],
        }
        assert SyncBenchExpected.model_validate(good).events[0].kind == "pulse"
        for change in (
            {"schema": "alhazen.sync-bench/2"},
            {"events": [{**good["events"][0], "kind": "blip"}]},
            {"events": [{**good["events"][0], "i": 3}]},
            {"events": [{**good["events"][0], "lines": [L1]}]},
        ):
            with pytest.raises(ValidationError):
                SyncBenchExpected.model_validate({**good, **change})
