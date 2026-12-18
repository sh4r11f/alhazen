"""The strobed code word (sync.code_word): config validation, the encoder on
the fake nidaqmx (simultaneity, width, hold-off, overflow), and the record.

No hardware: the lines are a recording writer, or the fake nidaqmx module.
"""

from __future__ import annotations

import csv
import json
import time

import pytest
import yaml
from pydantic import ValidationError
from test_builder import build
from test_sync_lines import FakeTask, fake_nidaqmx

from alhazen.config.models import SyncHwConfig
from alhazen.core.clock import MonotonicClock
from alhazen.core.events import Event, EventSchema
from alhazen.core.trial import PhaseAction
from alhazen.devices.sync import (
    NOTE_NO_CODE,
    LineSync,
    LineSyncSubscriber,
    SimulatedLines,
    make_sync,
    word_commands,
)
from alhazen.errors import ConfigError, SyncError
from alhazen.task.plan import TrialPlan
from support import COMPLETED, RunForFrames

L = [f"Dev1/port0/line{i}" for i in range(6)]
# line0: STIM_ON's own pulse; line1: free; lines 2-4: the word, low bit first;
# line5: the strobe.
EVENT, CODE, STROBE = L[0], L[2:5], L[5]


def cfg(**kwargs) -> SyncHwConfig:
    word = {"lines": CODE, "strobe": STROBE, "events": {"STIM_ON": "code"}}
    word.update(kwargs.pop("word", {}))
    kwargs.setdefault("backend", "simulated")
    kwargs.setdefault("pulse_ms", 2.0)
    kwargs.setdefault("event_lines", {"STIM_ON": EVENT})
    kwargs.setdefault("recorded_bits", {"STIM_ON": 0})
    kwargs.setdefault("lines", {line: i for i, line in enumerate(L)})
    return SyncHwConfig(output="worker", code_word=word, **kwargs)


def stim(code, t=1.0, **payload) -> Event:
    if code is not None:
        payload["code"] = code
    return Event(name="STIM_ON", t=t, trial_index=0, payload=payload)


def word_of(states) -> int:
    return sum(1 << i for i in range(3) if states[2 + i])


class Rig:
    def __init__(self, config: SyncHwConfig, monkeypatch=None, writer=None):
        self.cfg = config
        self.rows: list[dict] = []
        if monkeypatch is not None:
            fake_nidaqmx(monkeypatch)
            self.sync = make_sync(config.model_copy(update={"backend": "nidaq"}))
            self.writes = FakeTask.made[0].writes
        else:
            writer = writer or SimulatedLines(list(config.lines))
            self.sync = LineSync(config, writer)
            self.writes = writer.writes
        self.sub = LineSyncSubscriber(
            self.sync, config, clock=MonotonicClock(), emit=lambda e: self.rows.append(e.payload)
        )

    def done(self):
        assert self.sync.drain(5.0)
        self.sub.report()
        self.sync.close()
        return self


class TestConfig:
    def test_a_rig_without_a_word_is_written_as_before(self):
        plain = SyncHwConfig(backend="simulated", event_lines={"STIM_ON": "Dev1/port0/line0"})
        assert "code_word" not in plain.model_dump()
        assert "code_word" not in plain.model_dump(mode="json")
        assert plain.code_word is None

    def test_a_word_round_trips_through_its_own_dump(self):
        config = cfg()
        again = SyncHwConfig.model_validate(config.model_dump(mode="json"))
        assert again == config and again.code_word.max_code == 7

    def test_widths_default_to_the_rigs_pulse(self):
        assert cfg().code_word_pulse_ms() == 2.0 and cfg().code_word_holdoff_ms() == 2.0
        own = cfg(word={"pulse_ms": 5.0})
        assert own.code_word_pulse_ms() == 5.0 and own.code_word_holdoff_ms() == 5.0
        assert cfg(word={"pulse_ms": 5.0, "holdoff_ms": 1.0}).code_word_holdoff_ms() == 1.0

    @pytest.mark.parametrize(
        "change, match",
        [
            ({"word": {"lines": []}}, "names no line"),
            ({"word": {"lines": [L[2], L[2]]}}, "twice"),
            ({"word": {"strobe": L[2]}}, "also one of its code lines"),
            ({"word": {"events": {}}}, "names no event"),
            ({"word": {"pulse_ms": 0}}, "pulse_ms must be > 0"),
            ({"word": {"holdoff_ms": 0}}, "holdoff_ms must be > 0"),
            ({"word": {"lines": ["Dev1/port0/line9"]}}, "not in sync.lines"),
            ({"word": {"lines": [EVENT, L[3]]}}, "both a sync.code_word line and an event"),
            ({"word": {"events": {"SYNC_OUTPUT": "code"}}}, "cannot carry a code word"),
            ({"word": {"strobe": None}, "event_lines": {}, "recorded_bits": {}}, "no strobe"),
        ],
    )
    def test_what_is_refused(self, change, match):
        with pytest.raises(ValidationError, match=match):
            cfg(**change)

    def test_a_word_needs_worker_output(self):
        with pytest.raises(ValidationError, match="code_word need sync.output: worker"):
            SyncHwConfig(
                backend="simulated",
                code_word={"lines": [L[2]], "strobe": L[5], "events": {"STIM_ON": "code"}},
            )

    def test_the_events_own_line_is_strobe_enough(self):
        assert cfg(word={"strobe": None}).code_word.strobe is None


class TestEncoder:
    def test_word_strobe_and_event_pulse_are_one_write(self, monkeypatch):
        rig = Rig(cfg(), monkeypatch)
        rig.sub(stim(5))
        rig.done()
        setup, up, down = rig.writes[:3]
        assert setup == [False] * 6
        # line0 (the event), bits 0 and 2 of the word, and the strobe: one write.
        assert up == [True, False, True, False, True, True]
        assert down == [False] * 6
        assert all(sum(w) in (0, 4) for w in rig.writes), "never a partial word"

    def test_the_record_names_the_word(self):
        rig = Rig(cfg())
        rig.sub(stim(6))
        rig.done()
        event_row, word_row = sorted(rig.rows, key=lambda r: "word" in r)
        assert event_row["lines"] == [EVENT] and "word" not in event_row
        assert word_row["word"] == 6 and word_row["lines"] == [L[3], L[4], STROBE]
        assert word_row["events"] == ["STIM_ON"] and word_row["holdoff_ms"] == 2.0
        # Same write: the same stamps.
        assert word_row["t_rise"] == event_row["t_rise"]
        assert word_row["t_fall"] == event_row["t_fall"]

    def test_width_is_at_least_the_stated_one(self):
        rig = Rig(cfg(word={"pulse_ms": 6.0}, event_pulse_ms={"STIM_ON": 6.0}))
        rig.sub(stim(1))
        rig.done()
        (row,) = [r for r in rig.rows if "word" in r]
        assert row["pulse_ms"] == 6.0
        assert (row["t_fall"] - row["t_rise"]) * 1000.0 >= 6.0

    def test_the_next_word_waits_for_every_code_line_and_the_holdoff(self, monkeypatch):
        rig = Rig(cfg(word={"pulse_ms": 4.0, "holdoff_ms": 8.0}), monkeypatch)
        # Words on different lines: 1 is bit 0, 2 is bit 1. Without the
        # hold-off the second would rise while the first is still up and a
        # decoder would read 3.
        rig.sub(stim(1))
        rig.sub(stim(2, t=1.001))
        rig.done()
        # Every write's code lines, without repeats (the event's own 2 ms
        # pulse falls while the 4 ms word is still up: a write, same word).
        seen = [(word_of(w), bool(w[5])) for w in rig.writes]
        states = [s for i, s in enumerate(seen) if i == 0 or s != seen[i - 1]]
        assert states == [(0, False), (1, True), (0, False), (2, True), (0, False)], (
            "two words with LOW between them, never their union"
        )
        first, second = [r for r in rig.rows if "word" in r]
        gap_ms = (second["t_rise"] - first["t_fall"]) * 1000.0
        assert gap_ms >= 8.0, f"the lines were LOW for {gap_ms:.2f} ms between words"

    def test_a_word_whose_fall_is_reached_late_is_not_merged_with_the_next(self):
        # The second word is waiting when the worker is held in another
        # line's fall for longer than the first word and its hold-off.
        config = cfg(
            word={"pulse_ms": 4.0, "holdoff_ms": 4.0},
            event_lines={"STIM_ON": EVENT, "OTHER": L[1]},
            recorded_bits={"STIM_ON": 0, "OTHER": 1},
        )
        writer = SimulatedLines(list(config.lines))
        write = writer.write

        def stalled(states):
            if len(writer.writes) == 3:
                time.sleep(0.03)
            write(states)

        writer.write = stalled
        rig = Rig(config, writer=writer)
        rig.sub(Event(name="OTHER", t=0.999, trial_index=0))
        time.sleep(0.001)  # so that line1 falls, and stalls, before line0 does
        rig.sub(stim(1))
        rig.sub(stim(1, t=1.001))
        rig.done()
        seen = [(word_of(w), bool(w[5])) for w in rig.writes]
        states = [s for i, s in enumerate(seen) if i == 0 or s != seen[i - 1]]
        assert states == [(0, False), (1, True), (0, False), (1, True), (0, False)]
        first, second = [r for r in rig.rows if "word" in r]
        assert (second["t_rise"] - first["t_fall"]) * 1000.0 >= 4.0

    @pytest.mark.timing
    def test_a_free_line_is_not_held_up_by_a_word(self):
        config = cfg(
            word={"pulse_ms": 30.0},
            event_lines={"STIM_ON": EVENT, "OTHER": L[1]},
            recorded_bits={"STIM_ON": 0, "OTHER": 1},
        )
        rig = Rig(config)
        rig.sub(stim(7))
        time.sleep(0.005)
        rig.sub(Event(name="OTHER", t=2.0, trial_index=0))
        rig.done()
        other = next(r for r in rig.rows if r["events"] == ["OTHER"])
        word = next(r for r in rig.rows if "word" in r)
        assert other["t_rise"] < word["t_fall"], "line1 rose while the word was up"

    def test_zero_is_the_strobe_alone(self):
        rig = Rig(cfg())
        rig.sub(stim(0))
        rig.done()
        assert rig.writes[1] == (True, False, False, False, False, True)
        (row,) = [r for r in rig.rows if "word" in r]
        assert row["word"] == 0 and "word_note" not in row

    def test_a_missing_code_writes_zero_and_says_so(self):
        rig = Rig(cfg())
        rig.sub(stim(None, item="a"))
        rig.done()
        (row,) = [r for r in rig.rows if "word" in r]
        assert row["word"] == 0 and row["word_note"] == NOTE_NO_CODE.format(key="code")

    @pytest.mark.parametrize("bad", [8, 1000, -1, 2.5, "3", True])
    def test_a_code_that_does_not_fit_is_refused_before_any_write(self, bad, monkeypatch):
        rig = Rig(cfg(), monkeypatch)
        with pytest.raises(SyncError, match="Nothing was written"):
            rig.sub(stim(bad))
        rig.done()
        assert all(not any(w) for w in rig.writes), "not even the event's own pulse"

    def test_the_largest_code_fits(self):
        rig = Rig(cfg())
        rig.sub(stim(7))
        rig.done()
        assert word_of(rig.writes[1]) == 7

    def test_two_different_words_on_one_flip_are_refused(self):
        config = cfg(word={"events": {"STIM_ON": "code", "STIM_OFF": "code"}})
        rig = Rig(config)
        rig.sub.after_flip(1.0)
        rig.sub(stim(1))
        rig.sub(Event(name="STIM_OFF", t=1.0, trial_index=0, payload={"code": 2}))
        with pytest.raises(SyncError, match="one word at a time"):
            rig.sub.flip_done()
        rig.sync.close()

    def test_an_event_without_a_word_is_untouched(self):
        config = cfg(
            event_lines={"STIM_ON": EVENT, "OTHER": L[1]},
            recorded_bits={"STIM_ON": 0, "OTHER": 1},
        )
        assert word_commands(config, Event(name="OTHER", t=0.0, trial_index=0)) == ()
        rig = Rig(config)
        rig.sub(Event(name="OTHER", t=0.0, trial_index=0, payload={"code": 3}))
        rig.done()
        assert rig.writes[1] == (False, True, False, False, False, False)

    def test_a_word_with_no_strobe_rides_the_events_pulse(self):
        rig = Rig(cfg(word={"strobe": None}))
        rig.sub(stim(3))
        rig.done()
        assert rig.writes[1] == (True, False, True, True, False, False)


class ShowItem(RunForFrames):
    """A phase that queues STIM_ON with an item's payload on its first flip."""

    name = "show_item"

    def __init__(self, code):
        super().__init__(2, PhaseAction.ADVANCE)
        self._code = code

    def on_enter(self, ctx):
        ctx.emit_on_flip(
            "STIM_ON", {"item": f"i{self._code}", "code": self._code, "presentation": 1}
        )


class TestInASession:
    """A task queues STIM_ON with ``ctx.emit_on_flip(name, payload)``; the
    rig's code word goes out with the event's pulse and is recorded."""

    def session(self, tmp_path, codes, config=None):
        config = config or cfg()

        def build_trial(setup):
            phases = [ShowItem(code) for code in codes]
            return TrialPlan(phases=[*phases, RunForFrames(1, COMPLETED)])

        return build(tmp_path, EventSchema(("STIM_ON",)), rig_sync=config, build_trial=build_trial)

    def test_each_onset_writes_its_code_and_a_record(self, tmp_path):
        runner = self.session(tmp_path, [5, 2])
        runner.run()
        writes = runner._sync._writer.writes
        up = [w for w in writes if w[0]]
        assert [word_of(w) for w in up[:1]] == [5]
        assert sorted({word_of(w) for w in writes if w[5]}) == [2, 5]
        with next(tmp_path.rglob("*_events.csv")).open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        outputs = [json.loads(r["payload_json"]) for r in rows if r["event"] == "SYNC_OUTPUT"]
        assert [o["word"] for o in outputs if "word" in o] == [5, 2]
        snapshot = yaml.safe_load(next(tmp_path.rglob("config_snapshot.yaml")).read_text())
        word = snapshot["config"]["rig"]["devices"]["sync"]["code_word"]
        assert word["lines"] == CODE and word["strobe"] == STROBE

    def test_a_code_that_does_not_fit_stops_the_session(self, tmp_path):
        runner = self.session(tmp_path, [9])
        with pytest.raises(SyncError, match="does not fit sync.code_word's 3 line"):
            runner.run()

    def test_the_words_event_must_be_one_of_the_tasks(self, tmp_path):
        config = cfg(word={"events": {"STIM_ONN": "code"}, "strobe": STROBE})
        with pytest.raises(ConfigError, match="sync.code_word.events"):
            self.session(tmp_path, [1], config)

    def test_a_rig_without_a_word_snapshots_no_code_word_key(self, tmp_path):
        plain = SyncHwConfig(
            backend="simulated",
            output="worker",
            lines={EVENT: 0},
            event_lines={"STIM_ON": EVENT},
            recorded_bits={"STIM_ON": 0},
        )
        runner = self.session(tmp_path, [5], plain)
        runner.run()
        snapshot = yaml.safe_load(next(tmp_path.rglob("config_snapshot.yaml")).read_text())
        assert "code_word" not in snapshot["config"]["rig"]["devices"]["sync"]
        rows = next(tmp_path.rglob("*_events.csv")).read_text()
        assert '"word"' not in rows
