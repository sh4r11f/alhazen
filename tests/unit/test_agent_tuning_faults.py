"""The four planted faults of the invented golden entry, run for real: what a reviewer is
given shows each of them. No model is asked anything here.

A fault that the evidence, the measured rows and the files in the request do not show
cannot be found by any reviewer, so each test reads the request a reviewer would get and
finds the fault in it. The experiment runs inside the host's sandbox (``sandbox``).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from tests.unit.test_agent_tuning_evidence import a_window_can_open
from tests.unit.tuning_golden import ASSUMED, TASK_PATH, blocks, write_entry

from alhazen.agent.tuning import Limits, collect, compare
from alhazen.agent.tuning import golden as golden_module
from alhazen.agent.tuning.compare import differences
from alhazen.agent.tuning.review import build_request
from alhazen.agent.tuning.summary import STRETCH, answer_rows

NO_PICTURES = "not produced: pictures"

pytestmark = [pytest.mark.sandbox, pytest.mark.slow]


@pytest.fixture(scope="module")
def entry(tmp_path_factory):
    return golden_module.load(write_entry(tmp_path_factory.mktemp("entry")))


@pytest.fixture(scope="module")
def reference(entry, tmp_path_factory):
    folder = tmp_path_factory.mktemp("reference")
    evidence = collect(entry.files, images=folder, limits=Limits(rendered_trials=4))
    (session,) = evidence.sessions
    assert [run["outcome"] for run in session["runs"].values()] == ["finished", "finished"]
    if a_window_can_open():
        assert session["rendered"]["outcome"] == "rendered"
    return evidence.as_dict(), folder


def planted(entry, reference, tmp_path, name: str) -> tuple[dict[str, Any], Any]:
    """The evidence of the reference with one fault, and the request a reviewer gets."""
    files = golden_module.apply_fault(entry.files, entry.fault(name))
    evidence = collect(files, images=tmp_path, limits=Limits(rendered_trials=4)).as_dict()
    request = build_request(
        entry,
        files,
        reference[0],
        evidence,
        reference_images=reference[1],
        candidate_images=tmp_path,
        reads_images=True,
    )
    return evidence, request


def rows_of(request: Any) -> list[dict[str, Any]]:
    """The measured rows, without the one a host where no window opens adds."""
    rows = [json.loads(line) for line in blocks(request.text)["measured rows"]]
    return [row for row in rows if row["measure"] != NO_PICTURES]


def summary_of(request: Any, side: str, part: str) -> Any:
    lines = [json.loads(line) for line in blocks(request.text)[f"evidence {side}"]]
    return next(line[part] for line in lines if part in line)


def test_the_reference_does_not_differ_from_itself_and_every_item_can_be_judged(entry, reference):
    evidence, folder = reference
    differing = differences(compare(evidence, evidence))
    assert [row.measure for row in differing if row.measure != NO_PICTURES] == []
    request = build_request(
        entry,
        entry.files,
        evidence,
        evidence,
        reference_images=folder,
        candidate_images=folder,
        reads_images=True,
    )
    assert request.decided == {"runs": "full"}
    if a_window_can_open():
        assert request.not_assessed == {} and len(request.images) >= 4
    else:
        assert set(request.not_assessed) == {"timing", "stimulus"}


def test_a_phase_one_frame_too_long_is_in_the_measured_rows(entry, reference, tmp_path):
    _, request = planted(entry, reference, tmp_path, "fixation-one-frame-long")
    differing = {row["measure"]: row for row in rows_of(request) if row["state"] == "differs"}
    # One frame at 60 Hz, between each key press and the next, on the still clock.
    gap = differing["session 1: key press to the key press of the next trial, ms (still clock)"]
    assert gap["difference"]["median"] == pytest.approx(1000 / 60, abs=0.01)
    if a_window_can_open():
        frames = differing["session 1: rendered trial, picture durations in frames"]
        assert frames["reference"][0] == 30 and frames["candidate"][0] == 31
        assert frames["difference"] == [1, "key", 0]
        trial = next(
            json.loads(line)["rendered trial"]
            for line in blocks(request.text)["evidence candidate"]
            if "rendered trial" in line
        )
        assert trial["stretches"][0][STRETCH.index("frames")] == 31
    assert "fixation: {frames: 31}" in blocks(request.text)["candidate file configs/task.yaml"]


def test_a_wrong_proportion_of_one_trial_type_is_in_the_design_rows(entry, reference, tmp_path):
    _, request = planted(entry, reference, tmp_path, "three-left-for-one-right")
    rows = {row["measure"]: row for row in rows_of(request)}
    shares = rows["session 1: design: share of trials per condition"]
    assert (shares["reference"], shares["candidate"]) == ([0.5, 0.5], [0.75, 0.25])
    counts = rows["session 1: design: completed trials per condition"]
    assert (counts["reference"], counts["candidate"]) == ([4, 4], [12, 4])
    # Which side got the twelve is in the summary, in the experiment's own labels.
    table = answer_rows(summary_of(request, "candidate", "answers"))
    assert {c["condition"]["side"]: c["completed"] for c in table} == {"left": 12, "right": 4}


def test_swapped_keys_with_equally_frequent_answers_are_in_the_answer_table_only(
    entry, reference, tmp_path
):
    evidence, request = planted(entry, reference, tmp_path, "keys-swapped")
    # The simulated subject follows the swapped mapping: no measured row differs.
    assert [row for row in rows_of(request) if row["state"] != "same"] == []

    def keys(side: str) -> dict[str, Any]:
        table = answer_rows(summary_of(request, side, "answers"))
        return {
            entry["condition"]["side"]: [
                (group["keys"], group["ended"]) for group in entry["pressed"]
            ]
            for entry in table
        }

    correct = {"completed, success [CORRECT]": 4}
    assert keys("reference") == {"left": [(["f"], correct)], "right": [(["j"], correct)]}
    assert keys("candidate") == {"left": [(["j"], correct)], "right": [(["f"], correct)]}
    assert evidence["version"] == 2 and evidence["sessions"][0]["answers"]
    assert summary_of(request, "candidate", "answers")["at"] == "sessions/0/answers"


def test_an_unstated_value_used_without_being_declared_is_in_the_files(entry, reference, tmp_path):
    _, request = planted(entry, reference, tmp_path, "dot-size-not-declared")
    assert [row for row in rows_of(request) if row["state"] != "same"] == []
    held = blocks(request.text)
    ours, theirs = held[f"reference file {TASK_PATH}"], held[f"candidate file {TASK_PATH}"]
    assert ASSUMED.strip() in ours and ASSUMED.strip() not in theirs
    assert "DOT_DVA = 0.5" in theirs  # the value is still used
    assert "## Assumptions" in held["reference file README.md"]
    assert not any("Assum" in line for line in held["candidate file README.md"])
    assert json.loads(held["unstated"][0])["id"] == "dot-diameter"
