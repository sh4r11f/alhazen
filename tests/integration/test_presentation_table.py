"""Acceptance: a task that declares presentation events, run end to end on
the fakes. The session, not the task, writes ``<base>_presentations.csv``:
one row per item that reached the screen, with scripted gaze, a trial that
was interrupted and its condition served again, a dropped frame, and items
that repeat. Then the paths that carry the table on: the journal and
``recover_run``, the analysis loader, the two exports, session.json, and the
subject's exposure ledger across sessions.

No hardware: the display is the fake or the simulated one, the tracker is
scripted, and the "real rig" of the ledger tests is the device layer faked
where it meets the hardware.
"""

from __future__ import annotations

import csv
import dataclasses
import json
from pathlib import Path

import numpy as np
import pytest

from alhazen import Duration, Model, RigConfig, Task, TrialPlan, outcomes
from alhazen.analysis.export import ExportOptions, _modes_are_private, export_deidentified
from alhazen.analysis.io.session import load_presentations, load_run
from alhazen.config.models import DisplayConfig
from alhazen.core.commands import NullCommands
from alhazen.core.events import EventSchema
from alhazen.core.trial import PhaseAction
from alhazen.data.exposure import ExposureLedger, ExposureRefused, record_run_exposure
from alhazen.data.journal import read_journal
from alhazen.data.paths import find_runs
from alhazen.data.presentations import (
    PRESENTATION_COLUMNS,
    ItemSet,
    PresentationEvents,
    assign_item_codes,
    read_presentations,
)
from alhazen.devices.eyetracker import GazeSample, ScriptedTracker
from alhazen.devices.response import SubjectKeyboard
from alhazen.display.simulated import SimulatedDisplay
from alhazen.paradigms.base import Condition, SimpleSequence
from alhazen.paradigms.config import SchedulerConfig
from alhazen.session import builder as builder_module
from alhazen.session.builder import build_session
from alhazen.session.recover import recover_run
from alhazen.testing import FakeClock
from support import FRAME_S, MONITOR, SessionHarness

OUTCOMES = outcomes(DONE=dict(completed=True, success=True), BREAK=dict(completed=False))
ITEMS = ("set/a", "set/b", "set/c")
CODES = assign_item_codes(ITEMS)
N_FRAMES = 3  # frames each item is asked to stay up


class Show:
    """One item on screen for ``N_FRAMES`` frames. The onset rides the flip
    that shows it; the offset rides the flip that takes it down, except for
    the trial's last item, which is left up for the engine's blank to remove.
    A frame with no gaze sample (a blink) ends the trial as a BREAK."""

    name = "show"

    def __init__(self, item, position, last, role, watch_gaze):
        self._item, self._position, self._last = item, position, last
        self._role, self._watch_gaze = role, watch_gaze
        self._left = N_FRAMES

    def on_enter(self, ctx):
        ctx.emit_on_flip(
            "STIM_ON",
            {
                "item": self._item,
                "code": CODES[self._item],
                "presentation": self._position,
                "role": self._role,
            },
        )

    def on_frame(self, ctx):
        if self._watch_gaze and self._left < N_FRAMES and ctx.inputs.gaze is None:
            return OUTCOMES["BREAK"]
        if self._left <= 0:
            if self._last:
                return OUTCOMES["DONE"]
            ctx.emit_on_flip("STIM_OFF", {"presentation": self._position})
            return PhaseAction.ADVANCE
        self._left -= 1
        return PhaseAction.CONTINUE


def phases_for(items, watch_gaze=True):
    return [
        Show(item, n, n == len(items), "adapter" if n == 1 else "test", watch_gaze)
        for n, item in enumerate(items, start=1)
    ]


def rows_of(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def sample(t, x_px, y_px=540.0):
    """Screen px, origin top-left: (960, 540) is the centre of the harness's
    screen, which is 40 px to the degree."""
    return (t, GazeSample(gx=x_px, gy=y_px, t=t))


@pytest.fixture
def session(tmp_path):
    """Four served trials of two conditions: the gaze goes dark during the
    first trial's second item, so trials 1 and 2 break and both conditions
    are served again as trials 3 and 4, with the gaze 1 degree right of
    centre. The interval that ends trial 3's first item is a dropped frame."""
    clock = FakeClock()
    script = [sample(0.0, 960.0), (5 * FRAME_S, None), sample(9 * FRAME_S, 1000.0)]
    harness = SessionHarness(
        tmp_path,
        clock=clock,
        tracker=ScriptedTracker(script, clock),
        build_trial=lambda setup: TrialPlan(
            phases=phases_for(setup.condition.params["items"].split())
        ),
        declared_events=("STIM_ON", "STIM_OFF"),
        declared_outcomes=OUTCOMES,
        source=SimpleSequence(
            [Condition({"items": "set/a set/b"}), Condition({"items": "set/b set/a set/c"})],
            n_repeats=1,
            rng=np.random.default_rng(0),
        ),
        presentations=PresentationEvents(),
        exposure_before={"set/a": 4},
    )

    class DropOne:
        """Stretch one flip: the 13th, which takes trial 3's first item down."""

        def __init__(self, display):
            self._flip, self._display = display.flip, display

        def __call__(self, clear=True):
            if self._display.flip_count == 12:
                self._display.next_flip_extra = 2 * FRAME_S
            self._flip(clear)

    harness.display.flip = DropOne(harness.display)
    harness.runner.run()
    return harness


class TestTheTable:
    def test_one_row_per_item_that_reached_the_screen_whatever_the_outcome(self, session):
        rows = rows_of(session.paths.presentations_path)
        assert list(rows[0]) == list(PRESENTATION_COLUMNS)
        assert [
            (r["trial_index"], r["attempt"], r["presentation"], r["item"], r["code"], r["role"])
            for r in rows
        ] == [
            # Trial 1 broke during its second item; trial 2 during its first.
            ("1", "1", "1", "set/a", "1", "adapter"),
            ("1", "1", "2", "set/b", "2", "test"),
            ("2", "1", "1", "set/b", "2", "adapter"),
            # Both conditions served again: attempt 2.
            ("3", "2", "1", "set/a", "1", "adapter"),
            ("3", "2", "2", "set/b", "2", "test"),
            ("4", "2", "1", "set/b", "2", "adapter"),
            ("4", "2", "2", "set/a", "1", "test"),
            ("4", "2", "3", "set/c", "3", "test"),
        ]
        assert [(r["trial_outcome"], r["trial_completed"]) for r in rows] == [
            ("BREAK", "False"),
            ("BREAK", "False"),
            ("BREAK", "False"),
            *[("DONE", "True")] * 5,
        ]

    def test_onsets_and_offsets_are_the_flip_times_of_the_events(self, session):
        rows = rows_of(session.paths.presentations_path)
        events = rows_of(session.paths.events_path)
        onsets = [e["t"] for e in events if e["event"] == "STIM_ON"]
        assert [r["onset_s"] for r in rows] == onsets
        offsets = {
            (e["trial_index"], json.loads(e["payload_json"])["presentation"]): e["t"]
            for e in events
            if e["event"] == "STIM_OFF"
        }
        ends = {e["trial_index"]: e["t"] for e in events if e["event"] == "TRIAL_END"}
        for row in rows:
            key = (row["trial_index"], int(row["presentation"]))
            # Its own offset event; or, for the item a trial ended on, the
            # flip that blanked the screen, which is the trial's last.
            assert float(row["offset_s"]) == pytest.approx(
                float(offsets[key]) if key in offsets else float(ends[row["trial_index"]])
            )
            assert float(row["offset_s"]) > float(row["onset_s"])

    def test_frames_and_dropped_frames_come_from_the_frame_log(self, session):
        rows = rows_of(session.paths.presentations_path)
        frames = rows_of(session.paths.frames_path)
        for row in rows:
            during = [
                f
                for f in frames
                if f["trial_index"] == row["trial_index"]
                and float(row["onset_s"]) + 1e-5 < float(f["t"]) <= float(row["offset_s"]) + 1e-5
            ]
            assert int(row["n_frames"]) == len(during)
            # Refreshes missed: none without a late interval, at least one with.
            late = sum(f["dropped"] == "True" for f in during)
            assert (int(row["n_dropped"]) > 0) == (late > 0)
            assert int(row["offset_frame"]) - int(row["onset_frame"]) == len(during)
        assert [r["n_frames"] for r in rows] == ["3", "2", "2", "3", "4", "3", "3", "4"]
        assert [r["onset_frame"] for r in rows] == ["0", "4", "0", "0", "4", "0", "4", "8"]
        # The one stretched flip, and only where it fell: one late interval
        # of three refreshes, so two refreshes missed.
        assert sum(f["dropped"] == "True" for f in frames) == 1
        assert [r["n_dropped"] for r in rows] == ["0", "0", "0", "2", "0", "0", "0", "0"]

    def test_gaze_is_summarized_over_the_samples_while_the_item_was_up(self, session):
        rows = rows_of(session.paths.presentations_path)
        gaze = read_journal(session.paths.journal_path).gaze
        assert gaze, "the session journalled no gaze"
        first = rows[0]
        # Trial 1, first item: at the centre, every sample valid.
        assert float(first["gaze_x_dva"]) == pytest.approx(0.0)
        assert float(first["gaze_max_dev_dva"]) == pytest.approx(0.0)
        assert first["gaze_n_missing"] == "0"
        # Its second item and trial 2's only one: the gaze was dark, so each
        # sample is missing and there is no position to average.
        for dark in rows[1:3]:
            assert int(dark["gaze_n_missing"]) >= 1
            assert (dark["gaze_x_dva"], dark["gaze_y_dva"], dark["gaze_max_dev_dva"]) == ("",) * 3
        # From trial 3 on: 40 px right of centre is 1 degree, on the midline.
        for row in rows[3:]:
            assert float(row["gaze_x_dva"]) == pytest.approx(1.0)
            assert float(row["gaze_y_dva"]) == pytest.approx(0.0)
            assert float(row["gaze_max_dev_dva"]) == pytest.approx(1.0)
            assert row["gaze_n_missing"] == "0"

    def test_lags_and_counts_run_over_the_whole_session(self, session):
        rows = rows_of(session.paths.presentations_path)
        assert [r["n_in_session"] for r in rows] == ["0", "0", "1", "1", "2", "3", "2", "0"]
        assert [r["lag_presentations"] for r in rows] == ["", "", "0", "2", "1", "0", "2", ""]
        previous_offset: dict[str, float] = {}
        for row in rows:
            if row["item"] in previous_offset:
                assert float(row["lag_s"]) == pytest.approx(
                    float(row["onset_s"]) - previous_offset[row["item"]]
                )
            else:
                assert row["lag_s"] == ""
            previous_offset[row["item"]] = float(row["offset_s"])
        # What the ledger said the subject had seen before: 4 of one item.
        assert [r["n_before_session"] for r in rows] == ["4", "0", "0", "4", "0", "0", "4", "0"]

    def test_a_task_that_declares_nothing_writes_no_table(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=2)
        harness.runner.run()
        assert not harness.paths.presentations_path.exists()
        assert not list(harness.paths.run_dir.glob("*presentations*"))
        assert "presentations" not in harness.paths.journal_path.read_text()
        card = json.loads(harness.paths.session_json_path.read_text())
        assert "presentations" not in card and "presentations" not in card["files"]


class TestRecovery:
    def test_the_journal_holds_each_trials_rows(self, session):
        journalled = read_journal(session.paths.journal_path).presentations
        written = rows_of(session.paths.presentations_path)
        assert len(journalled) == len(written) == 8
        assert [(r["trial_index"], r["attempt"], r["item"]) for r in journalled] == [
            (int(r["trial_index"]), int(r["attempt"]), r["item"]) for r in written
        ]

    def test_recover_rebuilds_the_table_byte_for_byte(self, session):
        path = session.paths.presentations_path
        as_written = path.read_bytes()
        path.unlink()
        # As a run that never reached teardown is found: still "running".
        card_path = session.paths.session_json_path
        card = json.loads(card_path.read_text())
        card["status"] = "running"
        card_path.write_text(json.dumps(card))

        found = recover_run(session.paths.run_dir)

        assert path.read_bytes() == as_written
        assert found.n_presentations == 8
        # A harness run is no real data: the ledger is not written.
        assert found.exposure.startswith("not recorded")

    def test_a_run_cut_short_keeps_the_rows_journalled_so_far(self, session):
        journal = session.paths.journal_path
        lines = journal.read_text().splitlines(keepends=True)
        # Cut after the second trial's rows, mid-line, as a power cut would.
        cut = [i for i, line in enumerate(lines) if '"type":"presentations"' in line][1]
        journal.write_text("".join(lines[: cut + 1]) + lines[cut + 1][:20])
        session.paths.presentations_path.unlink()

        found = recover_run(session.paths.run_dir, force=True)

        rows = rows_of(session.paths.presentations_path)
        assert [(r["trial_index"], r["item"]) for r in rows] == [
            ("1", "set/a"),
            ("1", "set/b"),
            ("2", "set/b"),
        ]
        assert found.n_presentations == 3


class TestTheLoader:
    def test_the_table_is_a_typed_frame_on_the_run(self, session):
        run = load_run(session.paths.run_dir, verify=False)
        table = run.presentations
        assert list(table.columns) == list(PRESENTATION_COLUMNS)
        assert len(table) == 8
        assert str(table["trial_index"].dtype) == str(table["attempt"].dtype) == "Int64"
        assert table["trial_completed"].tolist() == [False] * 3 + [True] * 5
        assert load_presentations(session.paths.run_dir).equals(table)

    def test_it_joins_to_the_trials_table_on_trial_index_and_attempt(self, session):
        run = load_run(session.paths.run_dir, verify=False)
        joined = run.presentations_with_trials()
        assert len(joined) == len(run.presentations) == 8
        assert (joined["outcome"] == joined["trial_outcome"]).all()
        assert joined["items"].tolist() == (
            ["set/a set/b"] * 2 + ["set/b set/a set/c"] + ["set/a set/b"] * 2
            + ["set/b set/a set/c"] * 3
        )  # fmt: skip
        # Plain pandas does the same: the keys are unique in the trials table.
        plain = run.presentations.merge(
            run.trials.astype({"trial_index": "Int64", "attempt": "Int64"}),
            on=["trial_index", "attempt"],
            validate="many_to_one",
        )
        assert len(plain) == 8

    def test_a_run_without_the_file_has_an_empty_frame(self, tmp_path):
        harness = SessionHarness(tmp_path, n_trials=1)
        harness.runner.run()
        run = load_run(harness.paths.run_dir, verify=False)
        assert run.presentations.empty
        assert run.presentations_with_trials().empty


# ---------------------------------------------------------------------------
# build_session: session.json, the item-to-code mapping and the ledger
# ---------------------------------------------------------------------------


class Params(Model):
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=1, shuffle=False)
    iti: Duration = Duration(ms=0)
    subject_kind: str = "human"


class ShowingTask(Task):
    name = "showing"
    events = EventSchema(("STIM_ON", "STIM_OFF"))
    outcomes = OUTCOMES
    params_model = Params
    presentations = PresentationEvents()

    def __init__(self, params):
        super().__init__(params)
        self.exposure_at_make_source = None
        self.exposure_in_setup = None

    def item_set(self):
        return ItemSet("faces", ITEMS, {"set/a": "0a0a"})

    def conditions(self, rng):
        return [Condition({"items": "set/a set/b"}), Condition({"items": "set/b set/c"})]

    def make_source(self, params, rng):
        # A design may pick novel or familiar items here, before trial 1.
        self.exposure_at_make_source = self.exposure
        return super().make_source(params, rng)

    def build_trial(self, setup):
        self.exposure_in_setup = setup.exposure
        return TrialPlan(
            phases=phases_for(setup.condition.params["items"].split(), watch_gaze=False)
        )


class UndeclaredSetTask(ShowingTask):
    name = "showing-no-set"

    def item_set(self):
        return None


class BenchDisplay(SimulatedDisplay):
    """A fake of the device layer standing where the monitor is."""

    kind = "psychopy"
    window = None


@pytest.fixture
def bench(monkeypatch):
    """A real rig as far as the session can tell: the PsychoPy display faked
    where it meets the hardware, so run mode starts and records real data."""
    monkeypatch.setattr(
        builder_module,
        "PsychoPyDisplay",
        lambda monitor, windowed=False: BenchDisplay(monitor.refresh_rate_hz, frame_period_s=0.0),
    )
    monkeypatch.setattr(builder_module, "KeyboardCommands", NullCommands)


def run_session(tmp_path, task, *, session=1, real=False, **kwargs):
    """Run one session and return (its run folder, its session.json)."""
    data = tmp_path / "data"
    extra = dict(kwargs)
    if real:
        extra.setdefault("mode", "run")
        extra["response"] = SubjectKeyboard(key_getter=list, wheel_getter=lambda: 0.0)
        extra["live_monitor"] = False
    build_session(
        rig=RigConfig(
            monitor=MONITOR,
            display=DisplayConfig(backend="psychopy" if real else "simulated"),
            data_root=data,
        ),
        subject="s01",
        session=session,
        run=1,
        task=task,
        seed=1,
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20260923",
        **extra,
    ).run()
    root = data if not extra.get("rehearsal") else data.with_name("data-rehearsal")
    (run_dir,) = root.glob(f"v*/sub-s01/ses-{session:03d}/run-*")
    return run_dir, json.loads((run_dir / "session.json").read_text())


class TestSessionJson:
    def test_the_file_the_declaration_and_the_item_codes_are_on_the_card(self, tmp_path):
        run_dir, card = run_session(tmp_path, ShowingTask(Params()))
        (table,) = run_dir.glob("*_presentations.csv")
        assert card["files"]["presentations"] == table.name
        declared = card["presentations"]
        assert (declared["onset"], declared["offset"]) == ("STIM_ON", "STIM_OFF")
        assert declared["image_set"] == "faces"
        # The whole declared set, shown or not, by the one shared function.
        assert (
            declared["codes"]
            == assign_item_codes(ITEMS)
            == {
                "set/a": 1,
                "set/b": 2,
                "set/c": 3,
            }
        )
        assert declared["checksums"] == {"set/a": "0a0a"}
        assert {r["item"]: int(r["code"]) for r in read_presentations(table)} == declared["codes"]

    def test_without_a_declared_set_the_codes_are_the_ones_the_events_carried(self, tmp_path):
        _, card = run_session(tmp_path, UndeclaredSetTask(Params()))
        assert card["presentations"]["image_set"] == ""
        assert card["presentations"]["codes"] == {"set/a": 1, "set/b": 2, "set/c": 3}

    def test_the_manifest_covers_the_table(self, tmp_path):
        run_dir, _ = run_session(tmp_path, ShowingTask(Params()))
        assert load_run(run_dir).manifest_problems == []
        assert "_presentations.csv" in (run_dir / "manifest.yaml").read_text()


class TestTheLedgerAcrossSessions:
    def test_a_real_session_records_and_the_next_one_reads_it(self, tmp_path, bench):
        first = ShowingTask(Params())
        run_one, card_one = run_session(tmp_path, first, session=1, real=True)
        assert card_one["simulated"] is None
        assert card_one["presentations"]["ledger"]["write"] is True
        # Nothing seen before the first session, and the task could ask.
        assert first.exposure_at_make_source.available
        assert first.exposure_at_make_source.counts() == {}
        assert {r["n_before_session"] for r in read_presentations(table_of(run_one))} == {"0"}

        second = ShowingTask(Params())
        run_two, _ = run_session(tmp_path, second, session=2, real=True)
        # set/a and set/c once each, set/b in both trials.
        seen = {"set/a": 1, "set/b": 2, "set/c": 1}
        assert second.exposure_at_make_source.counts() == seen
        assert second.exposure_in_setup is second.exposure_at_make_source
        assert second.exposure_in_setup.count("set/b") == 2
        assert second.exposure_in_setup.novel([*ITEMS, "set/z"]) == ["set/z"]
        assert {
            r["item"]: r["n_before_session"] for r in read_presentations(table_of(run_two))
        } == {item: str(n) for item, n in seen.items()}

        ledger = ExposureLedger(tmp_path / "data")
        assert ledger.id_totals("s01", "faces") == {"set/a": 2, "set/b": 4, "set/c": 2}
        totals = {row["item"]: row for row in ledger.totals("s01")}
        assert totals["set/a"]["checksum"] == "0a0a" and totals["set/a"]["n_sessions"] == 2
        assert totals["set/a"]["first_date"] == totals["set/a"]["last_date"] == "2026-09-23"
        assert totals["set/b"]["total_s"] > 0
        assert (ledger.csv_dir / "exposure.csv").is_file()

        # Recording a session that is in the ledger changes nothing.
        before = ledger.path.read_bytes()
        assert record_run_exposure(run_one).recorded is False
        assert record_run_exposure(run_two).recorded is False
        assert ledger.path.read_bytes() == before

    def test_a_recovered_real_run_is_recorded_later_and_once(self, tmp_path, bench):
        run_dir, _ = run_session(tmp_path, ShowingTask(Params()), real=True)
        ledger = ExposureLedger(tmp_path / "data")
        counts = ledger.id_totals("s01")
        # As if teardown never ran: no table, no ledger entry.
        (tmp_path / "data" / "exposure" / "exposure.sqlite3").unlink()
        table_of(run_dir).unlink()

        found = recover_run(run_dir, force=True)
        assert (found.n_presentations, found.exposure) == (4, "recorded")
        assert ledger.id_totals("s01") == counts
        assert recover_run(run_dir, force=True).exposure == "already recorded"
        assert ledger.id_totals("s01") == counts

    def test_a_simulated_session_reads_the_ledger_and_never_writes_it(self, tmp_path, bench):
        run_session(tmp_path, ShowingTask(Params()), session=1, real=True)
        ledger = ExposureLedger(tmp_path / "data")
        as_recorded = ledger.path.read_bytes()

        task = ShowingTask(Params())
        run_dir, card = run_session(tmp_path, task, session=2)
        assert card["simulated"]["devices"] == ["display"]
        record = card["presentations"]["ledger"]
        assert (record["read"], record["write"]) == (True, False) and record["reason"]
        # It read what the real session left ...
        assert task.exposure_in_setup.counts() == {"set/a": 1, "set/b": 2, "set/c": 1}
        assert {r["n_before_session"] for r in read_presentations(table_of(run_dir))} == {"1", "2"}
        # ... and left the ledger as it was, even when asked directly.
        assert ledger.path.read_bytes() == as_recorded
        with pytest.raises(ExposureRefused):
            record_run_exposure(run_dir)
        assert ledger.path.read_bytes() == as_recorded

    @pytest.mark.parametrize("mode", ["simulate", "demo", "test", "movie"])
    def test_no_ledger_is_started_by_a_session_that_is_not_real_data(self, tmp_path, mode):
        task = ShowingTask(Params())
        run_dir, card = run_session(tmp_path, task, mode=mode)
        assert card["presentations"]["ledger"]["write"] is False
        assert not (tmp_path / "data" / "exposure").exists()
        # No ledger to read either: the count is not known, so it is empty.
        assert not task.exposure_in_setup.available
        assert {r["n_before_session"] for r in read_presentations(table_of(run_dir))} == {""}

    def test_a_rehearsal_in_run_mode_does_not_write(self, tmp_path):
        run_dir, card = run_session(tmp_path, ShowingTask(Params()), mode="run", rehearsal=True)
        assert card["presentations"]["ledger"]["write"] is False
        assert not (tmp_path / "data" / "exposure").exists()
        assert not (tmp_path / "data-rehearsal" / "exposure").exists()
        with pytest.raises(ExposureRefused):
            record_run_exposure(run_dir)

    def test_a_task_that_declares_nothing_is_handed_no_exposure(self, tmp_path):
        class Plain(ShowingTask):
            name = "plain"
            presentations = None

        task = Plain(Params())
        run_dir, card = run_session(tmp_path, task)
        assert task.exposure_in_setup is None and task.exposure is None
        assert "presentations" not in card and "presentations" not in card["files"]
        assert not list(run_dir.glob("*presentations*"))
        assert not (tmp_path / "data" / "exposure").exists()


def table_of(run_dir: Path) -> Path:
    (table,) = run_dir.glob("*_presentations.csv")
    return table


# Where file modes cannot be checked (Windows) an export must be told the
# folders are private, as a person exporting there has to say.
UNVERIFIED_OK = ExportOptions(accept_unverified_permissions=not _modes_are_private())


class TestExports:
    @pytest.fixture
    def data_root(self, tmp_path, bench):
        run_session(tmp_path, ShowingTask(Params()), real=True)
        return tmp_path / "data"

    def test_the_pseudonymized_copy_holds_the_table_and_the_codes(self, data_root, tmp_path):
        out = tmp_path / "export"
        export_deidentified(data_root, out, options=UNVERIFIED_OK, shuffle=lambda ids: None)

        (run,) = find_runs(out)
        (table,) = run.path.glob("*_presentations.csv")
        assert "s01" not in table.name
        (source,) = data_root.rglob("*_presentations.csv")
        assert table.read_text() == source.read_text()
        card = json.loads((run.path / "session.json").read_text())
        assert card["files"]["presentations"] == table.name
        assert card["presentations"]["codes"] == {"set/a": 1, "set/b": 2, "set/c": 3}
        # Where the ledger is, is a path on the rig; the ledger itself holds
        # every subject's id. Neither is shared.
        assert "ledger" not in card["presentations"]
        assert not list(out.rglob("exposure*"))
        assert len(load_run(run.path).presentations) == 4

    def test_the_bids_copy_has_the_table_as_tsv_with_every_column_described(
        self, data_root, tmp_path
    ):
        out = tmp_path / "bids"
        export_deidentified(
            data_root,
            out,
            options=dataclasses.replace(UNVERIFIED_OK, layout="bids"),
            shuffle=lambda ids: None,
        )
        (tsv,) = out.glob("sub-*/ses-*/beh/*_presentations.tsv")
        lines = tsv.read_text().splitlines()
        assert lines[0].split("\t") == list(PRESENTATION_COLUMNS)
        assert len(lines) == 5
        # No tracker on this rig: the gaze cells are n/a, as BIDS spells empty.
        assert lines[1].split("\t")[12:16] == ["n/a"] * 4
        sidecar = json.loads(tsv.with_suffix(".json").read_text())
        assert set(sidecar) == set(PRESENTATION_COLUMNS)
        assert all(entry["Description"] for entry in sidecar.values())
        assert (out / ".bidsignore").read_text().splitlines() == [
            "export.json",
            "*_presentations.tsv",
            "*_presentations.json",
        ]
