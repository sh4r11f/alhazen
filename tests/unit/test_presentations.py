"""The presentation table's arithmetic (alhazen.data.presentations) and the
task declaration that asks for it: item codes, one row per onset, offsets,
frame counts from a synthetic frame log, gaze summaries, lags and counts.

No session here: the rows are built from event, frame and gaze records
written out by hand, so every number asserted can be read off the inputs.
"""

from __future__ import annotations

import csv
import io
import json

import pytest

from alhazen import Model, Task, TrialPlan, outcomes
from alhazen.core.events import EventSchema
from alhazen.data.journal import RunJournal, read_journal
from alhazen.data.presentations import (
    PRESENTATION_COLUMNS,
    ItemSet,
    PresentationEvents,
    PresentationTable,
    assign_item_codes,
    check_presentation_events,
    check_presentation_rows,
    presentations_csv_text,
    same_fault,
)
from alhazen.errors import ConfigError

CONTRACT_COLUMNS = (
    "trial_index", "attempt", "presentation", "item", "code", "role", "onset_s", "offset_s",
    "onset_frame", "offset_frame", "n_frames", "n_dropped", "gaze_x_dva", "gaze_y_dva",
    "gaze_max_dev_dva", "gaze_n_missing", "lag_s", "lag_presentations", "n_before_session",
    "n_in_session", "trial_outcome", "trial_completed",
)  # fmt: skip


def event(trial, name, t, **payload):
    return {
        "trial_index": trial,
        "event": name,
        "t": t,
        "payload_json": json.dumps(payload, sort_keys=True),
    }


def on(trial, t, item, code, position, role="test"):
    return event(trial, "STIM_ON", t, item=item, code=code, presentation=position, role=role)


def off(trial, t, position, **more):
    return event(trial, "STIM_OFF", t, presentation=position, **more)


def frames(trial, times, dropped=()):
    """Frame-log records (trial, t, interval, dropped) for flips at ``times``."""
    return [(trial, t, 0.1, t in dropped) for t in times]


def gaze(trial, records):
    """Gaze records in journal order from (t_flip, x_px, y_px) or (t_flip, None)."""
    rows = []
    for index, (t, *position) in enumerate(records):
        x, y = position if len(position) == 2 else (None, None)
        rows.append((trial, index, t, t, x is not None, x, y, 0.0, 0.0, None, None))
    return rows


class TestItemCodes:
    def test_codes_are_one_based_over_the_sorted_ids(self):
        assert assign_item_codes(["set/b", "set/a", "set/c", "set/a"]) == {
            "set/a": 1,
            "set/b": 2,
            "set/c": 3,
        }

    def test_the_order_given_does_not_matter(self):
        assert assign_item_codes(["z", "B", "a"]) == assign_item_codes(["a", "z", "B"])

    @pytest.mark.parametrize("bad", ["", "has space", "comma,", "é", 3])
    def test_an_id_outside_the_contracts_alphabet_is_refused(self, bad):
        with pytest.raises(ConfigError, match="not an item id"):
            assign_item_codes(["ok", bad])

    def test_an_item_set_gives_the_same_codes(self):
        chosen = ItemSet("faces", ("f/2", "f/1"), {"f/1": "abc"})
        assert chosen.codes == assign_item_codes(["f/1", "f/2"])


class TestTheDeclaration:
    def task(self, **attributes):
        return type(
            "Declared",
            (Task,),
            {
                "name": "declared",
                "events": EventSchema(("STIM_ON", "STIM_OFF")),
                "outcomes": outcomes(DONE=dict(completed=True, success=True)),
                "params_model": Model,
                "build_trial": lambda self, setup: TrialPlan(phases=[]),
                **attributes,
            },
        )

    def test_a_task_declares_nothing_by_default(self):
        assert Task.presentations is None
        assert self.task().presentations is None
        assert self.task()(Model()).item_set() is None

    def test_declared_events_must_be_in_the_schema(self):
        self.task(presentations=PresentationEvents())
        with pytest.raises(TypeError, match="IMAGE_ON"):
            self.task(presentations=PresentationEvents(onset="IMAGE_ON"))

    def test_the_declaration_must_be_a_presentation_events(self):
        with pytest.raises(TypeError, match="PresentationEvents"):
            self.task(presentations=("STIM_ON", "STIM_OFF"))

    def test_onset_and_offset_are_two_events(self):
        with pytest.raises(ConfigError, match="two different"):
            PresentationEvents(onset="STIM_ON", offset="STIM_ON")


class TestTheRows:
    def test_columns_are_the_contracts_in_order(self):
        assert PRESENTATION_COLUMNS == CONTRACT_COLUMNS
        text = presentations_csv_text([])
        assert next(csv.reader(io.StringIO(text))) == list(CONTRACT_COLUMNS)

    def test_one_row_per_onset_with_frames_counted_from_the_frame_log(self):
        table = PresentationTable(PresentationEvents())
        # Flips at 1.0 (the trial's first, no interval) then every 0.1 s;
        # the interval that ended at 1.3 was a dropped one.
        rows = table.add_trial(
            7,
            attempt=2,
            outcome="DONE",
            completed=True,
            events=[on(7, 1.0, "a", 1, 1), off(7, 1.3, 1), on(7, 1.4, "b", 2, 2), off(7, 1.6, 2)],
            frames=frames(7, [1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7], dropped={1.3, 1.5}),
        )
        assert [(r["trial_index"], r["attempt"], r["presentation"]) for r in rows] == [
            (7, 2, 1),
            (7, 2, 2),
        ]
        first, second = rows
        assert (first["item"], first["code"], first["role"]) == ("a", 1, "test")
        assert (first["onset_s"], first["offset_s"]) == (1.0, 1.3)
        assert (first["onset_frame"], first["offset_frame"]) == (0, 3)
        assert (first["n_frames"], first["n_dropped"]) == (3, 1)
        assert (second["onset_frame"], second["offset_frame"]) == (4, 6)
        assert (second["n_frames"], second["n_dropped"]) == (2, 1)
        assert (first["trial_outcome"], first["trial_completed"]) == ("DONE", True)

    def test_n_dropped_is_refreshes_missed_when_the_period_is_known(self):
        table = PresentationTable(PresentationEvents(), frame_period_s=0.1)
        (row,) = table.add_trial(
            1,
            events=[on(1, 1.0, "a", 1, 1), off(1, 1.6, 1)],
            # One interval of three refreshes (two missed), one of two (one).
            frames=[(1, 1.1, 0.1, False), (1, 1.4, 0.3, True), (1, 1.6, 0.2, True)],
        )
        assert (row["n_frames"], row["n_dropped"]) == (3, 3)

    def test_an_item_still_up_takes_the_trials_last_flip_as_its_offset(self):
        table = PresentationTable(PresentationEvents())
        (row,) = table.add_trial(
            1,
            attempt=1,
            outcome="BREAK",
            completed=False,
            events=[on(1, 1.0, "a", 1, 1)],
            frames=frames(1, [1.1, 1.2]),  # 1.2 is the blank that ended it
        )
        assert row["offset_s"] == 1.2 and row["n_frames"] == 2
        assert (row["trial_outcome"], row["trial_completed"]) == ("BREAK", False)

    def test_no_flip_removed_it_so_the_offset_is_empty(self):
        table = PresentationTable(PresentationEvents())
        (row,) = table.add_trial(
            1, attempt=1, ended=False, events=[on(1, 1.0, "a", 1, 1)], frames=frames(1, [1.1])
        )
        assert row["offset_s"] is None and row["offset_frame"] is None
        assert row["n_frames"] == 1
        cells = next(csv.DictReader(io.StringIO(presentations_csv_text([row]))))
        assert cells["offset_s"] == "" and cells["trial_outcome"] == ""

    def test_a_trial_with_no_onset_has_no_rows(self):
        table = PresentationTable(PresentationEvents())
        assert table.add_trial(1, attempt=1, events=[event(1, "TRIAL_START", 0.0)]) == []
        assert table.rows == []


class TestGaze:
    def test_no_tracker_leaves_the_gaze_columns_empty(self):
        table = PresentationTable(PresentationEvents(), px_to_deg=lambda px: px / 10)
        (row,) = table.add_trial(1, events=[on(1, 1.0, "a", 1, 1), off(1, 1.2, 1)], gaze=None)
        assert [row[name] for name in CONTRACT_COLUMNS[12:16]] == [None] * 4

    def test_mean_largest_deviation_and_missing_over_the_samples_while_up(self):
        table = PresentationTable(PresentationEvents(), px_to_deg=lambda px: px / 10)
        (row,) = table.add_trial(
            1,
            events=[on(1, 1.0, "a", 1, 1), off(1, 1.4, 1)],
            gaze=gaze(
                1,
                [
                    (1.0, 500.0, 500.0),  # read before the onset flip: not counted
                    (1.1, 10.0, 0.0),
                    (1.2,),  # a blink: missing
                    (1.3, 30.0, 40.0),
                    (1.4, 20.0, -10.0),
                    (1.5, 900.0, 900.0),  # after the offset flip: not counted
                ],
            ),
        )
        assert row["gaze_x_dva"] == pytest.approx(2.0)
        assert row["gaze_y_dva"] == pytest.approx(1.0)
        assert row["gaze_max_dev_dva"] == pytest.approx(5.0)
        assert row["gaze_n_missing"] == 1

    def test_deviation_is_from_the_trials_fixation_position(self):
        table = PresentationTable(
            PresentationEvents(fixation_dva=(3.0, 0.0)), px_to_deg=lambda px: px / 10
        )
        events = [on(1, 1.0, "a", 1, 1), off(1, 1.2, 1)]
        (declared,) = table.add_trial(1, events=events, gaze=gaze(1, [(1.1, 30.0, 40.0)]))
        assert declared["gaze_max_dev_dva"] == pytest.approx(4.0)
        events = [on(2, 2.0, "a", 1, 1), off(2, 2.2, 1)]
        (given,) = table.add_trial(
            2, events=events, gaze=gaze(2, [(2.1, 30.0, 40.0)]), fixation_dva=(3.0, 4.0)
        )
        assert given["gaze_max_dev_dva"] == pytest.approx(0.0)

    def test_every_sample_missing_counts_them_and_leaves_the_position_empty(self):
        table = PresentationTable(PresentationEvents(), px_to_deg=lambda px: px / 10)
        (row,) = table.add_trial(
            1, events=[on(1, 1.0, "a", 1, 1), off(1, 1.2, 1)], gaze=gaze(1, [(1.1,), (1.2,)])
        )
        assert row["gaze_n_missing"] == 2
        assert row["gaze_x_dva"] is None and row["gaze_max_dev_dva"] is None


class TestLagsAndCounts:
    def test_lag_is_since_the_items_previous_offset_and_counts_run_over_the_session(self):
        table = PresentationTable(PresentationEvents(), before={"a": 4})
        table.add_trial(
            1,
            events=[
                on(1, 1.0, "a", 1, 1), off(1, 1.2, 1),
                on(1, 1.3, "b", 2, 2), off(1, 1.5, 2),
                on(1, 1.6, "a", 1, 3), off(1, 1.8, 3),
            ],
        )  # fmt: skip
        table.add_trial(2, events=[on(2, 3.0, "c", 3, 1), off(2, 3.1, 1), on(2, 3.2, "a", 1, 2)])
        a1, b1, a2, c1, a3 = table.rows
        assert (a1["lag_s"], a1["lag_presentations"], a1["n_in_session"]) == (None, None, 0)
        assert (b1["lag_s"], b1["n_in_session"]) == (None, 0)
        assert a2["lag_s"] == pytest.approx(0.4) and a2["lag_presentations"] == 1
        assert a2["n_in_session"] == 1
        assert a3["lag_s"] == pytest.approx(1.4) and a3["lag_presentations"] == 1
        assert a3["n_in_session"] == 2
        # From the ledger: 4 for the item it holds, 0 for one it does not.
        assert [r["n_before_session"] for r in table.rows] == [4, 0, 4, 0, 4]

    def test_no_ledger_leaves_n_before_session_empty(self):
        table = PresentationTable(PresentationEvents())
        (row,) = table.add_trial(1, events=[on(1, 1.0, "a", 1, 1)])
        assert row["n_before_session"] is None

    def test_a_previous_offset_never_stamped_gives_the_count_and_no_time(self):
        table = PresentationTable(PresentationEvents())
        table.add_trial(1, ended=False, events=[on(1, 1.0, "a", 1, 1)])
        table.add_trial(2, events=[on(2, 2.0, "b", 2, 1), on(2, 2.5, "a", 1, 2)])
        again = table.rows[-1]
        assert again["lag_s"] is None and again["lag_presentations"] == 1

    def test_the_codes_the_events_carried_are_kept(self):
        table = PresentationTable(PresentationEvents())
        table.add_trial(1, events=[on(1, 1.0, "b", 2, 1), on(1, 1.5, "a", 1, 2)])
        assert table.codes_seen == {"a": 1, "b": 2}


class TestRowsAreHeldToOneIdentity:
    """A row that contradicts the session's item identity flags the table:
    the row is kept as it was acquired and the fault is said."""

    def table(self, declared=None):
        return PresentationTable(PresentationEvents(), declared=declared)

    def test_rows_that_agree_flag_nothing(self):
        table = self.table({"a": 1, "b": 2})
        table.add_trial(
            1,
            events=[on(1, 1.0, "a", 1, 1), off(1, 1.2, 1, item="a", code=1), on(1, 1.5, "b", 2, 2)],
        )
        table.add_trial(2, events=[on(2, 3.0, "a", 1, 1)])
        assert not table.flagged and table.faults == [] and len(table.rows) == 3

    def test_one_item_under_two_codes_is_flagged_with_no_declaration(self):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "same", 1, 1), on(1, 1.5, "same", 2, 2)])
        assert table.flagged
        (fault,) = table.faults
        assert "'same'" in fault and "1" in fault and "2" in fault
        # Kept as acquired: both rows, each with the code its event carried.
        assert [row["code"] for row in table.rows] == [1, 2]
        assert check_presentation_rows(table.rows) == table.faults

    def test_one_code_for_two_items_is_flagged_with_no_declaration(self):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "a", 1, 1), on(1, 1.5, "b", 1, 2)])
        assert len(table.faults) == 1 and "'b'" in table.faults[0]

    def test_a_code_other_than_the_declared_one_is_flagged(self):
        table = self.table({"a": 1, "b": 2})
        table.add_trial(1, events=[on(1, 1.0, "a", 2, 1)])
        assert len(table.faults) == 1 and "mapping gives it 1" in table.faults[0]

    def test_an_item_that_was_not_declared_is_flagged(self):
        table = self.table({"a": 1})
        table.add_trial(1, events=[on(1, 1.0, "z", 2, 1)])
        assert len(table.faults) == 1 and "'z'" in table.faults[0]

    @pytest.mark.parametrize("code", [0, -1, 1.5, None, True, "x"])
    def test_a_code_that_is_not_a_positive_whole_number_is_flagged(self, code):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "a", code, 1)])
        assert len(table.faults) == 1 and "positive whole number" in table.faults[0]

    def test_an_id_outside_the_contracts_alphabet_is_flagged(self):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "not an id", 1, 1)])
        assert table.flagged and len(table.rows) == 1

    def test_two_presentations_in_one_position_are_flagged(self):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "a", 1, 1), on(1, 1.5, "b", 2, 1)], attempt=1)
        assert any("position" in fault or "twice" in fault for fault in table.faults)
        # The same position in another attempt of the trial is another row.
        clean = self.table()
        clean.add_trial(1, events=[on(1, 1.0, "a", 1, 1)], attempt=1)
        clean.add_trial(1, events=[on(1, 2.0, "a", 1, 1)], attempt=2)
        assert not clean.flagged

    def test_an_offset_that_names_another_item_or_code_is_flagged(self):
        table = self.table({"a": 1, "b": 2})
        table.add_trial(1, events=[on(1, 1.0, "a", 1, 1), off(1, 1.2, 1, item="b", code=2)])
        assert len(table.faults) == 2 and all("offset" in fault for fault in table.faults)

    def test_an_offset_for_nothing_shown_or_a_second_one_is_flagged(self):
        table = self.table()
        table.add_trial(
            1, events=[on(1, 1.0, "a", 1, 1), off(1, 1.2, 1), off(1, 1.3, 1), off(1, 1.4, 7)]
        )
        assert len(table.faults) == 2

    def test_last_faults_are_the_last_trials(self):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "a", 1, 1), on(1, 1.5, "a", 2, 2)])
        table.add_trial(2, events=[on(2, 3.0, "b", 3, 1)])
        assert table.last_faults == [] and len(table.faults) == 1

    def test_rows_read_back_from_a_csv_are_checked_the_same(self):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "same", 1, 1), on(1, 1.5, "same", 2, 2)], attempt=1)
        read = list(csv.DictReader(io.StringIO(presentations_csv_text(table.rows))))
        assert len(check_presentation_rows(read)) == 1
        assert len(check_presentation_rows(read, {"same": 1})) == 1
        assert check_presentation_rows(read[:1], {"same": 1}) == []


class TestOffsetsAreSomePresentationsOwn:
    """The offset that is matched is the one checked: its position, its
    identity and that it comes after its onset. None of it raises."""

    def table(self, declared=None):
        return PresentationTable(PresentationEvents(), declared=declared)

    @pytest.mark.parametrize("position", [[1], {"n": 1}, "1", 1.0, 0, -2, True, None])
    def test_an_onset_position_that_is_not_a_positive_whole_number(self, position):
        table = self.table()
        rows = table.add_trial(1, events=[on(1, 1.0, "a", 1, position)], attempt=1)
        assert len(rows) == 1 and rows[0]["item"] == "a" and rows[0]["onset_s"] == 1.0
        assert len(table.faults) == 1 and "not a positive whole number" in table.faults[0]
        # The row can be written and read back, and is still at fault.
        read = list(csv.DictReader(io.StringIO(presentations_csv_text(table.rows))))
        # ... except text that reads as a number, which only the events show.
        if position != "1":
            assert any("position" in fault for fault in check_presentation_rows(read))
        events = [on(1, 1.0, "a", 1, position)]
        assert len(check_presentation_events(events, PresentationEvents())) == 1

    def test_a_malformed_position_does_not_stop_the_rows_after_it(self):
        table = self.table()
        table.add_trial(
            1,
            events=[
                on(1, 1.0, "a", 1, [1]),
                off(1, 1.5, [1]),
                on(1, 2.0, "b", 2, 2),
                off(1, 2.5, 2),
            ],
        )
        assert [row["item"] for row in table.rows] == ["a", "b"]
        assert table.rows[1]["offset_s"] == 2.5 and table.rows[0]["offset_s"] is None
        assert len(table.faults) == 2  # the onset's position and the offset's

    def test_a_trial_with_only_an_offset_is_flagged_and_has_no_row(self):
        table = self.table()
        assert table.add_trial(1, events=[off(1, 2.0, 1, item="a", code=1)]) == []
        assert len(table.faults) == 1 and "did not show" in table.faults[0]
        assert table.last_faults == table.faults

    def test_an_unnumbered_offset_with_nothing_up_is_flagged(self):
        table = self.table()
        table.add_trial(1, events=[event(1, "STIM_OFF", 2.0)])
        table.add_trial(2, events=[on(2, 3.0, "a", 1, 1), event(2, "STIM_OFF", 2.5)])
        assert len(table.faults) == 2 and all("follows no presentation" in f for f in table.faults)
        assert table.rows[0]["offset_s"] is None

    def test_an_unnumbered_offset_is_held_to_the_onset_it_closes(self):
        table = self.table()
        table.add_trial(
            1, events=[on(1, 1.0, "a", 1, 1), event(1, "STIM_OFF", 2.0, item="b", code=2)]
        )
        assert table.rows[0]["offset_s"] == 2.0  # as acquired
        assert len(table.faults) == 2
        assert "offset names item 'b'" in table.faults[0] and "'a'" in table.faults[0]
        assert "offset names code 2" in table.faults[1]

    def test_a_numbered_offset_before_its_onset_is_flagged_and_not_used(self):
        table = self.table()
        table.add_trial(1, events=[off(1, 0.5, 1), on(1, 1.0, "a", 1, 1)])
        assert table.rows[0]["offset_s"] is None
        assert len(table.faults) == 1 and "not after its onset" in table.faults[0]
        # On the very flip of its onset is not after it either.
        same = self.table()
        same.add_trial(1, events=[on(1, 1.0, "a", 1, 1), off(1, 1.0, 1)])
        assert len(same.faults) == 1

    def test_an_offset_position_that_is_not_a_position_is_flagged(self):
        table = self.table()
        table.add_trial(1, events=[on(1, 1.0, "a", 1, 1), off(1, 1.5, "1")])
        assert len(table.faults) == 1 and table.rows[0]["offset_s"] is None

    def test_what_is_allowed_flags_nothing(self):
        table = self.table({"a": 1, "b": 2})
        # No offset event at all: the flip that blanked the screen is it.
        table.add_trial(1, events=[on(1, 1.0, "a", 1, 1)], frames=frames(1, [1.1, 1.2]))
        assert table.rows[0]["offset_s"] == 1.2
        # The previous item's offset on the flip of the next one's onset,
        # numbered and in the older unnumbered form.
        table.add_trial(
            2,
            events=[on(2, 2.0, "a", 1, 1), off(2, 2.5, 1), on(2, 2.5, "b", 2, 2), off(2, 3.0, 2)],
        )
        table.add_trial(
            3,
            events=[
                on(3, 4.0, "a", 1, 1),
                event(3, "STIM_OFF", 4.5),
                on(3, 4.5, "b", 2, 2),
                event(3, "STIM_OFF", 5.0, item="b", code=2),
            ],
        )
        assert [row["offset_s"] for row in table.rows[1:]] == [2.5, 3.0, 4.5, 5.0]
        assert table.faults == []

    def test_the_events_alone_say_the_same(self):
        events = [
            on(1, 1.0, "a", 1, [1]),
            off(2, 2.0, 1, item="a", code=1),
            on(3, 3.0, "a", 1, 1),
            event(3, "STIM_OFF", 3.5, item="b", code=2),
            {"trial_index": 3, "event": "TRIAL_END", "t": 3.6, "payload_json": "{}"},
        ]
        faults = check_presentation_events(events, PresentationEvents())
        assert len(faults) == 4
        assert check_presentation_events(events[4:], PresentationEvents()) == []
        # Read from a CSV: the trial index and the time are text.
        as_text = [{**e, "trial_index": str(e["trial_index"]), "t": str(e["t"])} for e in events]
        assert len(check_presentation_events(as_text, PresentationEvents())) == 4
        assert same_fault("trial 3 attempt 2: x") == same_fault("trial 3 attempt None: x")


class TestTheJournal:
    def test_faults_ride_with_the_rows_they_are_about(self, tmp_path):
        path = tmp_path / "journal.jsonl"
        journal = RunJournal(path)
        journal.presentations(0, [{"trial_index": 1, "item": "a"}])
        journal.presentation_faults(0, [])
        # A trial that made no row can have a fault: its own line.
        journal.presentation_faults(0, ["a fault"])
        journal.presentation_faults(1, ["another", "a third"])
        journal.presentation_faults(1, ["another", "a third"])  # a retried commit
        journal.commit()
        journal.close()
        lines = [json.loads(line) for line in path.read_text().splitlines()]
        assert [line["type"] for line in lines].count("presentation_faults") == 3
        assert read_journal(path).presentation_faults == ["a fault", "another", "a third"]

    def test_presentation_rows_come_back_in_order_and_once(self, tmp_path):
        path = tmp_path / "journal.jsonl"
        journal = RunJournal(path)
        journal.presentations(0, [{"trial_index": 1, "item": "a"}, {"trial_index": 1, "item": "b"}])
        journal.presentations(2, [{"trial_index": 2, "item": "a"}])
        # Written twice (a retried commit): read once.
        journal.presentations(2, [{"trial_index": 2, "item": "a"}])
        journal.presentations(3, [])
        journal.commit()
        journal.close()
        found = read_journal(path)
        assert [(r["trial_index"], r["item"]) for r in found.presentations] == [
            (1, "a"),
            (1, "b"),
            (2, "a"),
        ]
        assert found.problems == []
