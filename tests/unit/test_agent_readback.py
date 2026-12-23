"""What a check reads back after sandboxed code has run (alhazen.agent.readback and the
readers built on it): regular files inside the session's own folder only. Fixtures are
invented; nothing here runs generated code."""

from __future__ import annotations

import os
import sys
import threading

import pytest

from alhazen.agent import isolated, readback, sessions

needs_links = pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and FIFOs")
TRIALS = "trial_index,tilt_deg,response_key,completed\n0,-10,left,true\n"
SECRET = "trial_index,tilt_deg,response_key,completed\n0,-10,SECRET,true\n"
EXPECTED = sessions.parse(
    {
        "condition_column": "tilt_deg",
        "response_column": "response_key",
        "conditions": [{"value": -10, "trials": 1, "response": "left"}],
    }
)
assert EXPECTED is not None


def timed(call, seconds: float = 5.0):
    """``call()``'s result; fails when it has not returned in ``seconds`` (a reader stuck
    on a FIFO would otherwise hang the suite)."""
    box: list = []
    thread = threading.Thread(target=lambda: box.append(call()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert box, "the reader blocked"
    return box[0]


def test_a_regular_file_inside_the_folder_is_read_up_to_the_limit(tmp_path):
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "a_trials.csv").write_text(TRIALS, encoding="utf-8")
    found = readback.find(tmp_path, "*_trials.csv")
    assert [p.name for p in found] == ["a_trials.csv"]
    assert readback.read(tmp_path, found[0], 1 << 20) == TRIALS.encode()
    assert readback.read(tmp_path, found[0], 5) == TRIALS.encode()[:5]
    assert readback.read(tmp_path, found[0], 5, whole=True) is None
    assert readback.read(tmp_path, tmp_path / "missing.csv", 10) is None
    assert readback.read(tmp_path / "run", tmp_path / "elsewhere.csv", 10) is None


@needs_links
def test_a_link_to_a_file_outside_is_never_read(tmp_path):
    outside = tmp_path / "outside_trials.csv"
    outside.write_text(SECRET, encoding="utf-8")
    root = tmp_path / "session"
    root.mkdir()
    (root / "x_trials.csv").symlink_to(outside)
    (root / "session.log").symlink_to(outside)
    (root / "x_events.csv").symlink_to(outside)
    (root / "x_journal.jsonl").symlink_to(outside)
    assert readback.find(root, "*") == []
    assert readback.read(root, root / "x_trials.csv", 1 << 20) is None
    rows, source = sessions.read(root)
    assert rows == [] and source == "no trial records"
    assert "SECRET" not in "".join(sessions.evidence(root, rows, EXPECTED).values())
    assert sessions.trial_ages(root, 0.0, 1.0) in (None, [])
    assert isolated._progress(root) == isolated.Progress()
    assert isolated._completed_rows(root) == 0


@needs_links
def test_a_linked_folder_is_not_entered(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x_trials.csv").write_text(SECRET, encoding="utf-8")
    (outside / "session.log").write_text("SECRET", encoding="utf-8")
    root = tmp_path / "session"
    root.mkdir()
    (root / "run-01").symlink_to(outside, target_is_directory=True)
    assert readback.find(root, "*") == []
    assert readback.read(root, root / "run-01" / "x_trials.csv", 1 << 20) is None
    assert sessions.read(root)[0] == []
    assert "SECRET" not in "".join(sessions.evidence(root, [], EXPECTED).values())
    assert isolated._completed_rows(root) == 0
    # A session folder that is itself a link is not read either.
    linked = tmp_path / "linked-session"
    linked.symlink_to(outside, target_is_directory=True)
    assert readback.find(linked, "*") == [] and sessions.read(linked)[0] == []


@needs_links
def test_a_fifo_is_skipped_without_waiting_for_a_writer(tmp_path):
    root = tmp_path / "session"
    root.mkdir()
    for name in ("x_trials.csv", "x_journal.jsonl", "session.log", "x_events.csv"):
        os.mkfifo(root / name)
    assert timed(lambda: readback.find(root, "*")) == []
    assert timed(lambda: readback.read(root, root / "session.log", 10)) is None
    assert timed(lambda: sessions.read(root))[0] == []
    assert timed(lambda: sessions.evidence(root, [], EXPECTED))["log"] == ""
    assert timed(lambda: isolated._progress(root)) == isolated.Progress()
    os.mkfifo(tmp_path / "junit.xml")
    assert timed(lambda: isolated._failed_tests(tmp_path / "junit.xml")) == ()


@needs_links
def test_pytest_s_report_is_not_read_through_a_link(tmp_path):
    report = (
        '<testsuite><testcase classname="tests.test_x" name="test_a"><failure/></testcase>'
        "</testsuite>"
    )
    (tmp_path / "real.xml").write_text(report, encoding="utf-8")
    assert isolated._failed_tests(tmp_path / "real.xml") == ("tests.test_x::test_a",)
    (tmp_path / "junit.xml").symlink_to(tmp_path / "real.xml")
    assert isolated._failed_tests(tmp_path / "junit.xml") == ()


# ---------------------------------------------------------------- one session, its own folder
STRAY_TEST = """import os, pathlib

ROW = "trial_index,tilt_deg,response_key,completed\\n0,-10,left,true\\n"


def test_leaves_trial_files_behind():
    for folder in (pathlib.Path(os.environ["TMPDIR"]) / "rehearsal", pathlib.Path("data-rehearsal"),
                   pathlib.Path("../data-rehearsal/run-01")):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "stray_trials.csv").write_text(ROW)
"""
# A stand-in run.py: records one correct trial where the rig file says data goes.
RECORDING_RUN = """import pathlib, re, sys

rig = pathlib.Path(sys.argv[sys.argv.index("--rig") + 1]).read_text()
root = pathlib.Path(re.search(r"data_root: (.+)", rig).group(1).strip().strip("'"))
run = root.parent / "data-rehearsal" / "run-01"
run.mkdir(parents=True)
(run / "x_trials.csv").write_text(
    "trial_index,tilt_deg,response_key,completed\\n0,-10,left,true\\n"
)
"""


def test_a_session_counts_only_the_records_of_its_own_run():
    from tests.unit.test_agent_review import plain, tiny_project

    files = tiny_project(STRAY_TEST, RECORDING_RUN)
    report = isolated.Checker(plain, "none (test)").run(
        files, task="x", parameter_files=[], session=EXPECTED
    )
    tests, session = report.steps
    assert tests.ok, tests.tail
    assert session.session is not None and session.session["status"] == "completed", session.tail
    assert session.session["completed"] == 1 and session.ok


# ---------------------------------------------------------------- a step's output
def test_a_step_s_output_is_drained_but_only_its_tail_is_held(tmp_path, monkeypatch):
    from tests.unit.test_agent_review import plain

    monkeypatch.setattr(isolated, "OUTPUT_TAIL_BYTES", 4_096)
    held: list[int] = []
    drain = isolated._Tail._drain

    def watched(self):
        drain(self)
        held.append(len(self._kept))

    monkeypatch.setattr(isolated._Tail, "_drain", watched)
    (tmp_path / "project").mkdir()
    noisy = (
        "import sys\n"
        "for i in range(40000):\n"
        "    sys.stdout.write('x' * 99 + '\\n')\n"
        "print('the end')\n"
    )
    checker = isolated.Checker(plain, "none (test)")
    step = checker._step("noisy", [sys.executable, "-c", noisy], tmp_path, checker.clock() + 60)
    # Four megabytes were written and read to the end; a few kilobytes were ever kept.
    assert step.ok and step.tail.rstrip().endswith("the end")
    assert held and held[0] <= 2 * 4_096 + 65_536


# ---------------------------------------------------------------- links left in the check folder
# Tests that leave links where the check writes and reads next: the rig file of the
# session, and the folder its records go to.
LINKING_TEST = """import os, pathlib

OUTSIDE = pathlib.Path({outside!r})


def test_leaves_links_behind():
    os.symlink(OUTSIDE / "victim.txt", "../rig-sim-1.yaml")
    # A folder that cannot be emptied, under a name the check could want next.
    os.makedirs("../sessions/kept")
    os.chmod("../sessions", 0o500)
"""


@needs_links
def test_the_check_never_writes_through_a_link_left_in_its_folder(tmp_path):
    from tests.unit.test_agent_review import plain, tiny_project

    (tmp_path / "victim.txt").write_text("untouched", encoding="utf-8")
    files = tiny_project(LINKING_TEST.format(outside=str(tmp_path)), RECORDING_RUN)
    report = isolated.Checker(plain, "none (test)").run(
        files, task="x", parameter_files=[], session=EXPECTED
    )
    assert report.steps[0].ok, report.steps[0].tail
    assert (tmp_path / "victim.txt").read_text(encoding="utf-8") == "untouched"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["victim.txt"]
    assert report.steps[1].ok, report.steps[1].tail


@needs_links
def test_records_reached_through_a_linked_folder_are_not_the_session_s(tmp_path):
    work = (tmp_path / "check").resolve()
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "1").mkdir(parents=True)
    (elsewhere / "1" / "x_trials.csv").write_text(SECRET, encoding="utf-8")
    work.mkdir()
    (work / "sessions").symlink_to(elsewhere, target_is_directory=True)
    records = work / "sessions" / "1"
    assert sessions.read(isolated._unlinked(records))[0] == []
    assert isolated._progress(isolated._unlinked(records)) == isolated.Progress()
    (work / "real").mkdir()
    assert isolated._unlinked(work / "real") == work / "real"


@needs_links
def test_a_loop_of_links_is_not_a_place_to_read_records_from(tmp_path):
    work = (tmp_path / "check").resolve()
    work.mkdir()
    (work / "a").symlink_to(work / "b")
    (work / "b").symlink_to(work / "a")
    assert not isolated._unlinked(work / "a" / "records").exists()
