"""Acceptance: one item identity for a session, on the simulated display.

A task that declares image sets and presentation events gets one
item-to-code mapping: the 1-based positions of the sorted item ids
(``data.presentations.assign_item_codes``). The image set's manifest, the
payloads of the image events, session.json's ``display.image_sets`` and
``presentations``, and ``<base>_presentations.csv`` all carry it. An id two
sets share is refused, and a task that declares no presentation events
writes what it wrote before.

No hardware: the simulated display and a scripted tracker.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from alhazen import Duration, Model, RigConfig, Task, TrialPlan, build_session, outcomes
from alhazen.analysis.io.session import load_presentations
from alhazen.config.models import DisplayConfig
from alhazen.core.commands import NullCommands
from alhazen.core.events import EventSchema
from alhazen.core.trial import PhaseAction
from alhazen.data.exposure import ExposureLedger, ExposureRefused, record_run_exposure
from alhazen.data.journal import read_journal
from alhazen.data.presentations import (
    ItemSet,
    PresentationEvents,
    assign_item_codes,
    read_presentations,
)
from alhazen.devices.eyetracker import GazeSample, ScriptedTracker
from alhazen.devices.response import SubjectKeyboard
from alhazen.display.simulated import SimulatedDisplay
from alhazen.errors import ConfigError
from alhazen.paradigms.base import Condition
from alhazen.paradigms.config import SchedulerConfig
from alhazen.session import builder as builder_module
from alhazen.session.recover import recover_run
from alhazen.stimuli import item_codes, load_image_set, session_item_codes, session_item_set
from alhazen.stimuli.generators import gabor, walsh_pattern
from alhazen.stimuli.imageprep import PreparationSettings, SourceImage, prepare_image_set
from alhazen.testing import FakeClock
from support import MONITOR, load_example_task

EXAMPLE = Path(__file__).parents[2] / "examples" / "image_sequence"
IDS = ["gabor-045", "walsh-2-3", "walsh-5-1"]
CODES = {"gabor-045": 1, "walsh-2-3": 2, "walsh-5-1": 3}


@pytest.fixture(scope="module")
def module():
    return load_example_task(EXAMPLE)


def rows_of(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def run(task, tmp_path, *, tracked=True):
    """One simulated session; (its run folder, its session.json)."""
    clock = FakeClock()
    centre = GazeSample(gx=MONITOR.width_px / 2, gy=MONITOR.height_px / 2, t=0.0)
    build_session(
        rig=RigConfig(
            monitor=MONITOR, display=DisplayConfig(backend="simulated"), data_root=tmp_path
        ),
        subject="demo",
        session=1,
        run=1,
        task=task,
        seed=1,
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20260826",
        **({"tracker": ScriptedTracker([(0.0, centre)], clock), "clock": clock} if tracked else {}),
    ).run()
    (run_dir,) = tmp_path.glob("v*/sub-demo/ses-001/run-*")
    return run_dir, json.loads((run_dir / "session.json").read_text())


def example_task(module, cls=None):
    return (cls or module.ImageSequenceTask)(
        module.ImageSequenceParams(stimulus_frames=4, blank_frames=2)
    )


class TestTheExampleHasOneMapping:
    @pytest.fixture
    def session(self, module, tmp_path):
        task = example_task(module)
        run_dir, card = run(task, tmp_path)
        return task, run_dir, card

    def test_the_code_is_the_sorted_position_whoever_assigns_it(self, module):
        image_set = load_image_set(EXAMPLE / "imageset")
        assert (
            assign_item_codes(image_set.ids)
            == item_codes(reversed(image_set.ids))
            == image_set.codes()
            == session_item_codes([image_set])
            == session_item_set([image_set]).codes
            == CODES
        )

    def test_the_manifest_the_card_the_events_and_the_table_agree(self, session):
        task, run_dir, card = session
        manifest = task.image_set().manifest
        sha = {item.id: item.sha256 for item in manifest.items}
        assert sorted(sha) == IDS

        # session.json, twice: what the display showed, what the table holds.
        shown = card["display"]["image_sets"]
        declared = card["presentations"]
        assert shown["codes"] == declared["codes"] == CODES
        (entry,) = shown["sets"]
        assert [(i["item"], i["code"], i["sha256"]) for i in entry["items"]] == [
            (item.id, CODES[item.id], item.sha256) for item in manifest.items
        ]
        assert declared["image_set"] == entry["name"] == manifest.name
        assert declared["checksums"] == sha
        assert "sets" not in declared  # one set: its name says it all
        assert entry["manifest_sha256"] == task.image_set().manifest_sha256

        # The events, one onset and one offset per picture.
        events = [r for r in rows_of(next(run_dir.glob("*_events.csv"))) if r["payload_json"]]
        onsets = [r for r in events if r["event"] == "STIM_ON"]
        offsets = [r for r in events if r["event"] == "STIM_OFF"]
        assert len(onsets) == len(offsets) == 6 * 3
        for row in onsets + offsets:
            payload = json.loads(row["payload_json"])
            assert payload["code"] == CODES[payload["item"]]

        # The table: a row per onset, same trial, position, item, code, flip.
        table = read_presentations(next(run_dir.glob("*_presentations.csv")))
        assert len(table) == len(onsets)
        for row, on, off in zip(table, onsets, offsets, strict=True):
            payload = json.loads(on["payload_json"])
            assert (row["trial_index"], row["presentation"], row["item"], row["code"]) == (
                on["trial_index"],
                str(payload["presentation"]),
                payload["item"],
                str(payload["code"]),
            )
            assert int(row["code"]) == CODES[row["item"]]
            assert row["role"] == payload["role"] == "test"
            assert float(row["onset_s"]) == pytest.approx(float(on["t"]))
            assert float(row["offset_s"]) == pytest.approx(float(off["t"]))
            assert row["n_frames"] == "4"
        assert {row["item"] for row in table} == set(IDS)
        assert card["files"]["presentations"] == next(run_dir.glob("*_presentations.csv")).name

    def test_a_simulated_session_reads_the_ledger_and_does_not_write_it(self, session):
        task, run_dir, card = session
        assert card["presentations"]["ledger"]["write"] is False
        assert not ExposureLedger(run_dir.parents[3]).exists()
        table = read_presentations(next(run_dir.glob("*_presentations.csv")))
        assert {row["n_before_session"] for row in table} == {""}

    def test_a_task_that_does_not_opt_in_writes_what_it_wrote_before(self, module, tmp_path):
        """The same task without the declaration: no table, no record, and
        the events, the trials and display.image_sets are the same."""

        class OptedOut(module.ImageSequenceTask):
            presentations = None

        in_dir, in_card = run(example_task(module), tmp_path / "in")
        out_dir, out_card = run(example_task(module, OptedOut), tmp_path / "out")

        assert not list(out_dir.glob("*presentations*"))
        assert "presentations" not in out_card and "presentations" not in out_card["files"]
        assert not (tmp_path / "out" / "exposure").exists()
        assert sorted(p.name for p in in_dir.iterdir() if "presentations" not in p.name) == sorted(
            p.name for p in out_dir.iterdir()
        )
        for table in ("_events.csv", "_trials.csv"):
            assert rows_of(next(in_dir.glob(f"*{table}"))) == rows_of(
                next(out_dir.glob(f"*{table}"))
            )
        assert out_card["display"]["image_sets"] == in_card["display"]["image_sets"]
        journal = next(out_dir.glob("*journal*")).read_text()
        assert '"presentations"' not in journal


# ---------------------------------------------------------------------------
# Several sets in one session
# ---------------------------------------------------------------------------


def make_set(root, name, ids):
    result = prepare_image_set(
        [
            SourceImage(
                item_id,
                gabor(32, 2.0) if n == 0 else walsh_pattern(4, 1, 1 + n, 32),
                class_="pattern",
                source="generated in a test",
                licence="CC0-1.0",
            )
            for n, item_id in enumerate(ids)
        ],
        root,
        name=name,
        version="1",
        settings=PreparationSettings(canvas_px=32),
    )
    assert result.image_set is not None
    return result.image_set


class Show:
    """One item for two frames: STIM_ON on the flip that shows it, STIM_OFF
    on the flip that takes it down."""

    name = "show"

    def __init__(self, item, code, position, last):
        self.payload = {"item": item, "code": code, "presentation": position, "role": "test"}
        self.last, self.left = last, 2

    def on_enter(self, ctx):
        ctx.emit_on_flip("STIM_ON", self.payload)

    def on_frame(self, ctx):
        if self.left <= 0:
            ctx.emit_on_flip("STIM_OFF", self.payload)
            return OUTCOMES["DONE"] if self.last else PhaseAction.ADVANCE
        self.left -= 1
        return PhaseAction.CONTINUE

    def on_exit(self, ctx):
        pass


OUTCOMES = outcomes(DONE=dict(completed=True, success=True))


class Params(Model):
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=1, shuffle=False)
    iti: Duration = Duration(ms=0)
    subject_kind: str = "human"


class TwoSetTask(Task):
    name = "two-sets"
    events = EventSchema(("STIM_ON", "STIM_OFF"))
    outcomes = OUTCOMES
    params_model = Params
    presentations = PresentationEvents()

    def __init__(self, sets, item_set=None):
        super().__init__(Params())
        self._sets, self._item_set = list(sets), item_set

    def image_sets(self):
        return self._sets

    def item_set(self):
        return self._item_set

    def conditions(self, rng):
        return [Condition({"items": " ".join(i for s in self._sets for i in s.ids)})]

    def build_trial(self, setup):
        codes = session_item_codes(self._sets)
        items = setup.condition.params["items"].split()
        return TrialPlan(
            phases=[
                Show(item, codes[item], n, n == len(items)) for n, item in enumerate(items, start=1)
            ]
        )


class TestSeveralSets:
    def test_the_codes_run_over_every_set_and_each_item_keeps_its_set(self, tmp_path):
        first = make_set(tmp_path / "one", "one", ["b", "d"])
        second = make_set(tmp_path / "two", "two", ["c", "a"])
        run_dir, card = run(TwoSetTask([first, second]), tmp_path / "data", tracked=False)
        codes = {"a": 1, "b": 2, "c": 3, "d": 4}
        declared = card["presentations"]
        assert declared["codes"] == card["display"]["image_sets"]["codes"] == codes
        assert declared["image_set"] == ""
        assert declared["sets"] == {"a": "two", "b": "one", "c": "two", "d": "one"}
        assert declared["checksums"] == {
            item.id: item.sha256 for s in (first, second) for item in s.manifest.items
        }
        for entry in card["display"]["image_sets"]["sets"]:
            for item in entry["items"]:
                assert item["code"] == codes[item["item"]]
                assert declared["sets"][item["item"]] == entry["name"]
        table = read_presentations(next(run_dir.glob("*_presentations.csv")))
        assert [(r["item"], r["code"]) for r in table] == [
            ("b", "2"),
            ("d", "4"),
            ("c", "3"),
            ("a", "1"),
        ]

    def test_an_id_two_sets_share_is_refused_before_the_session(self, tmp_path):
        first = make_set(tmp_path / "one", "one", ["a", "b"])
        second = make_set(tmp_path / "two", "two", ["b", "c"])
        with pytest.raises(ConfigError, match="'b' is in image sets 'one' and 'two'"):
            session_item_set([first, second])
        with pytest.raises(ConfigError, match="'b' is in image sets 'one' and 'two'"):
            run(TwoSetTask([first, second]), tmp_path / "data", tracked=False)
        assert not list((tmp_path / "data").rglob("session.json"))

    def test_an_item_set_that_lists_other_ids_than_the_image_sets_is_refused(self, tmp_path):
        only = make_set(tmp_path / "one", "one", ["a", "b"])
        with pytest.raises(ConfigError, match="one item-to-code mapping"):
            run(
                TwoSetTask([only], ItemSet("one", ("a", "b", "z"))),
                tmp_path / "data",
                tracked=False,
            )

    def test_an_item_set_that_agrees_keeps_the_manifests_checksums_and_sets(self, tmp_path):
        """An explicit item_set with the image sets' ids: what the manifests
        verified (each file's checksum, each item's set) is still what the
        session records and the ledger is read and written under."""
        first = make_set(tmp_path / "one", "one", ["a", "b"])
        second = make_set(tmp_path / "two", "two", ["c"])
        sha = {item.id: item.sha256 for s in (first, second) for item in s.manifest.items}
        explicit = ItemSet("", ("c", "b", "a"), sets={"a": "one", "b": "one", "c": "two"})
        _, card = run(TwoSetTask([first, second], explicit), tmp_path / "data", tracked=False)
        declared = card["presentations"]
        assert declared["checksums"] == sha
        assert declared["sets"] == {"a": "one", "b": "one", "c": "two"}
        assert declared["codes"] == card["display"]["image_sets"]["codes"]

        # One set, named as the image set names itself, with one checksum given.
        only = make_set(tmp_path / "solo", "solo", ["a", "b"])
        sha = {item.id: item.sha256 for item in only.manifest.items}
        _, card = run(
            TwoSetTask([only], ItemSet("solo", ("b", "a"), {"a": sha["a"]})),
            tmp_path / "data-solo",
            tracked=False,
        )
        assert card["presentations"]["image_set"] == "solo"
        assert card["presentations"]["checksums"] == sha

    def test_an_item_set_that_renames_the_set_or_changes_a_checksum_is_refused(self, tmp_path):
        only = make_set(tmp_path / "one", "one", ["a", "b"])
        with pytest.raises(ConfigError, match="under its image set's name"):
            run(TwoSetTask([only], ItemSet("renamed", ("b", "a"))), tmp_path / "data")
        with pytest.raises(ConfigError, match="another checksum"):
            run(TwoSetTask([only], ItemSet("one", ("b", "a"), {"a": "0000"})), tmp_path / "data")

    def test_the_ledger_files_each_item_under_its_own_set(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        rows = [{"item": "a", "onset_s": 1.0, "offset_s": 1.5}, {"item": "b", "onset_s": 2.0}]
        ledger.record_session(
            "s1",
            subject="s01",
            date="20260826",
            image_set="",
            presentations=rows,
            sets={"a": "two"},
        )
        assert {(r["image_set"], r["item"]) for r in ledger.totals("s01")} == {
            ("two", "a"),
            ("", "b"),
        }
        assert ledger.view("s01", "", sets={"a": "two"}).counts() == {"a": 1, "b": 1}
        assert ledger.view("s01", "two").counts() == {"a": 1}


# ---------------------------------------------------------------------------
# Real sessions: what the ledger counts, and what it refuses to
# ---------------------------------------------------------------------------


class BenchDisplay(SimulatedDisplay):
    """A fake of the device layer standing where the monitor is."""

    kind = "psychopy"
    window = None


@pytest.fixture
def bench(monkeypatch):
    """A real rig as far as the session can tell: run mode starts and
    records real data, with the display faked where it meets the hardware."""
    monkeypatch.setattr(
        builder_module,
        "PsychoPyDisplay",
        lambda monitor, windowed=False: BenchDisplay(monitor.refresh_rate_hz, frame_period_s=0.0),
    )
    monkeypatch.setattr(builder_module, "KeyboardCommands", NullCommands)


def real_run(task, data, session):
    build_session(
        rig=RigConfig(monitor=MONITOR, display=DisplayConfig(backend="psychopy"), data_root=data),
        subject="s01",
        session=session,
        run=1,
        task=task,
        seed=1,
        mode="run",
        response=SubjectKeyboard(key_getter=list, wheel_getter=lambda: 0.0),
        live_monitor=False,
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20260826",
    ).run()
    (run_dir,) = data.glob(f"v*/sub-s01/ses-{session:03d}/run-*")
    return run_dir, json.loads((run_dir / "session.json").read_text())


def before(run_dir):
    table = read_presentations(next(run_dir.glob("*_presentations.csv")))
    return {row["item"]: row["n_before_session"] for row in table}


class TestWhatASessionCountsAsSeen:
    def test_an_id_in_another_set_and_other_bytes_under_one_are_other_items(self, tmp_path, bench):
        """Four real sessions for one subject. ``shared`` is three images:
        in set ``first``, in set ``second``, and other bytes in ``first``."""
        data = tmp_path / "data"
        first = make_set(tmp_path / "first", "first", ["shared", "x"])
        second = make_set(tmp_path / "second", "second", ["y", "shared"])
        # Same name and ids as ``first``; its pictures are the others'.
        changed = make_set(tmp_path / "changed", "first", ["x", "z", "shared"])
        sha = {
            name: {item.id: item.sha256 for item in s.manifest.items}
            for name, s in (("first", first), ("second", second), ("changed", changed))
        }
        assert len({sha["first"]["shared"], sha["second"]["shared"], sha["changed"]["shared"]}) == 3

        views = []
        for session, image_set in enumerate([first, second, changed, first], start=1):
            task = TwoSetTask([image_set])
            run_dir, card = real_run(task, data, session)
            assert card["presentations"]["valid"] is True
            assert card["presentations"]["ledger"]["write"] is True
            views.append((before(run_dir), task.exposure))

        # 1: nothing seen. 2: the id was seen, in another set: not this item.
        assert views[0][0] == {"shared": "0", "x": "0"}
        assert views[1][0] == {"shared": "0", "y": "0"}
        # 3: the set and id were seen, with other bytes: not this item.
        assert views[2][0] == {"shared": "0", "x": "0", "z": "0"}
        assert views[2][1].other_versions("shared") == 1
        assert views[2][1].novel(["shared"]) == ["shared"]
        # 4: the first session's images again: one each, and only that one.
        assert views[3][0] == {"shared": "1", "x": "1"}
        assert views[3][1].count("shared") == 1
        assert views[3][1].other_versions("shared") == 1

        ledger = ExposureLedger(data)
        assert sorted(
            (r["image_set"], r["checksum"], r["n_presentations"])
            for r in ledger.totals("s01")
            if r["item"] == "shared"
        ) == sorted(
            [
                ("first", sha["first"]["shared"], 2),
                ("second", sha["second"]["shared"], 1),
                ("first", sha["changed"]["shared"], 1),
            ]
        )
        # The reporting total by id alone is all four, and is not a view's.
        assert ledger.id_totals("s01")["shared"] == 4


class WrongCodeTask(TwoSetTask):
    """A task with a bug: it sends item ``b`` with item ``a``'s code."""

    name = "wrong-code"

    def build_trial(self, setup):
        plan = super().build_trial(setup)
        for phase in plan.phases:
            if phase.payload["item"] == "b":
                phase.payload = {**phase.payload, "code": 1}
        return plan


class TestAFlaggedRun:
    @pytest.fixture
    def flagged(self, tmp_path, bench, caplog):
        only = make_set(tmp_path / "one", "one", ["a", "b"])
        data = tmp_path / "data"
        real_run(TwoSetTask([only]), data, 1)
        ledger = ExposureLedger(data)
        recorded = ledger.path.read_bytes()
        with caplog.at_level("ERROR"):
            run_dir, card = real_run(WrongCodeTask([only]), data, 2)
        return run_dir, card, ledger, recorded, caplog.text

    def test_the_table_is_written_under_the_flagged_name_and_the_card_says_why(self, flagged):
        run_dir, card, _, _, said = flagged
        assert not list(run_dir.glob("*_presentations.csv"))
        (table,) = run_dir.glob("*_presentations_flagged.csv")
        declared = card["presentations"]
        assert declared["valid"] is False and declared["n_faults"] == len(declared["faults"]) == 1
        assert "item 'b' was sent with code 1" in declared["faults"][0]
        assert "mapping gives it 2" in declared["faults"][0]
        # The declared mapping is not rewritten by what the events carried.
        assert declared["codes"] == {"a": 1, "b": 2}
        assert "presentations" not in card["files"]
        assert card["files"]["presentations_flagged"] == table.name
        assert "presentation table" in said and "exposure ledger: NOT recorded" in said

    def test_what_was_acquired_is_all_there(self, flagged):
        run_dir, card, _, _, _ = flagged
        assert card["status"] == "complete"
        # The rows as the events carried them, wrong code and all.
        (table,) = run_dir.glob("*_presentations_flagged.csv")
        assert [(r["item"], r["code"]) for r in read_presentations(table)] == [
            ("a", "1"),
            ("b", "1"),
        ]
        events = [
            json.loads(r["payload_json"])
            for r in rows_of(next(run_dir.glob("*_events.csv")))
            if r["event"] in ("STIM_ON", "STIM_OFF")
        ]
        assert [(e["item"], e["code"]) for e in events] == [("a", 1), ("a", 1), ("b", 1), ("b", 1)]
        assert len(rows_of(next(run_dir.glob("*_trials.csv")))) == 1
        assert rows_of(next(run_dir.glob("*_frames.csv")))
        journal = read_journal(next(run_dir.glob("*journal*")))
        assert len(journal.presentations) == 2 and len(journal.presentation_faults) == 1

    def test_the_ledger_is_not_updated_by_the_session_or_by_hand(self, flagged):
        run_dir, _, ledger, recorded, _ = flagged
        assert ledger.path.read_bytes() == recorded
        with pytest.raises(ExposureRefused, match="flagged"):
            record_run_exposure(run_dir)
        # Renamed to pass for a clean table: the rows are checked again.
        (table,) = run_dir.glob("*_presentations_flagged.csv")
        table.rename(table.with_name(table.name.replace("_flagged", "")))
        with pytest.raises(ExposureRefused, match="mapping gives it 2"):
            record_run_exposure(run_dir)
        assert ledger.path.read_bytes() == recorded
        assert ledger.id_totals("s01") == {"a": 1, "b": 1}

    def test_recovery_rebuilds_it_flagged_and_does_not_count_it(self, flagged):
        run_dir, _, ledger, recorded, _ = flagged
        # As if the session died before teardown: no table at all.
        next(run_dir.glob("*_presentations_flagged.csv")).unlink()
        found = recover_run(run_dir, force=True)
        assert found.n_presentations == 2 and len(found.presentation_faults) == 1
        assert "flagged" in found.exposure and found.exposure != "recorded"
        assert not list(run_dir.glob("*_presentations.csv"))
        assert len(list(run_dir.glob("*_presentations_flagged.csv"))) == 1
        card = json.loads((run_dir / "session.json").read_text())
        assert card["presentations"]["valid"] is False
        assert "presentations" not in card["files"]
        assert ledger.path.read_bytes() == recorded

    def test_recovery_checks_rows_whose_journal_carries_no_faults(self, flagged):
        """A journal written before faults were journalled, or by a session
        that died before it said them: the rows are held to the mapping."""
        run_dir, _, ledger, recorded, _ = flagged
        journal = next(run_dir.glob("*journal*"))
        lines = [json.loads(line) for line in journal.read_text().splitlines()]
        for line in lines:
            line.pop("faults", None)
        journal.write_text("".join(json.dumps(line) + "\n" for line in lines))
        found = recover_run(run_dir, force=True)
        assert len(found.presentation_faults) == 1
        assert not list(run_dir.glob("*_presentations.csv"))
        assert ledger.path.read_bytes() == recorded

    def test_the_loader_does_not_hand_the_rows_out_as_the_table(self, flagged):
        run_dir, _, _, _, _ = flagged
        assert load_presentations(run_dir).empty
        assert len(load_presentations(run_dir, flagged=True)) == 2

    def test_the_example_with_a_wrong_code_is_flagged(self, module, tmp_path, monkeypatch):
        """The image_sequence example against its prepared set, simulated."""
        swapped = {"gabor-045": 2, "walsh-2-3": 1, "walsh-5-1": 3}
        monkeypatch.setattr(module, "session_item_codes", lambda sets: swapped)
        run_dir, card = run(example_task(module), tmp_path)
        declared = card["presentations"]
        assert declared["codes"] == CODES and declared["valid"] is False
        assert declared["n_faults"] > 0 and "gives it" in declared["faults"][0]
        assert not list(run_dir.glob("*_presentations.csv"))
        table = read_presentations(next(run_dir.glob("*_presentations_flagged.csv")))
        assert len(table) == 6 * 3

    def test_a_clean_run_says_it_is_valid(self, module, tmp_path):
        run_dir, card = run(example_task(module), tmp_path)
        assert card["presentations"]["valid"] is True
        assert "n_faults" not in card["presentations"]
        assert not list(run_dir.glob("*flagged*"))


class UndeclaredTask(TwoSetTask):
    """No image sets and no item set: the codes are the task's own."""

    name = "undeclared"

    def __init__(self, shows):
        super().__init__([])
        self._shows = shows

    def image_sets(self):
        return []

    def conditions(self, rng):
        return [Condition({"n": 1})]

    def build_trial(self, setup):
        last = len(self._shows)
        return TrialPlan(
            phases=[
                Show(item, code, n, n == last)
                for n, (item, code) in enumerate(self._shows, start=1)
            ]
        )


class TestATaskThatDeclaresNoItems:
    def test_consistent_codes_are_recorded_as_the_sessions_mapping(self, tmp_path):
        run_dir, card = run(UndeclaredTask([("p", 7), ("q", 3), ("p", 7)]), tmp_path, tracked=False)
        declared = card["presentations"]
        assert declared["declared"] is False and declared["valid"] is True
        assert declared["codes"] == {"p": 7, "q": 3}
        assert len(read_presentations(next(run_dir.glob("*_presentations.csv")))) == 3

    def test_an_item_that_changes_code_flags_the_run(self, tmp_path):
        run_dir, card = run(UndeclaredTask([("same", 1), ("same", 2)]), tmp_path, tracked=False)
        declared = card["presentations"]
        assert declared["valid"] is False
        assert "item 'same' was sent with code 2 after code 1" in declared["faults"][0]
        assert not list(run_dir.glob("*_presentations.csv"))
        assert len(list(run_dir.glob("*_presentations_flagged.csv"))) == 1

    def test_a_code_that_changes_item_flags_the_run(self, tmp_path):
        _, card = run(UndeclaredTask([("p", 1), ("q", 1)]), tmp_path, tracked=False)
        assert card["presentations"]["valid"] is False
        assert "code 1 names item 'q' after item 'p'" in card["presentations"]["faults"][0]


class OffOnly:
    """A phase with a bug: it takes down an item that was never put up."""

    name = "off-only"

    def __init__(self, payload):
        self.payload, self.left = payload, 2

    def on_enter(self, ctx):
        pass

    def on_frame(self, ctx):
        if self.left <= 0:
            ctx.emit_on_flip("STIM_OFF", self.payload)
            return OUTCOMES["DONE"]
        self.left -= 1
        return PhaseAction.CONTINUE

    def on_exit(self, ctx):
        pass


class PhasesTask(UndeclaredTask):
    """Whatever phases a test gives it, in one trial."""

    name = "phases"

    def build_trial(self, setup):
        return TrialPlan(phases=self._shows())


def stim_events(run_dir):
    return [
        (r["event"], json.loads(r["payload_json"]))
        for r in rows_of(next(run_dir.glob("*_events.csv")))
        if r["event"] in ("STIM_ON", "STIM_OFF")
    ]


class TestOffsetFaultsInARealSession:
    """Faults that are about an event, not a row: the session completes,
    what it acquired is kept, and nothing of it reaches the ledger."""

    def test_a_malformed_position_completes_and_keeps_what_was_acquired(
        self, tmp_path, bench, caplog
    ):
        data = tmp_path / "data"
        with caplog.at_level("ERROR"):
            run_dir, card = real_run(PhasesTask(lambda: [Show("a", 1, [1], True)]), data, 1)
        assert card["status"] == "complete"
        declared = card["presentations"]
        assert declared["valid"] is False and declared["n_faults"] == 2
        assert all("not a positive whole number" in f for f in declared["faults"])
        # Raw acquisition: the payloads as sent, the trial, the frames.
        assert stim_events(run_dir) == [
            ("STIM_ON", {"item": "a", "code": 1, "presentation": [1], "role": "test"}),
            ("STIM_OFF", {"item": "a", "code": 1, "presentation": [1], "role": "test"}),
        ]
        (trial,) = rows_of(next(run_dir.glob("*_trials.csv")))
        assert trial["outcome"] == "DONE"
        assert rows_of(next(run_dir.glob("*_frames.csv")))
        # The row, under the flagged name, with the position as its JSON.
        assert not list(run_dir.glob("*_presentations.csv"))
        (row,) = read_presentations(next(run_dir.glob("*_presentations_flagged.csv")))
        assert (row["item"], row["code"], row["presentation"]) == ("a", "1", "[1]")
        assert not ExposureLedger(data).exists()
        assert "exposure ledger: NOT recorded" in caplog.text
        with pytest.raises(ExposureRefused):
            record_run_exposure(run_dir)

    @pytest.fixture
    def offset_only(self, tmp_path, bench):
        data = tmp_path / "data"
        payload = {"item": "a", "code": 1, "presentation": 1, "role": "test"}
        run_dir, card = real_run(PhasesTask(lambda: [OffOnly(payload)]), data, 1)
        return run_dir, card, ExposureLedger(data)

    def test_an_offset_with_no_onset_flags_the_run_and_is_journalled(self, offset_only):
        run_dir, card, ledger = offset_only
        assert card["status"] == "complete"
        declared = card["presentations"]
        assert declared["valid"] is False and declared["n_faults"] == 1
        assert "did not show" in declared["faults"][0]
        assert stim_events(run_dir)[0][0] == "STIM_OFF"
        # No row was made; the table is the flagged one, and empty.
        (table,) = run_dir.glob("*_presentations*.csv")
        assert table.name.endswith("_presentations_flagged.csv")
        assert read_presentations(table) == []
        journal = read_journal(next(run_dir.glob("*journal*")))
        assert journal.presentations == [] and journal.presentation_faults == declared["faults"]
        assert not ledger.exists()
        with pytest.raises(ExposureRefused, match="flagged"):
            record_run_exposure(run_dir)

    def test_recovery_keeps_the_fault_and_the_ledger_stays_as_it_was(self, offset_only):
        run_dir, card, ledger = offset_only
        next(run_dir.glob("*_presentations_flagged.csv")).unlink()
        found = recover_run(run_dir, force=True)
        # Said once: the journalled fault and the one read from the events.
        assert found.presentation_faults == card["presentations"]["faults"]
        assert found.n_presentations == 0 and "flagged" in found.exposure
        assert len(list(run_dir.glob("*_presentations_flagged.csv"))) == 1
        assert not list(run_dir.glob("*_presentations.csv")) and not ledger.exists()
        assert json.loads((run_dir / "session.json").read_text())["presentations"]["valid"] is False

    def test_recovery_finds_it_in_the_events_when_the_journal_does_not_say(self, offset_only):
        run_dir, _, ledger = offset_only
        journal = next(run_dir.glob("*journal*"))
        kept = [
            line
            for line in journal.read_text().splitlines()
            if json.loads(line)["type"] != "presentation_faults"
        ]
        journal.write_text("".join(line + "\n" for line in kept))
        next(run_dir.glob("*_presentations_flagged.csv")).unlink()
        found = recover_run(run_dir, force=True)
        assert (
            len(found.presentation_faults) == 1 and "did not show" in found.presentation_faults[0]
        )
        assert not list(run_dir.glob("*_presentations.csv")) and not ledger.exists()

    def test_an_empty_table_in_its_place_is_still_refused(self, offset_only):
        """The table has no row to be wrong; the run's events do."""
        run_dir, _, ledger = offset_only
        table = next(run_dir.glob("*_presentations_flagged.csv"))
        table.rename(table.with_name(table.name.replace("_flagged", "")))
        with pytest.raises(ExposureRefused, match="did not show"):
            record_run_exposure(run_dir)
        assert not ledger.exists()
