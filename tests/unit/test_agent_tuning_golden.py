"""``alhazen.agent.tuning.golden``: an entry read from a folder, and what is refused."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from tests.unit.tuning_golden import (
    FAULTS,
    METHODS,
    TASK_PATH,
    entry,
    reference_files,
    write_deviating_entry,
    write_entry,
)

from alhazen.agent.tuning.golden import GoldenError, apply_fault, files_sha256, load

EXPECTED = entry()["expected"][0]


def rewrite(folder: Path, **changes) -> None:
    (folder / "golden.json").write_text(json.dumps(entry(**changes)), encoding="utf-8")


def problems(folder: Path) -> list[str]:
    with pytest.raises(GoldenError) as refused:
        load(folder)
    return refused.value.problems


def test_an_entry_is_read_whole(tmp_path):
    golden = load(write_entry(tmp_path))
    assert golden.title == "Dot side" and golden.methods == METHODS
    assert golden.files == reference_files() and golden.sha256 == files_sha256(golden.files)
    assert golden.commit == "0123456789abcdef0123456789abcdef01234567"
    assert [(s.id, s.value) for s in golden.deviations] == [("response-timeout", "30000 ms")]
    assert [(s.id, s.value) for s in golden.unstated] == [("dot-diameter", "0.5 degrees")]
    assert [(f.name, f.item) for f in golden.faults] == [(f["name"], f["item"]) for f in FAULTS]


def test_expected_levels_are_full_marks_except_where_a_deviation_was_audited(tmp_path):
    clean = load(write_entry(tmp_path / "clean"))
    assert set(clean.expected_levels().values()) == {"full"}
    assert [e.deviations for e in clean.expected] == [("response-timeout",)]
    deviating = load(write_deviating_entry(tmp_path / "deviating"))
    assert deviating.expected_levels() == {
        **clean.expected_levels(),
        "timing": "partial",
    }
    # No deviation, nothing to declare.
    assert load(write_entry(tmp_path / "none", deviations=[], expected=[])).expected == ()
    absent = write_entry(tmp_path / "absent", deviations=[])
    data = json.loads((absent / "golden.json").read_text(encoding="utf-8"))
    del data["expected"]
    (absent / "golden.json").write_text(json.dumps(data), encoding="utf-8")
    assert load(absent).expected == ()


def test_the_sha256_is_over_paths_and_bytes_in_sorted_order():
    assert files_sha256({"b": b"2", "a": b"1"}) == files_sha256({"a": b"1", "b": b"2"})
    different = [{"a": b"12"}, {"a": b"1", "b": b"2"}, {"a1": b"2"}, {"a": b"1\n"}]
    assert len({files_sha256(files) for files in different}) == 4


def test_a_reference_that_changed_is_refused_and_both_sums_are_said(tmp_path):
    write_entry(tmp_path)
    task = tmp_path / "reference" / TASK_PATH
    task.write_text(task.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    (problem,) = problems(tmp_path)
    changed = dict(reference_files(), **{TASK_PATH: task.read_bytes()})
    assert problem.startswith("the reference has changed: the sha256 of its 10 files is ")
    assert files_sha256(changed) in problem and files_sha256(reference_files()) in problem
    # A file added beside the others is a change too.
    write_entry(tmp_path)
    (tmp_path / "reference" / "notes.txt").write_text("x", encoding="utf-8")
    assert "the reference has changed" in problems(tmp_path)[0]


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"version": 2}, "version is 2; this alhazen reads 1"),
        ({"title": " "}, "title is missing or empty"),
        ({"extra": 1}, "golden.json has an unknown key 'extra'"),
        ({"methods": "../methods.txt"}, "methods: '../methods.txt' is not a path inside"),
        ({"methods": "/etc/hostname"}, "methods: '/etc/hostname' is not a path inside"),
        ({"methods": "missing.txt"}, "methods: 'missing.txt' does not exist"),
        ({"reference": {"folder": "reference"}}, "reference.commit is not a commit id"),
        ({"unstated": None}, "unstated is missing or is not a list"),
        ({"expected": []}, "deviation 'response-timeout' is in no entry of expected: say which"),
        ({"expected": {}}, "expected is not a list"),
        (
            {"expected": [{"item": "timing", "level": "partial"}]},
            "expected, entry 1: must have exactly item, level, deviations and audit",
        ),
        (
            {"expected": [{**EXPECTED, "item": "runs"}]},
            "expected, entry 1: item 'runs' is not a rubric item a reviewer fills",
        ),
        (
            {"expected": [{**EXPECTED, "level": "low"}]},
            "expected, entry 1: level 'low' is not full, partial or none",
        ),
        (
            {"expected": [{**EXPECTED, "deviations": ["other"]}]},
            "expected, entry 1: 'other' is not the id of a deviation",
        ),
        (
            {"expected": [{**EXPECTED, "deviations": []}]},
            "expected, entry 1: deviations must list at least one deviation id",
        ),
        (
            {"expected": [{**EXPECTED, "audit": " "}]},
            "expected, entry 1: audit is empty; say what was checked to decide the level",
        ),
        (
            {"expected": [EXPECTED, EXPECTED]},
            "expected, entry 2: item 'timing' is given twice",
        ),
        (
            {"expected": [{**EXPECTED, "level": "none"}]},
            "fault 'fixation-one-frame-long' must lower 'timing', which the reference is "
            "expected to get at the lowest level: it cannot show anything",
        ),
        (
            {"unstated": [{"id": "dot", "text": "The dot."}]},
            "unstated, entry 1: must have exactly id, text and value",
        ),
        (
            {"unstated": [{"id": "response-timeout", "text": "x", "value": 1}]},
            "unstated, entry 1: id 'response-timeout' is used twice",
        ),
        (
            {"faults": [{**FAULTS[0], "item": "speed"}]},
            "faults, entry 1: item 'speed' is not a rubric item",
        ),
        (
            {"faults": [{**FAULTS[0], "item": ["timing"]}]},
            "faults, entry 1: item ['timing'] is not a rubric item",
        ),
        ({"faults": [FAULTS[0], FAULTS[0]]}, "name 'fixation-one-frame-long' is used twice"),
        (
            {"faults": [{**FAULTS[0], "edits": []}]},
            "faults, entry 1: edits must be a list with at least one edit",
        ),
        (
            {
                "faults": [
                    {**FAULTS[0], "edits": [{"path": "run.py", "find": "import", "replace": ""}]}
                ]
            },
            "fault 'fixation-one-frame-long', edit 1: its find text occurs",
        ),
        (
            {"faults": [{**FAULTS[0], "edits": [{"path": "no.py", "find": "a", "replace": "b"}]}]},
            "fault 'fixation-one-frame-long', edit 1: the reference has no file 'no.py'",
        ),
        (
            {"faults": [{**FAULTS[0], "edits": [{"path": "run.py", "find": "a", "replace": "a"}]}]},
            "faults, entry 1, edit 1: find is empty or equal to replace",
        ),
    ],
)
def test_what_is_wrong_with_an_entry_is_said_exactly(tmp_path, changes, said):
    write_entry(tmp_path)
    rewrite(tmp_path, **changes)
    assert any(said in problem for problem in problems(tmp_path)), problems(tmp_path)


def test_everything_wrong_is_said_at_once(tmp_path):
    write_entry(tmp_path)
    rewrite(tmp_path, title="", methods="missing.txt", deviations=None)
    assert len(problems(tmp_path)) == 3


def test_a_folder_without_an_entry_says_so(tmp_path):
    assert problems(tmp_path)[0].startswith("golden.json cannot be read")
    (tmp_path / "golden.json").write_text("{", encoding="utf-8")
    assert problems(tmp_path)[0].startswith("golden.json is not JSON")


@pytest.mark.skipif(os.name == "nt", reason="making a link needs a privilege on Windows")
def test_links_that_leave_the_folder_are_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not the entry's", encoding="utf-8")
    folder = write_entry(tmp_path / "entry")
    # A file of the reference, a folder of it, the methods and the reference folder itself.
    (folder / "reference" / "linked.txt").symlink_to(outside / "secret.txt")
    assert "reference: 'linked.txt' is a link that leaves the entry's folder" in problems(folder)
    (folder / "reference" / "linked.txt").unlink()
    (folder / "reference" / "more").symlink_to(outside, target_is_directory=True)
    assert "reference: 'more' is a link that leaves the entry's folder" in problems(folder)
    (folder / "reference" / "more").unlink()
    (folder / "methods.txt").unlink()
    (folder / "methods.txt").symlink_to(outside / "secret.txt")
    assert "methods: 'methods.txt' leads outside the entry's folder" in problems(folder)
    (folder / "elsewhere").symlink_to(outside, target_is_directory=True)
    rewrite(folder, reference={**entry()["reference"], "folder": "elsewhere"})
    assert "reference.folder: 'elsewhere' leads outside the entry's folder" in problems(folder)


def test_a_fault_is_applied_to_a_copy_and_changes_only_what_it_names(tmp_path):
    golden = load(write_entry(tmp_path))
    before = dict(golden.files)
    for fault in golden.faults:
        changed = apply_fault(golden.files, fault)
        differing = {path for path in changed if changed[path] != before[path]}
        assert differing == {edit.path for edit in fault.edits} and set(changed) == set(before)
        for edit in fault.edits:
            assert edit.find.encode() not in changed[edit.path]
    assert golden.files == before
    swapped = apply_fault(golden.files, golden.fault("keys-swapped"))[TASK_PATH].decode()
    assert 'KEY_FOR_SIDE = {"left": "j", "right": "f"}' in swapped
    # The same fault a second time finds nothing to change, and says so.
    with pytest.raises(GoldenError, match="occurs 0 times in 'src/dot_side/task.py', not once"):
        apply_fault(
            apply_fault(golden.files, golden.fault("keys-swapped")), golden.fault("keys-swapped")
        )
