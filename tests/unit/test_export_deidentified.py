"""Scientific review E-11 and E-12: a pseudonymized export of a data root,
and the same export as a minimal BIDS dataset. Every data root here is
synthetic, written by this file."""

from __future__ import annotations

import contextlib
import csv
import dataclasses
import hashlib
import json
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from alhazen.analysis import export as export_module
from alhazen.analysis.export import (
    PATH_REMOVED,
    ExportNotPublished,
    ExportOptions,
    coarse_age,
    export_deidentified,
)
from alhazen.analysis.io.session import load_run
from alhazen.cli.main import main
from alhazen.data import find_runs, verify_manifest, write_manifest
from alhazen.errors import DataError

# Whether file modes say who can read a file here: the export's own check.
# Where they do not (Windows) the export refuses unless told the folders are
# private, and a mode cannot be asserted.
MODES_ARE_PRIVATE = export_module._modes_are_private()


@pytest.fixture(autouse=True)
def accept_unverified_permissions(monkeypatch):
    """Where file modes cannot be checked, every export in this file says
    the folders are private, as a person exporting there has to. The tests
    of the refusal itself (TestWherePermissionsCannotBeChecked) do not."""
    if MODES_ARE_PRIVATE:
        return
    real = export_module.export_deidentified

    def accepting(data_root, out, *, options=None, **kwargs):
        options = dataclasses.replace(
            options or ExportOptions(), accept_unverified_permissions=True
        )
        return real(data_root, out, options=options, **kwargs)

    # The name the tests call, and the one the command imports when it runs.
    monkeypatch.setattr(sys.modules[__name__], "export_deidentified", accepting)
    monkeypatch.setattr(export_module, "export_deidentified", accepting)


EXPERIMENTER = "Sam Example"
EXPERIMENTER_ID = "e_0123456789ab"


def write_run(
    root: Path,
    subject: str,
    *,
    version: str | None = "0.5.0",
    session: int = 1,
    run: int = 1,
    initials: str = "QZ",
    age: float | None = 23.5,
    card: bool = True,
    extra_trial_columns: dict[str, str] | None = None,
) -> Path:
    """One synthetic run folder, as a session writes it, identifiers and all."""
    parent = root / f"v{version}" if version else root
    run_dir = parent / f"sub-{subject}" / f"ses-{session:03d}" / f"run-{run:02d}_task-dots"
    run_dir.mkdir(parents=True)
    base = f"sub-{subject}_ses-{session:03d}_run-{run:02d}_20260928"
    extra = extra_trial_columns or {}
    with (run_dir / f"{base}_trials.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["trial_index", "outcome", "t_trial_start", "rt_ms", *extra])
        writer.writerow([1, "CORRECT", 0.5, 412.0, *extra.values()])
        writer.writerow([2, "WRONG", 3.5, "", *extra.values()])
    with (run_dir / f"{base}_events.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["trial_index", "event", "t", "payload_json"])
        writer.writerow([1, "TRIAL_START", 0.5, "{}"])
        writer.writerow([1, "OPERATOR_COMMAND", 1.25, json.dumps({"name": "pause"})])
    (run_dir / f"{base}_frames.csv").write_text("trial_index,dt\n1,0.0166\n")
    (run_dir / f"{base}_journal.jsonl").write_text(
        json.dumps({"type": "header", "schema_version": 1})
        + "\n"
        + json.dumps({"type": "trial", "i": 0, "row": {"trial_index": 1, **extra}})
        + "\n"
    )
    (run_dir / f"{base}.edf").write_bytes(b"\x00binary recording")
    (run_dir / "session.log").write_text(
        f"experimenter: {EXPERIMENTER} ({EXPERIMENTER_ID})\nsubject: age {age}\n"
    )
    (run_dir / "rig.yaml").write_text(f"data_root: {root}\n")
    (run_dir / "figures").mkdir()
    (run_dir / "figures" / "live_monitor_state.json").write_text("{}")
    if card:
        (run_dir / "session.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "experiment": {"name": "dots", "version": version},
                    "task": "dots",
                    "mode": "run",
                    "subject": {"id": subject, "initials": initials, "age": age, "sex": "female"},
                    "experimenter": {"id": EXPERIMENTER_ID, "name": EXPERIMENTER},
                    "session": session,
                    "run": run,
                    "seed": 7,
                    "date": "20260928",
                    "created": "2026-09-28T14:03:11+00:00",
                    "started": "2026-09-28T14:03:12+00:00",
                    "ended": "2026-09-28T14:13:12+00:00",
                    "rig": {"name": None, "file": str(root / "rig-lab.yaml")},
                    "params_file": str(root / "task.yaml"),
                    "command": ["run.py", "--sub", subject, "--initials", initials],
                    "eyetracker": {
                        "configured": {"host_ip": "100.1.1.1", "sample_rate": 1000},
                        "reported": {"at": "2026-09-28T14:03:12+00:00"},
                    },
                    "status": "complete",
                    "status_reason": None,
                    "a_key_from_the_future": {"who": subject},
                }
            )
        )
        (run_dir / "config_snapshot.yaml").write_text(
            yaml.safe_dump(
                {
                    "config": {
                        "rig": {
                            "data_root": str(root),
                            "monitor": {"distance_cm": 57.0},
                            "devices": {"eyetracker": {"host_ip": "100.1.1.1", "backend": "x"}},
                        },
                        "info": {
                            "subject": subject,
                            "session": session,
                            "run": run,
                            "seed": 7,
                            "task_name": "dots",
                            "initials": initials,
                        },
                        "task_params": {"coherence": 0.3, "stimulus_file": str(root / "a.png")},
                        "sources": {"rig": str(root / "rig-lab.yaml")},
                    },
                    "provenance": {"created": "2026-09-28T14:03:11+00:00", "python": "3.11"},
                    "command": ["run.py", "--sub", subject],
                }
            )
        )
    write_manifest(run_dir, run_dir / "manifest.yaml", experiment_version=version)
    return run_dir


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "lab" / "data"
    write_run(root, "ab07", age=23.5)
    write_run(root, "ab07", run=2, age=23.5)
    write_run(root, "mk02", initials="WX", age=91)
    (root / "participants.tsv").write_text(
        "participant_id\tinitials\tage\tsex\tphone\n"
        "sub-ab07\tQZ\t23.5\tfemale\t555-0100\n"
        "sub-mk02\tWX\t91\tmale\t555-0101\n"
    )
    return root


def digest(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def everything(tree: Path) -> str:
    """Every path and every text file's contents under ``tree``, as one string."""
    parts = []
    for path in sorted(tree.rglob("*")):
        parts.append(path.relative_to(tree).as_posix())
        if path.is_file() and path.suffix != ".edf":
            parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def in_order(subjects: list[str]) -> None:
    """The export's shuffle, switched off: ids in sorted order."""


class TestCoarseAge:
    @pytest.mark.parametrize(
        ("age", "expected"),
        [(23.5, "20-24"), (20, "20-24"), (24.9, "20-24"), (0.4, "0-4"), (89, "85-89"),
         (90, "90+"), (104, "90+"), (None, None), ("", None), ("n/a", None), (-1, None)],
    )  # fmt: skip
    def test_an_age_becomes_a_range(self, age, expected):
        assert coarse_age(age) == expected

    def test_the_bin_width_is_the_callers(self):
        assert coarse_age(23.5, bin_years=10) == "20-29"
        assert coarse_age(7, bin_years=1) == "7"


class TestTheExport:
    def test_identifiers_are_gone_and_the_data_is_still_there(self, data_root: Path, tmp_path):
        before = digest(data_root)
        out = tmp_path / "share" / "export"
        report = export_deidentified(data_root, out, shuffle=in_order)

        assert digest(data_root) == before  # the data root is only read
        text = everything(out)
        for identifier in ("ab07", "mk02", "QZ", "WX", EXPERIMENTER, EXPERIMENTER_ID, "555-01",
                           str(data_root), "100.1.1.1", "2026-09-28", "20260928", "23.5",
                           "--initials"):  # fmt: skip
            assert identifier not in text, identifier
        assert (report.runs, report.subjects) == (3, 2)

        runs = find_runs(out)
        assert [(r.subject, r.session, r.run, r.task) for r in runs] == [
            ("P001", 1, 1, "dots"),
            ("P001", 1, 2, "dots"),
            ("P002", 1, 1, "dots"),
        ]
        first = runs[0].path
        session = json.loads((first / "session.json").read_text())
        assert session["subject"] == {
            "id": "P001", "initials": None, "age": None, "age_range": "20-24", "sex": "female",
        }  # fmt: skip
        assert session["experimenter"] is None
        assert session["duration_s"] == 600.0
        assert "date" not in session and "command" not in session and "rig" not in session
        assert session["eyetracker"]["configured"] == {"sample_rate": 1000}
        assert session["files"]["trials"] == "sub-P001_ses-001_run-01_trials.csv"
        # The tables are the session's, cell for cell.
        source = next((data_root / "v0.5.0/sub-ab07/ses-001/run-01_task-dots").glob("*_trials.csv"))
        assert (first / "sub-P001_ses-001_run-01_trials.csv").read_text() == source.read_text()
        # The config that ran is kept; where it ran is not.
        snapshot = yaml.safe_load((first / "config_snapshot.yaml").read_text())
        assert snapshot["config"]["rig"] == {
            "monitor": {"distance_cm": 57.0},
            "devices": {"eyetracker": {"backend": "x"}},
        }
        assert snapshot["config"]["task_params"] == {
            "coherence": 0.3, "stimulus_file": PATH_REMOVED,
        }  # fmt: skip
        assert snapshot["config"]["info"]["subject"] == "P001"
        # A reader of a run folder reads the export, and its manifest holds.
        assert len(load_run(first).trials) == 2
        assert verify_manifest(first, first / "manifest.yaml") == []

    def test_the_registry_keeps_an_age_range_and_sex_only(self, data_root: Path, tmp_path):
        out = tmp_path / "export"
        export_deidentified(data_root, out, shuffle=in_order)
        assert (out / "participants.tsv").read_text() == (
            "participant_id\tage_range\tsex\nsub-P001\t20-24\tfemale\nsub-P002\t90+\tmale\n"
        )

    def test_what_was_left_out_is_named(self, data_root: Path, tmp_path):
        out = tmp_path / "export"
        report = export_deidentified(data_root, out, shuffle=in_order)
        assert report.omitted == {
            "session.log": 3, "rig.yaml": 3, "figures/": 3, "journal": 3, "recording (.edf)": 3,
        }  # fmt: skip
        assert report.dropped_card_keys == ["a_key_from_the_future"]
        written = json.loads((out / "export.json").read_text())
        assert written["omitted_files"] == report.omitted
        assert written["session_json_keys_left_out"] == ["a_key_from_the_future"]
        assert written["not_checked"]

    def test_the_key_is_outside_the_export_and_keeps_a_subjects_id(self, data_root, tmp_path):
        out = tmp_path / "export"
        report = export_deidentified(data_root, out, shuffle=in_order)
        key = tmp_path / "export-key.tsv"
        assert report.key_path == key
        assert key.read_text() == "subject\texport_id\nab07\tP001\nmk02\tP002\n"

        # A later export, with a new subject, shuffled the other way round.
        write_run(data_root, "aa01")
        again = tmp_path / "again"
        export_deidentified(
            data_root, again, key_path=key, shuffle=lambda subjects: subjects.reverse()
        )
        assert key.read_text() == "subject\texport_id\naa01\tP003\nab07\tP001\nmk02\tP002\n"

        with pytest.raises(DataError, match="inside the export"):
            export_deidentified(data_root, tmp_path / "third", key_path=tmp_path / "third/k.tsv")

    def test_ids_do_not_follow_the_subjects_order_by_default(self, tmp_path):
        root = tmp_path / "data"
        subjects = [f"s{n:02d}" for n in range(12)]
        for subject in subjects:
            write_run(root, subject)
        export_deidentified(root, tmp_path / "export")
        with (tmp_path / "export-key.tsv").open(newline="") as f:
            key = {row["subject"]: row["export_id"] for row in csv.DictReader(f, delimiter="\t")}
        assert sorted(key.values()) == [f"P{n:03d}" for n in range(1, 13)]
        assert [key[s] for s in subjects] != sorted(key.values())  # 1 in 12! by chance

    def test_an_identifying_column_is_dropped_from_tables_and_journal(self, tmp_path):
        root = tmp_path / "data"
        write_run(root, "ab07", extra_trial_columns={"Initials": "QZ", "lab_code": "L-77"})
        out = tmp_path / "export"
        report = export_deidentified(
            root,
            out,
            options=ExportOptions(include_journal=True, drop_columns=("lab_code",)),
            shuffle=in_order,
        )
        run_dir = find_runs(out)[0].path
        with next(run_dir.glob("*_trials.csv")).open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert list(rows[0]) == ["trial_index", "outcome", "t_trial_start", "rt_ms"]
        assert rows[0]["rt_ms"] == "412.0"
        assert report.dropped_columns == {"Initials": 1, "lab_code": 1}
        journal = next(run_dir.glob("*_journal.jsonl")).read_text().splitlines()
        assert json.loads(journal[1])["row"] == {"trial_index": 1}

    def test_an_identifier_left_in_a_table_refuses_the_export(self, tmp_path):
        root = tmp_path / "data"
        write_run(root, "ab07", extra_trial_columns={"note": "re-run of sub-ab07"})
        out = tmp_path / "export"
        with pytest.raises(ExportNotPublished, match="an original subject id") as refused:
            export_deidentified(root, out, shuffle=in_order)
        assert "ab07" not in str(refused.value)  # the refusal does not repeat it
        assert not out.exists()
        assert not (tmp_path / "export-key.tsv").exists()
        # Left for inspection, in a folder of its own that the refusal names.
        staging = refused.value.staging
        assert staging.parent == tmp_path and staging.name.endswith(".partial")
        assert str(staging) in str(refused.value)
        assert "re-run of sub-ab07" in everything(staging)
        # Dropping the column is the way out; the refused tree is not touched.
        before = tree_of(staging)
        export_deidentified(
            root, out, options=ExportOptions(drop_columns=("note",)), shuffle=in_order
        )
        assert out.is_dir() and tree_of(staging) == before

    def test_initials_found_as_a_word_are_a_warning(self, tmp_path):
        root = tmp_path / "data"
        write_run(root, "ab07", extra_trial_columns={"note": "QZ looked away"})
        report = export_deidentified(root, tmp_path / "export", shuffle=in_order)
        (warning,) = report.warnings
        assert "initials" in warning and "QZ" not in warning

    def test_a_run_from_before_session_json_is_exported_from_its_folder(self, tmp_path):
        """A pre-2.0 run: no version folder, no session.json, no snapshot."""
        root = tmp_path / "data"
        write_run(root, "ab07", version=None, card=False)
        out = tmp_path / "export"
        report = export_deidentified(root, out, shuffle=in_order)
        (run,) = find_runs(out)
        assert (run.experiment_version, run.subject, run.task) == (None, "P001", "dots")
        session = json.loads((run.path / "session.json").read_text())
        assert (session["task"], session["session"], session["run"]) == ("dots", 1, 1)
        assert session["subject"]["id"] == "P001"
        assert any("no readable session.json" in warning for warning in report.warnings)
        assert "ab07" not in everything(out)

    def test_kept_on_request(self, data_root: Path, tmp_path):
        out = tmp_path / "export"
        report = export_deidentified(
            data_root,
            out,
            options=ExportOptions(
                keep_subject_ids=True, keep_dates=True, include_recordings=True, subjects=("mk02",)
            ),
        )
        assert report.key_path is None and not (tmp_path / "export-key.tsv").exists()
        (run,) = find_runs(out)
        assert run.subject == "mk02"
        session = json.loads((run.path / "session.json").read_text())
        assert session["date"] == "20260928" and session["started"].startswith("2026-09-28")
        assert session["subject"]["age_range"] == "90+" and session["subject"]["initials"] is None
        assert (run.path / "sub-mk02_ses-001_run-01.edf").read_bytes() == b"\x00binary recording"
        assert any("was not read" in warning for warning in report.warnings)

    def test_refusals(self, data_root: Path, tmp_path):
        with pytest.raises(DataError, match="no run to export"):
            export_deidentified(tmp_path / "empty", tmp_path / "export")
        with pytest.raises(DataError, match="inside the data root"):
            export_deidentified(data_root, data_root / "export")
        used = tmp_path / "used"
        used.mkdir()
        (used / "something").write_text("")
        with pytest.raises(DataError, match="not an empty folder"):
            export_deidentified(data_root, used)
        assert (used / "something").exists()


posix = pytest.mark.skipif(
    not MODES_ARE_PRIVATE,
    reason="no POSIX file modes on this system: owner-only cannot be set or verified",
)


def tree_of(folder: Path) -> dict[str, bytes | None]:
    """Every path under ``folder`` and each file's bytes."""
    return {
        path.relative_to(folder).as_posix(): _bytes_of(path) if path.is_file() else None
        for path in sorted(folder.rglob("*"))
    }


def _bytes_of(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except PermissionError:
        if MODES_ARE_PRIVATE:
            raise
        # Windows does not let a file be read while a test holds a lock on it
        # (the key's lock file, which is always empty).
        assert path.name.endswith(".lock")
        return b""


def mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def access(path: Path) -> int:
    """Who can read, write and enter ``path``: the mode without the setuid,
    setgid and sticky bits, which a folder can inherit and give nobody access."""
    return os.lstat(path).st_mode & 0o777


def stagings(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.partial"))


class TestNothingAlreadyThereIsLost:
    """The export writes in a folder of its own, and deletes or writes over
    nothing that was there before."""

    def test_a_populated_partial_folder_is_left_as_it_is(self, data_root, tmp_path):
        """``<out>.partial`` may be somebody's folder, or another export."""
        theirs = tmp_path / "export.partial"
        (theirs / "deep").mkdir(parents=True)
        (theirs / "thesis.txt").write_text("the only copy")
        (theirs / "deep" / "figure.bin").write_bytes(b"\x00\x01")
        before = tree_of(theirs)

        export_deidentified(data_root, tmp_path / "export", shuffle=in_order)

        assert tree_of(theirs) == before
        assert len(find_runs(tmp_path / "export")) == 3
        assert stagings(tmp_path) == [theirs]  # this export's own folder is gone

    def test_a_refused_export_leaves_an_earlier_partial_folder_too(self, tmp_path):
        root = tmp_path / "data"
        write_run(root, "ab07", extra_trial_columns={"note": "re-run of sub-ab07"})
        theirs = tmp_path / "export.partial"
        theirs.mkdir()
        (theirs / "thesis.txt").write_text("the only copy")
        with pytest.raises(ExportNotPublished) as refused:
            export_deidentified(root, tmp_path / "export", shuffle=in_order)
        assert refused.value.staging != theirs and refused.value.staging.is_dir()
        assert tree_of(theirs) == {"thesis.txt": b"the only copy"}
        # A second refusal has a folder of its own as well.
        with pytest.raises(ExportNotPublished) as again:
            export_deidentified(root, tmp_path / "export", shuffle=in_order)
        assert again.value.staging != refused.value.staging
        assert refused.value.staging.is_dir() and again.value.staging.is_dir()

    @posix
    def test_the_export_and_a_refused_tree_are_owner_only(self, data_root, tmp_path):
        out = tmp_path / "export"
        export_deidentified(data_root, out, shuffle=in_order)
        assert access(out) == 0o700
        root = tmp_path / "leaky"
        write_run(root, "ab07", extra_trial_columns={"note": "re-run of sub-ab07"})
        with pytest.raises(ExportNotPublished) as refused:
            export_deidentified(root, tmp_path / "second", shuffle=in_order)
        assert access(refused.value.staging) == 0o700

    @posix
    def test_a_setgid_parent_folder_does_not_open_the_export(self, data_root, tmp_path):
        """A folder made in a setgid folder inherits the bit (mode 02700):
        the group still has no access, and the export is not refused."""
        shared = tmp_path / "shared"
        shared.mkdir()
        shared.chmod(0o2775)
        if not os.lstat(shared).st_mode & stat.S_ISGID:
            pytest.skip("this filesystem does not keep the setgid bit")
        out = shared / "export"
        export_deidentified(data_root, out, shuffle=in_order)
        assert access(out) == 0o700
        assert access(shared / "export-key.tsv") == 0o600
        root = tmp_path / "leaky"
        write_run(root, "ab07", extra_trial_columns={"note": "re-run of sub-ab07"})
        with pytest.raises(ExportNotPublished) as refused:
            export_deidentified(root, shared / "second", shuffle=in_order)
        assert access(refused.value.staging) == 0o700

    @posix
    def test_a_staging_folder_that_is_not_private_refuses_the_export(
        self, data_root, tmp_path, monkeypatch
    ):
        import alhazen.analysis.export as export

        made = export.tempfile.mkdtemp

        def open_to_all(*args, **kwargs):
            folder = made(*args, **kwargs)
            os.chmod(folder, 0o755)
            return folder

        monkeypatch.setattr(export.tempfile, "mkdtemp", open_to_all)
        with pytest.raises(DataError, match="could not be made owner-only"):
            export_deidentified(data_root, tmp_path / "export", shuffle=in_order)
        assert not (tmp_path / "export").exists() and stagings(tmp_path) == []
        assert not (tmp_path / "export-key.tsv").exists()


class TestWherePermissionsCannotBeChecked:
    """No file modes (Windows): the export does not claim owner-only. It
    refuses, unless the caller says the folders are private."""

    @pytest.fixture(autouse=True)
    def accept_unverified_permissions(self):
        """Not here: these tests are about saying so, or not."""

    @pytest.fixture(autouse=True)
    def no_modes(self, monkeypatch):
        import alhazen.analysis.export as export

        monkeypatch.setattr(export, "_modes_are_private", lambda: False)

    def test_it_refuses_and_writes_nothing(self, data_root, tmp_path):
        before = tree_of(tmp_path)
        with pytest.raises(DataError, match="accept_unverified_permissions"):
            export_deidentified(data_root, tmp_path / "export", shuffle=in_order)
        assert tree_of(tmp_path) == before

    def test_the_command_refuses_too(self, data_root, tmp_path, capsys):
        out = tmp_path / "export"
        assert main(["export", "--data-root", str(data_root), "--out", str(out)]) == 1
        assert "--accept-unverified-permissions" in capsys.readouterr().err
        assert not out.exists()

    def test_accepted_it_says_the_permissions_were_not_checked(self, data_root, tmp_path, capsys):
        out = tmp_path / "export"
        argv = ["export", "--data-root", str(data_root), "--out", str(out)]
        assert main([*argv, "--accept-unverified-permissions"]) == 0
        said = capsys.readouterr()
        assert "owner-only" not in said.out + said.err
        assert "permissions not checked" in said.out and "was not checked" in said.err
        assert json.loads((out / "export.json").read_text())["permissions"].startswith(
            "not checked"
        )

    def test_a_refused_tree_is_not_called_owner_only(self, tmp_path):
        root = tmp_path / "leaky"
        write_run(root, "ab07", extra_trial_columns={"note": "re-run of sub-ab07"})
        options = ExportOptions(accept_unverified_permissions=True)
        with pytest.raises(ExportNotPublished) as refused:
            export_deidentified(root, tmp_path / "export", options=options, shuffle=in_order)
        assert "owner-only" not in str(refused.value)
        assert "permissions were not checked" in str(refused.value)


@pytest.mark.skipif(MODES_ARE_PRIVATE, reason="this system has file modes to check")
class TestThisSystemHasNoFileModes:
    """The same refusal with nothing patched: on Windows the export's own
    check finds no file modes."""

    @pytest.fixture(autouse=True)
    def accept_unverified_permissions(self):
        """Not here: the export is asked without it."""

    def test_it_refuses_and_writes_nothing(self, data_root, tmp_path):
        before = tree_of(tmp_path)
        with pytest.raises(DataError, match="accept_unverified_permissions"):
            export_deidentified(data_root, tmp_path / "export", shuffle=in_order)
        assert tree_of(tmp_path) == before

    def test_the_command_refuses_too(self, data_root, tmp_path, capsys):
        out = tmp_path / "export"
        assert main(["export", "--data-root", str(data_root), "--out", str(out)]) == 1
        assert "--accept-unverified-permissions" in capsys.readouterr().err
        assert not out.exists()

    def test_said_to_be_private_it_exports_and_does_not_claim_owner_only(self, data_root, tmp_path):
        options = ExportOptions(accept_unverified_permissions=True)
        report = export_deidentified(
            data_root, tmp_path / "export", options=options, shuffle=in_order
        )
        assert report.permissions_verified is False
        assert len(find_runs(tmp_path / "export")) == 3


class TestNamesMadeFromTheData:
    """An export id from the key, and a version, subject or task from the
    data root, become folder and file names: each is one name inside the
    export, or nothing is written."""

    @pytest.mark.parametrize(
        "export_id",
        [
            "../../escaped",
            "..",
            "/tmp/escaped",
            "P001/../../escaped",
            "C:\\escaped",
            "P1",  # too short: the ids handed out have three digits or more
            "P01",
            "P000",
            "P0001",  # four digits do not start with 0
            "P1000000",  # past the last id
            "p001",
            "P001 ",
            " P001",
            "P001\n",
            "P00a",
            "P\u0661\u0662\u0663",  # digits, not ASCII ones
            "P\uff11\uff12\uff13",
            "S001",
            "sub-P001",
        ],
    )
    def test_a_key_with_an_id_this_module_does_not_hand_out_is_refused(
        self, data_root, tmp_path, export_id
    ):
        work = tmp_path / "work"
        work.mkdir()
        key = work / "key.tsv"
        text = "subject\texport_id\n" + f'ab07\t"{export_id}"\n'
        key.write_text(text, encoding="utf-8", newline="")
        key.chmod(0o600)
        before = tree_of(tmp_path)
        with pytest.raises(DataError, match="not an export key"):
            export_deidentified(data_root, work / "export", key_path=key, shuffle=in_order)
        assert tree_of(tmp_path) == before  # nothing created, not even a lock

    def test_an_invalid_id_of_a_subject_not_exported_is_refused_too(self, data_root, tmp_path):
        key = tmp_path / "key.tsv"
        key.write_text("subject\texport_id\nzz99\t../escaped\n")
        key.chmod(0o600)
        with pytest.raises(DataError, match="not an export key"):
            export_deidentified(data_root, tmp_path / "export", key_path=key, shuffle=in_order)
        assert not (tmp_path / "export").exists() and stagings(tmp_path) == []

    @pytest.mark.parametrize("export_id", ["P001", "P042", "P999", "P1000", "P999999"])
    def test_the_ids_it_hands_out_are_read_back(self, data_root, tmp_path, export_id):
        key = tmp_path / "key.tsv"
        key.write_text(f"subject\texport_id\nab07\t{export_id}\n")
        key.chmod(0o600)
        out = tmp_path / "export"
        export_deidentified(data_root, out, key_path=key, shuffle=in_order)
        assert (out / "v0.5.0" / f"sub-{export_id}").is_dir()

    def test_a_new_id_follows_the_key_past_three_digits(self, data_root, tmp_path):
        key = tmp_path / "key.tsv"
        rows = "".join(f"s{n}\tP{n:03d}\n" for n in range(1, 1000))
        key.write_text("subject\texport_id\n" + rows)
        key.chmod(0o600)
        export_deidentified(data_root, tmp_path / "export", key_path=key, shuffle=in_order)
        assert "ab07\tP1000\n" in key.read_text() and "mk02\tP1001\n" in key.read_text()

    @pytest.mark.parametrize("name", ["..", ".", "", "a/b", "a\\b", "/abs", "C:x", "a\0b"])
    def test_a_name_that_is_not_one_name_is_refused(self, tmp_path, name):
        import alhazen.analysis.export as export

        with pytest.raises(DataError, match="cannot be a folder or file name"):
            export._under(tmp_path, "sub-P001", name)

    def test_a_path_through_a_link_out_of_the_export_is_refused(self, tmp_path):
        import alhazen.analysis.export as export

        inside, outside = tmp_path / "export", tmp_path / "elsewhere"
        inside.mkdir()
        outside.mkdir()
        try:
            (inside / "sub-P001").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("no symbolic links here")
        with pytest.raises(DataError, match="outside the export"):
            export._under(inside, "sub-P001", "trials.csv")

    @pytest.mark.parametrize(
        "field, value",
        [
            ("subject", "../../escaped"),
            ("task", "x/../../escaped"),
            ("experiment_version", "1/../../.."),
        ],
    )
    def test_a_run_whose_names_would_leave_the_export_writes_nothing(
        self, data_root, tmp_path, monkeypatch, field, value
    ):
        """find_runs reads these from folder names, which hold no separator;
        the export does not rely on that."""
        import dataclasses

        import alhazen.analysis.export as export

        found = export.find_runs

        def with_a_bad_name(root):
            runs = found(root)
            return [dataclasses.replace(runs[0], **{field: value}), *runs[1:]]

        monkeypatch.setattr(export, "find_runs", with_a_bad_name)
        options = ExportOptions(keep_subject_ids=True)
        before = tree_of(tmp_path)
        with pytest.raises(DataError, match="cannot be a folder or file name"):
            export_deidentified(data_root, tmp_path / "export", options=options)
        assert tree_of(tmp_path) == before

    def test_a_destination_filled_meanwhile_is_not_written_over(
        self, data_root, tmp_path, monkeypatch
    ):
        """Something else takes ``out`` while the export is being written."""
        import alhazen.analysis.export as export

        out = tmp_path / "export"
        checked = export._identifiers

        def taken_meanwhile(*args, **kwargs):
            out.mkdir()
            (out / "theirs.txt").write_text("another program's")
            return checked(*args, **kwargs)

        monkeypatch.setattr(export, "_identifiers", taken_meanwhile)
        with pytest.raises(ExportNotPublished, match="was taken while the export ran") as held:
            export_deidentified(data_root, out, shuffle=in_order)
        assert tree_of(out) == {"theirs.txt": b"another program's"}
        # The finished export is kept where it was written, and named.
        staging = held.value.staging
        assert staging.is_dir() and str(staging) in str(held.value)
        assert len(find_runs(staging)) == 3

    def test_a_destination_that_is_a_link_is_refused(self, data_root, tmp_path):
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        link = tmp_path / "export"
        try:
            link.symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            pytest.skip("no symbolic links here")
        with pytest.raises(DataError, match="not an empty folder"):
            export_deidentified(data_root, link, shuffle=in_order)
        assert link.is_symlink() and list(elsewhere.iterdir()) == []
        assert stagings(tmp_path) == []

    def test_two_exports_at_once_to_one_destination(self, data_root, tmp_path):
        """One is published whole; the others are held or refused. None
        writes into another's tree."""
        out = tmp_path / "export"
        results: list[object] = []

        def one(key: Path) -> None:
            try:
                results.append(export_deidentified(data_root, out, key_path=key, shuffle=in_order))
            except DataError as e:
                results.append(e)

        threads = [
            threading.Thread(target=one, args=(tmp_path / f"key-{n}.tsv",)) for n in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        published = [r for r in results if not isinstance(r, Exception)]
        assert len(published) == 1 and len(results) == 4
        assert len(find_runs(out)) == 3
        for run in find_runs(out):
            assert verify_manifest(run.path, run.path / "manifest.yaml") == []
        for held in results:
            if isinstance(held, ExportNotPublished):
                assert len(find_runs(held.staging)) == 3

    def test_a_failure_while_writing_removes_only_its_own_folder(
        self, data_root, tmp_path, monkeypatch
    ):
        import alhazen.analysis.export as export

        theirs = tmp_path / "export.partial"
        theirs.mkdir()
        (theirs / "thesis.txt").write_text("the only copy")

        def fails(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(export, "_participants", fails)
        with pytest.raises(OSError, match="disk full"):
            export_deidentified(data_root, tmp_path / "export", shuffle=in_order)
        assert stagings(tmp_path) == [theirs]
        assert tree_of(theirs) == {"thesis.txt": b"the only copy"}
        assert not (tmp_path / "export").exists()
        assert not (tmp_path / "export-key.tsv").exists()


class TestTheKeyFile:
    """The mapping back to the subjects: private, written whole, and never
    over something that is not a key."""

    @posix
    def test_the_key_is_owner_only_whatever_the_umask(self, data_root, tmp_path):
        old = os.umask(0o000)  # the loosest: a plain write would be 0666
        try:
            export_deidentified(data_root, tmp_path / "export", shuffle=in_order)
        finally:
            os.umask(old)
        key = tmp_path / "export-key.tsv"
        assert mode(key) == 0o600
        assert [p.name for p in tmp_path.glob(".export-key*.tmp")] == []  # no draft left

    @posix
    def test_a_key_others_can_read_is_refused_and_not_changed(self, data_root, tmp_path):
        key = tmp_path / "key.tsv"
        key.write_text("subject\texport_id\nab07\tP009\n")
        key.chmod(0o644)
        with pytest.raises(DataError, match="chmod 600"):
            export_deidentified(data_root, tmp_path / "export", key_path=key, shuffle=in_order)
        assert mode(key) == 0o644
        assert key.read_text() == "subject\texport_id\nab07\tP009\n"
        assert not (tmp_path / "export").exists() and stagings(tmp_path) == []
        # Made private, it is used: the subject keeps the id it had.
        key.chmod(0o600)
        export_deidentified(data_root, tmp_path / "export", key_path=key, shuffle=in_order)
        assert key.read_text() == "subject\texport_id\nab07\tP009\nmk02\tP001\n"
        assert mode(key) == 0o600

    @pytest.mark.parametrize(
        "content",
        [
            b"my notes, not a key\n",
            b"",
            b"participant_id\tage\nsub-01\t23\n",
            b"subject\texport_id\nab07\tP001\nmk02\tP001\n",  # one id for two subjects
            b"subject\texport_id\nab07\tP001\nab07\tP002\n",  # a subject twice
            b"subject\texport_id\nab07\n",
            b"\xff\xfe\x00binary",
        ],
    )
    def test_a_file_that_is_not_a_key_is_refused_and_kept(self, data_root, tmp_path, content):
        key = tmp_path / "key.tsv"
        key.write_bytes(content)
        key.chmod(0o600)
        with pytest.raises(DataError, match="not an export key"):
            export_deidentified(data_root, tmp_path / "export", key_path=key, shuffle=in_order)
        assert key.read_bytes() == content
        assert not (tmp_path / "export").exists() and stagings(tmp_path) == []

    def test_a_key_that_is_a_link_is_refused(self, data_root, tmp_path):
        target = tmp_path / "somewhere-else.txt"
        target.write_text("subject\texport_id\n")
        target.chmod(0o600)
        key = tmp_path / "key.tsv"
        dangling = tmp_path / "dangling.tsv"
        try:
            key.symlink_to(target)
            dangling.symlink_to(tmp_path / "not-there.tsv")
        except OSError:
            pytest.skip("no symbolic links here")
        for link in (key, dangling):
            with pytest.raises(DataError, match="symbolic link"):
                export_deidentified(data_root, tmp_path / "export", key_path=link, shuffle=in_order)
            assert link.is_symlink()
        assert target.read_text() == "subject\texport_id\n"
        assert not (tmp_path / "not-there.tsv").exists()
        assert not (tmp_path / "export").exists()

    def test_a_key_path_that_is_a_folder_is_refused(self, data_root, tmp_path):
        folder = tmp_path / "keys"
        folder.mkdir()
        (folder / "kept.txt").write_text("kept")
        with pytest.raises(DataError, match="not a file"):
            export_deidentified(data_root, tmp_path / "export", key_path=folder, shuffle=in_order)
        assert tree_of(folder) == {"kept.txt": b"kept"}

    def test_the_key_is_never_in_the_data_root_or_the_export(self, data_root, tmp_path):
        before = tree_of(data_root)
        for inside in (data_root / "key.tsv", data_root / "v0.5.0" / "sub-ab07" / "key.tsv"):
            with pytest.raises(DataError, match="inside the data root"):
                export_deidentified(
                    data_root, tmp_path / "export", key_path=inside, shuffle=in_order
                )
        with pytest.raises(DataError, match="inside the export"):
            export_deidentified(
                data_root, tmp_path / "export", key_path=tmp_path / "export" / "k.tsv"
            )
        assert tree_of(data_root) == before
        assert not (tmp_path / "export").exists() and stagings(tmp_path) == []

    def test_a_link_into_the_data_root_does_not_get_round_it(self, data_root, tmp_path):
        way_in = tmp_path / "way-in"
        try:
            way_in.symlink_to(data_root, target_is_directory=True)
        except OSError:
            pytest.skip("no symbolic links here")
        before = tree_of(data_root)
        with pytest.raises(DataError, match="inside the data root"):
            export_deidentified(
                data_root, tmp_path / "export", key_path=way_in / "key.tsv", shuffle=in_order
            )
        assert tree_of(data_root) == before

    def test_the_key_is_not_in_the_export_or_a_refused_tree(self, data_root, tmp_path):
        out = tmp_path / "export"
        export_deidentified(data_root, out, shuffle=in_order)
        assert "export_id" not in everything(out) and "mk02" not in everything(out)
        root = tmp_path / "leaky"
        write_run(root, "ab07", extra_trial_columns={"note": "re-run of sub-ab07"})
        with pytest.raises(ExportNotPublished) as refused:
            export_deidentified(root, tmp_path / "second", shuffle=in_order)
        assert "export_id" not in everything(refused.value.staging)

    def test_a_key_that_appears_while_exporting_is_not_written_over(
        self, data_root, tmp_path, monkeypatch
    ):
        import alhazen.analysis.export as export

        key = tmp_path / "export-key.tsv"
        checked = export._identifiers

        def appears(*args, **kwargs):
            key.write_text("somebody else's file")
            return checked(*args, **kwargs)

        monkeypatch.setattr(export, "_identifiers", appears)
        with pytest.raises(DataError, match="appeared while the export ran"):
            export_deidentified(data_root, tmp_path / "export", shuffle=in_order)
        assert key.read_text() == "somebody else's file"
        assert not (tmp_path / "export").exists() and stagings(tmp_path) == []
        assert [p.name for p in tmp_path.glob(".export-key*.tmp")] == []

    def test_two_exports_sharing_a_key_do_not_lose_each_others_subjects(
        self, tmp_path, monkeypatch
    ):
        """Each has a subject the key does not know. Unserialized, both read
        the key, both hand out P002, and the second to write either drops
        the first's subject or is refused."""
        import alhazen.analysis.export as export

        roots = {name: tmp_path / name / "data" for name in ("one", "two")}
        write_run(roots["one"], "ab07")
        write_run(roots["one"], "new1")
        write_run(roots["two"], "ab07")
        write_run(roots["two"], "new2")
        key = tmp_path / "keys" / "key.tsv"
        key.parent.mkdir()
        key.write_text("subject\texport_id\nab07\tP001\n")
        key.chmod(0o600)

        # The first to have read the key waits for the other to have read it
        # too, if it can: without a lock both hold the same stale mapping.
        writing = export._write_export
        both_in = threading.Barrier(2)

        def after_reading(*args, **kwargs):
            # Broken: the other is waiting for the key, as it should.
            with contextlib.suppress(threading.BrokenBarrierError):
                both_in.wait(timeout=1.0)
            return writing(*args, **kwargs)

        monkeypatch.setattr(export, "_write_export", after_reading)
        failures: list[BaseException] = []

        def one(name: str) -> None:
            try:
                export_deidentified(roots[name], tmp_path / f"out-{name}", key_path=key)
            except BaseException as error:  # noqa: BLE001 - reported below
                failures.append(error)

        threads = [threading.Thread(target=one, args=(name,)) for name in roots]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert failures == []
        rows = [line.split("\t") for line in key.read_text().splitlines()[1:]]
        mapping = dict(rows)
        assert sorted(mapping) == ["ab07", "new1", "new2"]
        assert mapping["ab07"] == "P001"
        assert sorted(mapping.values()) == ["P001", "P002", "P003"]
        for name, new in (("one", "new1"), ("two", "new2")):
            folders = sorted(p.name for p in (tmp_path / f"out-{name}" / "v0.5.0").iterdir())
            assert folders == sorted(["sub-P001", f"sub-{mapping[new]}"])
        if MODES_ARE_PRIVATE:  # elsewhere the mode says nothing and is not checked
            assert access(key) == 0o600
        assert stagings(tmp_path) == []

    def test_an_export_waits_for_the_key_and_gives_up_without_writing(
        self, data_root, tmp_path, monkeypatch
    ):
        import alhazen.analysis.export as export

        work = tmp_path / "work"
        work.mkdir()
        key = work / "key.tsv"
        monkeypatch.setattr(export, "KEY_LOCK_WAIT_S", 0.2)
        with export._key_lock(key):
            before = tree_of(tmp_path)
            with pytest.raises(DataError, match="another export has been using the key"):
                export_deidentified(data_root, work / "export", key_path=key, shuffle=in_order)
            assert tree_of(tmp_path) == before
        export_deidentified(data_root, work / "export", key_path=key, shuffle=in_order)
        assert key.read_text() == "subject\texport_id\nab07\tP001\nmk02\tP002\n"

    def test_a_lock_that_is_a_link_is_refused(self, data_root, tmp_path):
        work = tmp_path / "work"
        work.mkdir()
        target = tmp_path / "unrelated.txt"
        target.write_text("unrelated")
        try:
            (work / ".key.tsv.lock").symlink_to(target)
        except OSError:
            pytest.skip("no symbolic links here")
        with pytest.raises(DataError, match="lock file"):
            export_deidentified(
                data_root, work / "export", key_path=work / "key.tsv", shuffle=in_order
            )
        assert target.read_text() == "unrelated"
        assert not (work / "export").exists() and not (work / "key.tsv").exists()

    def test_without_hard_links_a_new_key_is_not_written_and_nothing_is_published(
        self, data_root, tmp_path, monkeypatch
    ):
        """Creating the key any other way could write over a file that
        appeared at its path: the export refuses instead."""
        import alhazen.analysis.export as export

        def no_links(*args, **kwargs):
            raise OSError(95, "Operation not supported")

        monkeypatch.setattr(export.os, "link", no_links)
        with pytest.raises(DataError, match="hard links"):
            export_deidentified(data_root, tmp_path / "export", shuffle=in_order)
        assert not (tmp_path / "export-key.tsv").exists()
        assert not (tmp_path / "export").exists() and stagings(tmp_path) == []
        assert [p.name for p in tmp_path.glob(".export-key*.tmp")] == []

    def test_a_key_changed_while_exporting_is_not_written_over(
        self, data_root, tmp_path, monkeypatch
    ):
        import alhazen.analysis.export as export

        key = tmp_path / "key.tsv"
        key.write_text("subject\texport_id\nab07\tP009\n")
        key.chmod(0o600)
        checked = export._identifiers
        theirs = "subject\texport_id\nab07\tP009\nzz99\tP010\n"

        def changes(*args, **kwargs):
            key.write_text(theirs)  # another export added a subject
            return checked(*args, **kwargs)

        monkeypatch.setattr(export, "_identifiers", changes)
        with pytest.raises(DataError, match="changed while the export ran"):
            export_deidentified(data_root, tmp_path / "export", key_path=key, shuffle=in_order)
        assert key.read_text() == theirs
        assert not (tmp_path / "export").exists()

    def test_a_key_saved_by_the_program_that_held_it_is_not_written_over(
        self, data_root, tmp_path, monkeypatch
    ):
        """On Windows a spreadsheet holding the key refuses the replacement, which is tried
        again: what it saved before letting go is not the file that was read."""
        import alhazen._atomic as atomic

        key = tmp_path / "key.tsv"
        key.write_text("subject\texport_id\nab07\tP009\n")
        key.chmod(0o600)
        theirs = "subject\texport_id\nab07\tP009\nzz99\tP010\n"
        real = os.replace

        def held(source, target):
            if Path(target) == key and key.read_text() != theirs:
                key.write_text(theirs)
                raise PermissionError(13, "Access is denied")
            return real(source, target)

        monkeypatch.setattr(atomic.os, "replace", held)
        # Only the replacement is on Windows here: the rest of the export stays on this platform.
        monkeypatch.setattr(atomic, "sys", SimpleNamespace(platform="win32"))
        monkeypatch.setattr(atomic.time, "sleep", lambda s: None)
        with pytest.raises(DataError, match="changed while the export ran"):
            export_deidentified(data_root, tmp_path / "export", key_path=key, shuffle=in_order)
        assert key.read_text() == theirs

    def test_the_report_says_the_copy_is_to_be_read_first(self, data_root, tmp_path, capsys):
        out = tmp_path / "export"
        assert main(["export", "--data-root", str(data_root), "--out", str(out)]) == 0
        said = capsys.readouterr().out
        assert "pseudonymized, not anonymous" in said and "before sharing" in said
        status = json.loads((out / "export.json").read_text())["status"]
        assert status.startswith("pseudonymized, not anonymous")


class TestTheBidsLayout:
    def test_trials_and_events_as_bids_over_the_cleaned_folders(self, data_root: Path, tmp_path):
        out = tmp_path / "bids"
        export_deidentified(data_root, out, options=ExportOptions(layout="bids"), shuffle=in_order)

        description = json.loads((out / "dataset_description.json").read_text())
        assert description["BIDSVersion"] and description["DatasetType"] == "raw"
        assert (out / "participants.tsv").read_text().splitlines()[1] == "sub-P001\t20-24\tfemale"
        assert "age_range" in json.loads((out / "participants.json").read_text())
        assert (out / ".bidsignore").read_text() == "export.json\n"

        beh = out / "sub-P001" / "ses-001" / "beh"
        stem = "sub-P001_ses-001_task-dots_run-01"
        assert sorted(p.name for p in beh.iterdir() if "run-01" in p.name) == [
            f"{stem}_beh.json", f"{stem}_beh.tsv", f"{stem}_events.json", f"{stem}_events.tsv",
        ]  # fmt: skip
        assert (beh / f"{stem}_beh.tsv").read_text().splitlines() == [
            "trial_index\toutcome\tt_trial_start\trt_ms",
            "1\tCORRECT\t0.5\t412.0",
            "2\tWRONG\t3.5\tn/a",
        ]
        assert (beh / f"{stem}_events.tsv").read_text().splitlines() == [
            "onset\tduration\ttrial_type\ttrial_index\tpayload_json",
            "0.5\tn/a\tTRIAL_START\t1\t{}",
            '1.25\tn/a\tOPERATOR_COMMAND\t1\t{"name": "pause"}',
        ]
        # Every column is described, and the times say what they are.
        sidecar = json.loads((beh / f"{stem}_beh.json").read_text())
        assert sidecar["TaskName"] == "dots"
        assert {"trial_index", "outcome", "t_trial_start", "rt_ms"} <= set(sidecar)
        assert "not a hardware-measured onset" in sidecar["t_trial_start"]["Description"]
        events = json.loads((beh / f"{stem}_events.json").read_text())
        assert "not a hardware-measured onset" in events["onset"]["Description"]
        assert all(isinstance(value, dict) for value in events.values())
        # The cleaned alhazen folders are the source data, readable as ever.
        (first, *_rest) = find_runs(out / "sourcedata" / "alhazen")
        assert len(load_run(first.path).trials) == 2
        text = everything(out)
        for identifier in ("ab07", "mk02", EXPERIMENTER, str(data_root), "2026-09-28"):
            assert identifier not in text, identifier

    def test_two_versions_of_one_run_do_not_collide(self, tmp_path):
        root = tmp_path / "data"
        write_run(root, "ab07", version="0.4.0")
        write_run(root, "ab07", version="0.5.0")
        out = tmp_path / "bids"
        export_deidentified(root, out, options=ExportOptions(layout="bids"), shuffle=in_order)
        names = sorted(p.name for p in (out / "sub-P001/ses-001/beh").glob("*_beh.tsv"))
        assert names == [
            "sub-P001_ses-001_task-dots_acq-v040_run-01_beh.tsv",
            "sub-P001_ses-001_task-dots_acq-v050_run-01_beh.tsv",
        ]


class TestTheCommand:
    def test_alhazen_export(self, data_root: Path, tmp_path, capsys):
        out = tmp_path / "export"
        assert main(["export", "--data-root", str(data_root), "--out", str(out)]) == 0
        said = capsys.readouterr().out
        assert "exported 3 run(s) of 2 subject(s)" in said and "session.log x3" in said
        assert len(find_runs(out)) == 3
        # A second export into the same folder is refused, and says why.
        assert main(["export", "--data-root", str(data_root), "--out", str(out)]) == 1
        assert "CANNOT EXPORT" in capsys.readouterr().err

    def test_the_bids_layout_and_the_options(self, data_root: Path, tmp_path):
        out = tmp_path / "bids"
        code = main(
            ["export", "--data-root", str(data_root), "--out", str(out), "--layout", "bids",
             "--age-bin", "10", "--subject", "ab07", "--key", str(tmp_path / "k.tsv")]
        )  # fmt: skip
        assert code == 0
        assert (out / "participants.tsv").read_text().splitlines()[1].split("\t")[1] == "20-29"
        assert (tmp_path / "k.tsv").exists()
        assert [p.name for p in out.glob("sub-*")] != []
