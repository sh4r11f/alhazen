"""The per-subject exposure ledger (alhazen.data.exposure): what it counts,
that recording a session twice changes nothing, which sessions may write it,
its schema versioning and backup, the CSV copies, and its two readers — the
``alhazen exposure`` command and the dashboard's data API.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest

from alhazen.cli.main import main
from alhazen.data import exposure as exposure_module
from alhazen.data.exposure import (
    SCHEMA_VERSION,
    ExposureError,
    ExposureLedger,
    ExposureRefused,
    exposure_refusal,
    read_exposure,
    record_run_exposure,
    session_id_of,
)
from alhazen.data.presentations import presentations_csv_text

SUBJECT = "s01"


def shown(item, onset, offset):
    return {"item": item, "onset_s": onset, "offset_s": offset}


FIRST = [shown("a", 1.0, 1.5), shown("b", 2.0, 2.25), shown("a", 3.0, 3.5)]
# The last one was up when the session died: counted, with no time to add.
SECOND = [shown("a", 1.0, 2.0), shown("c", 3.0, None)]


def record(ledger, session_id, rows, date="20260901", **kwargs):
    return ledger.record_session(
        session_id,
        subject=kwargs.pop("subject", SUBJECT),
        date=date,
        image_set=kwargs.pop("image_set", "faces"),
        presentations=rows,
        **kwargs,
    )


def by_item(rows):
    return {row["item"]: row for row in rows}


class TestWhatItCounts:
    def test_presentations_time_dates_and_sessions_per_item(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        assert record(ledger, "ses-1", FIRST, checksums={"a": "abc"}) is True
        assert record(ledger, "ses-2", SECOND, date="20260903", checksums={"a": "abc"}) is True

        found = by_item(ledger.totals(SUBJECT))
        assert found["a"]["n_presentations"] == 3
        assert found["a"]["total_s"] == pytest.approx(2.0)
        assert (found["a"]["first_date"], found["a"]["last_date"]) == ("2026-09-01", "2026-09-03")
        assert found["a"]["sessions"] == ["ses-1", "ses-2"]
        assert (found["a"]["image_set"], found["a"]["checksum"]) == ("faces", "abc")
        assert (found["b"]["n_presentations"], found["b"]["n_sessions"]) == (1, 1)
        # Shown, never taken down: one presentation and no time.
        assert (found["c"]["n_presentations"], found["c"]["total_s"]) == (1, 0.0)
        assert ledger.id_totals(SUBJECT, "faces") == {"a": 3, "b": 1, "c": 1}

    def test_subjects_and_sets_are_counted_apart(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        record(ledger, "ses-1", FIRST)
        record(ledger, "ses-2", FIRST, subject="s02")
        record(ledger, "ses-3", FIRST, image_set="houses")
        assert ledger.id_totals(SUBJECT, "faces") == {"a": 2, "b": 1}
        assert ledger.id_totals("s02", "faces") == {"a": 2, "b": 1}
        assert ledger.id_totals(SUBJECT) == {"a": 4, "b": 2}
        assert ledger.id_totals("nobody") == {}

    def test_a_view_answers_one_item_and_all_of_them(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        record(ledger, "ses-1", FIRST)
        view = ledger.view(SUBJECT, "faces")
        assert view.available
        assert (view.count("a"), view.count("never")) == (2, 0)
        assert view.counts() == {"a": 2, "b": 1}
        assert view.novel(["a", "x", "b", "y"]) == ["x", "y"]
        assert view.familiar(["a", "x", "b"], at_least=2) == ["a"]

    def test_an_item_is_its_set_its_id_and_its_checksum(self, tmp_path):
        """The review's case: one id, three images."""
        ledger = ExposureLedger(tmp_path)
        one = [shown("shared", 1.0, 1.5)]
        record(ledger, "ses-1", one, image_set="first", checksums={"shared": "A"})
        record(ledger, "ses-2", one * 2, image_set="second", checksums={"shared": "B"})
        record(ledger, "ses-3", one * 3, image_set="first", checksums={"shared": "C"})
        assert sorted(
            (r["image_set"], r["checksum"], r["n_presentations"]) for r in ledger.totals(SUBJECT)
        ) == [("first", "A", 1), ("first", "C", 3), ("second", "B", 2)]

        def view(image_set, checksum):
            return ledger.view(SUBJECT, image_set, checksums={"shared": checksum})

        assert view("first", "A").count("shared") == 1
        assert view("second", "B").count("shared") == 2
        assert view("first", "C").count("shared") == 3
        # The other bytes under the same set and id are reported, not counted.
        assert view("first", "A").other_versions("shared") == 3
        assert view("first", "A").unverified("shared") == 0
        # Bytes the subject never saw, under an id it has: not seen.
        fresh = view("first", "D")
        assert (fresh.count("shared"), fresh.other_versions("shared")) == (0, 4)
        assert fresh.novel(["shared"]) == ["shared"] and fresh.counts() == {}
        # An item routed to its own set in a session of several.
        routed = ledger.view(SUBJECT, "", sets={"shared": "second"}, checksums={"shared": "B"})
        assert routed.count("shared") == 2 and routed.identity("shared") == ("second", "B")
        # Only the reporting total adds them up, and says so by its name.
        assert ledger.id_totals(SUBJECT) == {"shared": 6}
        assert ledger.id_totals(SUBJECT, "first") == {"shared": 4}

    def test_an_unknown_checksum_is_never_counted_as_a_known_one(self, tmp_path):
        """The policy for rows with no checksum, either side."""
        ledger = ExposureLedger(tmp_path)
        record(ledger, "ses-1", [shown("a", 1.0, 1.5)] * 2)  # no checksum recorded
        record(ledger, "ses-2", [shown("a", 1.0, 1.5)], checksums={"a": "abc"})

        # This session knows the file: the two with no checksum may have
        # been it, so they are unverified: not counted, and not novel.
        known = ledger.view(SUBJECT, "faces", checksums={"a": "abc"})
        assert (known.count("a"), known.unverified("a"), known.other_versions("a")) == (1, 2, 0)
        assert known.novel(["a", "x"]) == ["x"] and known.familiar(["a"], at_least=2) == []

        # This session knows no checksum: it counts those recorded with
        # none, and the one with a checksum is the unverified one.
        unknown = ledger.view(SUBJECT, "faces")
        assert (unknown.count("a"), unknown.unverified("a")) == (2, 1)
        assert unknown.counts() == {"a": 2}

        # Another known file: nothing counted, the unverified still said.
        other = ledger.view(SUBJECT, "faces", checksums={"a": "zzz"})
        assert (other.count("a"), other.unverified("a"), other.other_versions("a")) == (0, 2, 1)
        assert other.novel(["a"]) == []

    def test_reading_a_ledger_that_is_not_there_creates_nothing(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        view = ledger.view(SUBJECT, "faces")
        assert not view.available and view.count("a") == 0 and view.counts() == {}
        assert ledger.totals(SUBJECT) == [] and read_exposure(tmp_path, SUBJECT) == []
        assert list(tmp_path.iterdir()) == []


class TestIdempotence:
    def test_recording_the_same_session_twice_changes_nothing(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        assert record(ledger, "ses-1", FIRST) is True
        before = (ledger.totals(), ledger.sessions(), ledger.path.read_bytes())
        copies = {p.name: p.read_bytes() for p in ledger.csv_dir.iterdir()}

        assert record(ledger, "ses-1", FIRST) is False
        # Nor with other rows under the same id: the first record stands.
        assert record(ledger, "ses-1", SECOND) is False

        assert (ledger.totals(), ledger.sessions(), ledger.path.read_bytes()) == before
        assert {p.name: p.read_bytes() for p in ledger.csv_dir.iterdir()} == copies
        assert ledger.has_session("ses-1") and not ledger.has_session("ses-2")

    def test_a_session_that_showed_nothing_is_still_recorded_once(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        assert record(ledger, "ses-1", []) is True
        assert record(ledger, "ses-1", FIRST) is False
        assert ledger.totals() == []


class TestTheCsvCopies:
    def test_totals_and_per_session_rows_beside_the_database(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        record(ledger, "ses-1", FIRST)
        record(ledger, "ses-2", SECOND, date="20260903")
        assert ledger.directory == tmp_path / "exposure"
        with (ledger.csv_dir / "exposure.csv").open(newline="") as f:
            totals = {row["item"]: row for row in csv.DictReader(f)}
        assert totals["a"]["n_presentations"] == "3"
        assert totals["a"]["sessions"] == "ses-1;ses-2"
        with (ledger.csv_dir / "exposure_sessions.csv").open(newline="") as f:
            sessions = list(csv.DictReader(f))
        assert [(r["session_id"], r["item"], r["n_presentations"]) for r in sessions] == [
            ("ses-1", "a", "2"),
            ("ses-1", "b", "1"),
            ("ses-2", "a", "1"),
            ("ses-2", "c", "1"),
        ]


class TestSchemaVersioning:
    def test_a_new_ledger_carries_the_schema_version(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        assert ledger.schema_version() is None
        record(ledger, "ses-1", FIRST)
        assert ledger.schema_version() == SCHEMA_VERSION
        assert ledger.upgraded is None and not ledger.backup_dir.exists()

    def test_an_older_ledger_is_backed_up_then_upgraded(self, tmp_path, monkeypatch):
        old = ExposureLedger(tmp_path)
        record(old, "ses-1", FIRST)
        as_written = old.path.read_bytes()

        # The next alhazen: one schema version on, with a migration.
        monkeypatch.setattr(exposure_module, "SCHEMA_VERSION", SCHEMA_VERSION + 1)
        monkeypatch.setitem(
            exposure_module._MIGRATIONS,
            SCHEMA_VERSION + 1,
            ("ALTER TABLE sessions ADD COLUMN note TEXT NOT NULL DEFAULT ''",),
        )
        newer = ExposureLedger(tmp_path)
        # Reading upgrades nothing.
        assert newer.id_totals(SUBJECT) == {"a": 2, "b": 1}
        assert newer.schema_version() == SCHEMA_VERSION and not newer.backup_dir.exists()

        assert record(newer, "ses-2", SECOND) is True
        assert newer.schema_version() == SCHEMA_VERSION + 1
        (backup,) = newer.backup_dir.iterdir()
        assert backup.read_bytes() != b""
        with sqlite3.connect(backup) as copy:
            assert copy.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert copy.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
        assert newer.upgraded == {
            "from": SCHEMA_VERSION,
            "to": SCHEMA_VERSION + 1,
            "backup": str(backup),
        }
        assert newer.id_totals(SUBJECT) == {"a": 3, "b": 1, "c": 1}
        assert as_written != newer.path.read_bytes()

    def test_a_ledger_from_a_newer_alhazen_is_refused_and_left_alone(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        record(ledger, "ses-1", FIRST)
        with sqlite3.connect(ledger.path) as db:
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        as_found = ledger.path.read_bytes()

        for use in (
            lambda: ledger.id_totals(SUBJECT),
            lambda: ledger.view(SUBJECT),
            lambda: record(ledger, "ses-2", SECOND),
        ):
            with pytest.raises(ExposureError, match="newer alhazen"):
                use()
        assert ledger.path.read_bytes() == as_found
        assert not ledger.backup_dir.exists()

    def test_a_file_that_is_not_a_ledger_is_refused(self, tmp_path):
        ledger = ExposureLedger(tmp_path)
        ledger.directory.mkdir()
        with sqlite3.connect(ledger.path) as db:
            db.execute("CREATE TABLE something_else (x)")
        with pytest.raises(ExposureError, match="not an exposure ledger"):
            record(ledger, "ses-1", FIRST)


def card_for(root: Path, **changes) -> dict:
    card = {
        "schema_version": 1,
        "experiment": {"name": "demo", "version": "1.0.0"},
        "task": "demo",
        "mode": "run",
        "simulated": None,
        "subject": {"id": SUBJECT},
        "session": 2,
        "run": 1,
        "date": "20260901",
        "presentations": {
            "onset": "STIM_ON",
            "offset": "STIM_OFF",
            "image_set": "faces",
            "codes": {"a": 1, "b": 2},
            "checksums": {"a": "abc"},
            "ledger": {"root": str(root), "read": True, "write": True, "reason": None},
        },
    }
    card.update(changes)
    return card


def write_run(tmp_path: Path, name: str = "run", rows=FIRST, **changes) -> Path:
    run_dir = tmp_path / name
    run_dir.mkdir()
    card = card_for(tmp_path / "data", **changes)
    (run_dir / "session.json").write_text(json.dumps(card), encoding="utf-8")
    if rows is not None:
        # As a session writes them: every row with its place and its code.
        codes = {"a": 1, "b": 2, "c": 3}
        rows = [
            {"trial_index": n, "attempt": n, "presentation": 1, "code": codes[row["item"]], **row}
            for n, row in enumerate(rows, start=1)
        ]
        (run_dir / "sub-s01_presentations.csv").write_text(
            presentations_csv_text(rows), encoding="utf-8", newline=""
        )
    return run_dir


class TestWhichSessionsWrite:
    def test_real_data_is_a_run_or_training_session_with_no_stand_in(self):
        assert exposure_refusal({"mode": "run", "simulated": None}) is None
        assert exposure_refusal({"mode": "training", "simulated": None}) is None

    @pytest.mark.parametrize("mode", ["simulate", "demo", "test", "movie", "measure", None])
    def test_every_other_mode_is_refused(self, mode):
        assert f"{mode!r}" in exposure_refusal({"mode": mode, "simulated": None})

    def test_a_run_with_a_stand_in_device_is_a_rehearsal(self):
        refusal = exposure_refusal(
            {"mode": "run", "simulated": {"devices": ["tracker"], "gaze": None}}
        )
        assert "rehearsal" in refusal and "tracker" in refusal

    def test_a_session_that_said_it_would_not_write_is_refused(self):
        refusal = exposure_refusal(
            {
                "mode": "run",
                "simulated": None,
                "presentations": {"ledger": {"write": False, "reason": "it is a rehearsal"}},
            }
        )
        assert refusal == "it is a rehearsal"

    def test_a_real_run_is_recorded_from_its_folder_alone_and_only_once(self, tmp_path):
        run_dir = write_run(tmp_path)
        done = record_run_exposure(run_dir)
        assert (done.recorded, done.n_presentations) == (True, 3)
        assert done.session_id == session_id_of(json.loads((run_dir / "session.json").read_text()))
        assert done.ledger == tmp_path / "data" / "exposure" / "exposure.sqlite3"
        again = record_run_exposure(run_dir)
        assert (again.recorded, again.session_id) == (False, done.session_id)
        found = by_item(read_exposure(tmp_path / "data", SUBJECT, "faces"))
        assert (found["a"]["n_presentations"], found["a"]["checksum"]) == (2, "abc")

    @pytest.mark.parametrize(
        "changes",
        [
            {"mode": "simulate"},
            {"mode": "demo"},
            {"mode": "movie"},
            {"mode": "test"},
            {"simulated": {"devices": ["display"], "gaze": None}},
        ],
    )
    def test_a_run_that_is_not_real_data_is_refused_and_writes_nothing(self, tmp_path, changes):
        run_dir = write_run(tmp_path, **changes)
        with pytest.raises(ExposureRefused, match="not recorded in the exposure ledger"):
            record_run_exposure(run_dir)
        assert not (tmp_path / "data").exists()

    def test_a_run_with_no_table_says_so(self, tmp_path):
        with pytest.raises(ExposureError, match="alhazen recover"):
            record_run_exposure(write_run(tmp_path, rows=None))

    def test_training_runs_are_told_apart_from_the_experiments(self):
        card = card_for(Path("data"))
        staged = {**card, "mode": "training", "training": {"ladder": "fix", "stage": "s1"}}
        assert session_id_of(card) != session_id_of(staged)
        assert session_id_of(staged).startswith("training-fix-s1/")


class TestAFlaggedTableIsNotCounted:
    def test_a_flagged_table_is_refused_and_says_why(self, tmp_path):
        run_dir = write_run(tmp_path)
        table = run_dir / "sub-s01_presentations.csv"
        table.rename(run_dir / "sub-s01_presentations_flagged.csv")
        with pytest.raises(ExposureRefused, match="flagged"):
            record_run_exposure(run_dir)
        assert not ExposureLedger(tmp_path / "data").exists()

    def test_renaming_a_flagged_table_does_not_get_it_counted(self, tmp_path):
        """The rows are held to the mapping again when they are recorded."""
        rows = [
            {"trial_index": 1, "attempt": 1, "presentation": 1, "code": 1, **shown("a", 1.0, 1.5)},
            {"trial_index": 2, "attempt": 2, "presentation": 1, "code": 2, **shown("a", 2.0, 2.5)},
        ]
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        (run_dir / "session.json").write_text(json.dumps(card_for(tmp_path / "data")))
        (run_dir / "sub-s01_presentations.csv").write_text(
            presentations_csv_text(rows), encoding="utf-8", newline=""
        )
        with pytest.raises(ExposureRefused, match="contradicts the session's item identity"):
            record_run_exposure(run_dir)
        assert not ExposureLedger(tmp_path / "data").exists()

    def test_a_declared_mapping_is_what_the_rows_are_held_to(self, tmp_path):
        card = card_for(tmp_path / "data")
        card["presentations"]["declared"] = True
        card["presentations"]["codes"] = {"a": 2, "b": 1, "c": 3}
        run_dir = write_run(tmp_path, presentations=card["presentations"])
        with pytest.raises(ExposureRefused, match="mapping gives it"):
            record_run_exposure(run_dir)


class TestTheCommand:
    def test_alhazen_exposure_prints_the_counts(self, tmp_path, capsys):
        ledger = ExposureLedger(tmp_path)
        record(ledger, "ses-1", FIRST)
        record(ledger, "ses-2", [shown("h", 1.0, 2.0)], image_set="houses")

        assert main(["exposure", SUBJECT, "--data-root", str(tmp_path)]) == 0
        said = capsys.readouterr().out
        lines = said.splitlines()
        assert lines[0].split() == [
            "set", "item", "n", "seconds", "first", "last", "sessions", "checksum",
        ]  # fmt: skip
        assert lines[1].split()[:4] == ["faces", "a", "2", "1.000"]
        assert "3 item(s), 4 presentation(s) for subject s01" in said

        assert main(["exposure", SUBJECT, "--set", "houses", "--data-root", str(tmp_path)]) == 0
        said = capsys.readouterr().out
        assert "faces" not in said and "1 item(s), 1 presentation(s)" in said

    def test_a_subject_with_nothing_recorded_is_said_plainly(self, tmp_path, capsys):
        assert main(["exposure", "nobody", "--data-root", str(tmp_path)]) == 0
        assert "no recorded presentations for subject nobody" in capsys.readouterr().out
        assert list(tmp_path.iterdir()) == []

    def test_record_adds_a_recovered_run_and_a_second_time_changes_nothing(self, tmp_path, capsys):
        run_dir = write_run(tmp_path)
        assert main(["exposure", "--record", str(run_dir)]) == 0
        assert ": recorded (3 presentations)" in capsys.readouterr().out
        assert main(["exposure", "--record", str(run_dir)]) == 0
        assert "was already recorded; nothing changed" in capsys.readouterr().out
        assert ExposureLedger(tmp_path / "data").id_totals(SUBJECT) == {"a": 2, "b": 1}

    def test_record_refuses_a_simulated_run(self, tmp_path, capsys):
        run_dir = write_run(tmp_path, mode="simulate")
        assert main(["exposure", "--record", str(run_dir)]) == 1
        assert "EXPOSURE:" in capsys.readouterr().err
        assert not (tmp_path / "data").exists()
