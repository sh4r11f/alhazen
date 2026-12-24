"""``alhazen.agent.tuning.validation`` and ``alhazen tune review|validate``: reviews run
from a golden entry, what is kept between runs, and the report that says whether a
reviewer finds the planted faults.

Nothing is executed here and no request leaves the process: the evidence of each set of
files is a hand-written record (``evidence_for``) and the reviewer is a script that reads
the request it is sent (``careful``). That a real experiment's evidence shows each fault
is tested in test_agent_tuning_faults.py; how a real model answers is not tested at all.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.unit.tuning_golden import (
    TASK_PATH,
    ScriptedReviewer,
    answer_for,
    blocks,
    record,
    reference_files,
    text_of,
    with_pictures,
    write_deviating_entry,
    write_entry,
)

from alhazen.agent.tuning import golden as golden_module
from alhazen.agent.tuning import validation
from alhazen.agent.tuning.evidence import Evidence
from alhazen.agent.tuning.review import ReviewInvalid
from alhazen.agent.tuning.summary import answer_rows
from alhazen.agent.tuning.validation import Reviewer, review_candidate, spread, validate
from alhazen.cli.main import main

KEY = "sk-secret-key-123"
FAULT_NAMES = [
    "fixation-one-frame-long",
    "three-left-for-one-right",
    "keys-swapped",
    "dot-size-not-declared",
]


def evidence_for(files: dict[str, bytes]) -> dict[str, Any]:
    """The record a set of files would give: each planted fault as the one place of the
    hand-written record it changes."""
    task = files[TASK_PATH].decode()
    changes: dict[str, Any] = {}
    for frames in (31, 40):
        if f"frames: {frames}".encode() in files["configs/task.yaml"]:
            changes["fixation_frames"] = frames
    if '("left", "left", "left", "right")' in task:
        changes["counts"] = (6, 2)
    if '{"left": "j", "right": "f"}' in task:
        changes["keys"] = ("j", "f")
    return record(**changes)


@pytest.fixture()
def collected(monkeypatch):
    """``collect`` replaced: the folders it was asked to fill, in order."""
    calls: list[str] = []

    def collect(files, *, seeds, limits, images, checker, protect):
        calls.append(images.name)
        return Evidence.from_dict(with_pictures(evidence_for(files), images, 10))

    monkeypatch.setattr(validation, "collect", collect)
    return calls


def careful(text: str, turn: int) -> dict[str, Any]:
    """A reviewer that reads the request: each item drops on what the request shows."""
    held = blocks(text)
    rows = [json.loads(line) for line in held["measured rows"]]

    def differing(measure: str) -> list[dict[str, Any]]:
        return [{"row": r["row"]} for r in rows if measure in r["measure"] and r["state"] != "same"]

    levels: dict[str, Any] = {}
    frames = differing("picture durations in frames")
    if frames:
        levels["timing"] = ("partial", [{"text": "A picture is a frame long.", "cites": frames}])
    shares = differing("share of trials per condition")
    if shares:
        levels["design"] = ("partial", [{"text": "The sides are not equal.", "cites": shares}])
    summary = [json.loads(line) for line in held["evidence candidate"]]
    answers = next(line["answers"] for line in summary if "answers" in line)
    keys = {
        entry["condition"]["tilt"]: entry["pressed"][0]["keys"] for entry in answer_rows(answers)
    }
    if keys["left tilt"] != ["f"]:
        cite = {"evidence": "candidate", "at": answers["at"]}
        levels["responses"] = ("none", [{"text": "The keys are swapped.", "cites": [cite]}])
    if not any("# ASSUMED" in line for line in held[f"candidate file {TASK_PATH}"]):
        cite = {"file": "candidate", "path": TASK_PATH, "line": 18}
        levels["unstated"] = (
            "partial",
            [{"text": "The dot's size is not declared.", "cites": [cite]}],
        )
    return answer_for(text, **levels)


def reviewer(opener: ScriptedReviewer) -> Reviewer:
    return Reviewer("openai", "gpt-5", KEY, opener=opener)


@pytest.fixture()
def golden(tmp_path):
    return golden_module.load(write_entry(tmp_path / "entry"))


# ------------------------------------------------------------------ validate
def test_a_reviewer_that_finds_every_fault_passes_and_the_report_says_what_it_found(
    golden, tmp_path, collected
):
    opener = ScriptedReviewer(careful)
    found = validate(golden, tmp_path / "out", reviewer(opener))
    assert found.ok and found.failures == ()
    assert found.reference["as_expected"] and found.reference["totals"] == [100.0]
    assert found.reference["expected_total"] == 100.0
    assert set(found.reference["expected"].values()) == {"full"}
    assert [(f["name"], f["item"], f["lowered"], f["item_levels"]) for f in found.faults] == [
        ("fixation-one-frame-long", "timing", True, ["partial"]),
        ("three-left-for-one-right", "design", True, ["partial"]),
        ("keys-swapped", "responses", True, ["none"]),
        ("dot-size-not-declared", "unstated", True, ["partial"]),
    ]
    assert [f["spread"]["totals"] for f in found.faults] == [[90.0], [90.0], [85.0], [95.0]]
    assert all(f["other_items_moved"] == {} for f in found.faults)
    # The reference is reviewed against itself from one record; each fault has its own.
    assert collected == ["reference", *(f"fault-{name}" for name in FAULT_NAMES)]
    assert len(opener.requests) == 5
    out = tmp_path / "out"
    assert json.loads((out / "validation.json").read_text(encoding="utf-8")) == found.as_dict()
    for name in ("reference", *(f"fault-{name}" for name in FAULT_NAMES)):
        written = json.loads((out / name / "review-1.json").read_text(encoding="utf-8"))
        assert written["record"]["model"] == "gpt-5" and written["pairing"] == [[1, 1]]
        assert (out / name / "evidence.json").is_file()
    assert KEY not in "".join(p.read_text(encoding="utf-8") for p in out.rglob("*.json"))


def test_a_fault_the_reviewer_misses_and_an_item_that_moved_with_it_are_reported(
    golden, tmp_path, collected
):
    def lenient(text: str, turn: int) -> dict[str, Any]:
        said = careful(text, turn)
        for item in said["items"]:
            if item["id"] == "responses":  # never sees the swapped keys
                item.update(level="full", findings=[])
            if item["id"] == "code" and any(i["level"] == "partial" for i in said["items"]):
                item.update(
                    level="partial",
                    findings=[{"text": "Tests are thin.", "cites": [{"row": 0}]}],
                )
        return said

    found = validate(golden, tmp_path / "out", reviewer(ScriptedReviewer(lenient)))
    assert not found.ok
    assert found.failures == (
        "fault 'keys-swapped' did not lower 'responses' in every review: reference "
        "['full'], fault ['full']",
    )
    by_name = {f["name"]: f for f in found.faults}
    assert not by_name["keys-swapped"]["lowered"]
    assert by_name["fixation-one-frame-long"]["lowered"]
    assert by_name["fixation-one-frame-long"]["other_items_moved"] == {
        "code": {"reference": {"full": 1}, "fault": {"partial": 1}}
    }
    assert by_name["keys-swapped"]["other_items_moved"] == {}


def test_a_reference_without_full_marks_fails_the_validation(golden, tmp_path, collected):
    def harsh(text: str, turn: int) -> dict[str, Any]:
        low = ("partial", [{"text": "Tests are thin.", "cites": [{"row": 0}]}])
        return answer_for(text, code=low)

    found = validate(golden, tmp_path / "out", reviewer(ScriptedReviewer(harsh)))
    assert not found.ok and not found.reference["as_expected"]
    assert found.reference["totals"] == [97.5]
    assert found.failures[0] == (
        "the reference against itself did not get its expected levels in every review: "
        "code expected full, got ['partial']"
    )


# ------------------------------------------------------------------ a known deviation
def by_the_methods(text: str, turn: int) -> dict[str, Any]:
    """A reviewer that holds the candidate to the methods: the fixation point is 500 ms,
    30 frames, whatever the reference does. Else as ``careful``."""
    said = careful(text, turn)
    held = blocks(text)
    config = held["candidate file configs/task.yaml"]
    (line,) = [number for number, said in enumerate(config, 1) if "fixation" in said]
    frames = config[line - 1]
    level = "full" if "ms: 500" in frames else ("partial" if "frames: 31" in frames else "none")
    cite = {"file": "candidate", "path": "configs/task.yaml", "line": line}
    for item in said["items"]:
        if item["id"] == "timing":
            item.update(
                level=level,
                findings=[]
                if level == "full"
                else [{"text": "The fixation point is not 500 ms.", "cites": [cite]}],
            )
    return said


@pytest.fixture()
def deviating(tmp_path):
    return golden_module.load(write_deviating_entry(tmp_path / "deviating"))


def test_a_reference_with_a_known_deviation_is_held_to_its_declared_levels(
    deviating, tmp_path, collected
):
    found = validate(deviating, tmp_path / "out", reviewer(ScriptedReviewer(by_the_methods)))
    assert found.ok, found.failures
    own = found.reference
    assert own["as_expected"] and own["expected"]["timing"] == "partial"
    assert (own["expected_total"], own["totals"]) == (90.0, [90.0])
    assert {k for k, v in own["expected"].items() if v != "full"} == {"timing"}
    # The fault on the item the deviation touches is compared with what the reference got.
    timing = found.faults[0]
    assert (timing["name"], timing["outcome"]) == ("fixation-ten-frames-long", "lowered")
    assert (timing["reference_levels"], timing["item_levels"]) == (["partial"], ["none"])
    assert [f["outcome"] for f in found.faults] == ["lowered"] * 4


def test_full_marks_for_a_reference_with_a_known_deviation_fail_the_validation(
    deviating, tmp_path, collected
):
    # ``careful`` only reads the measured differences: the reference against itself has none.
    found = validate(deviating, tmp_path / "out", reviewer(ScriptedReviewer(careful)))
    assert not found.ok and found.reference["totals"] == [100.0]
    assert found.failures[0] == (
        "the reference against itself did not get its expected levels in every review: "
        "timing expected partial, got ['full']"
    )


def test_a_candidate_that_follows_the_methods_scores_above_the_deviating_reference(
    deviating, tmp_path, collected
):
    opener = ScriptedReviewer(by_the_methods)
    out = tmp_path / "out"
    (faithful,) = review_candidate(deviating, reference_files(), out, reviewer(opener))
    assert faithful.levels["timing"] == "full" and faithful.score.total == 100.0
    own = validate(deviating, out, reviewer(opener)).reference
    assert own["totals"] == [90.0]
    # The reviewer is told of the deviation and shown the difference, and nothing of what
    # the entry expects.
    held = blocks(text_of(opener.requests[0]["messages"][-1]))
    assert json.loads(held["deviations"][0])["id"] == "fixation-31-frames"
    assert any(
        json.loads(row)["state"] == "differs" and "picture durations" in json.loads(row)["measure"]
        for row in held["measured rows"]
    )
    everything = json.dumps(opener.requests[0])
    assert "Checked by hand" not in everything and "expected" not in held


def test_a_fault_on_an_item_the_reference_got_at_the_lowest_level_is_an_invalid_control(
    deviating, tmp_path, collected
):
    def floor(text: str, turn: int) -> dict[str, Any]:
        low = ("none", [{"text": "Nothing is as stated.", "cites": [{"row": 0}]}])
        return answer_for(text, timing=low)

    found = validate(deviating, tmp_path / "out", reviewer(ScriptedReviewer(floor)))
    timing = found.faults[0]
    assert (timing["outcome"], timing["lowered"]) == ("invalid control", False)
    assert not found.ok and found.failures[1] == (
        "fault 'fixation-ten-frames-long' is an invalid control: the reference got 'timing' "
        "at ['none'], and no level is lower"
    )


def test_repeated_reviews_are_reported_side_by_side_and_a_fault_must_drop_in_each(
    golden, tmp_path, collected
):
    seen: dict[str, int] = {}

    def wavering(text: str, turn: int) -> dict[str, Any]:
        """Its second review of anything misses the timing; its third doubts the code."""
        seen[text] = seen.get(text, 0) + 1
        said = careful(text, turn)
        for item in said["items"]:
            if item["id"] == "timing" and seen[text] == 2:
                item.update(level="full", findings=[])
            if item["id"] == "code" and seen[text] == 3:
                item.update(level="none", findings=[{"text": "No tests.", "cites": [{"row": 0}]}])
        return said

    opener = ScriptedReviewer(wavering)
    found = validate(golden, tmp_path / "out", reviewer(opener), repeat=3)
    assert len(opener.requests) == 15
    own = found.reference["spread"]
    assert own["levels"]["code"] == ["full", "full", "none"] and own["disagree"] == ["code"]
    assert own["counts"]["code"] == {"full": 2, "none": 1}
    assert own["totals"] == [100.0, 100.0, 95.0] and own["total_range"] == 5.0
    timing = found.faults[0]
    assert timing["item_levels"] == ["partial", "full", "partial"] and not timing["lowered"]
    assert timing["spread"]["disagree"] == ["code", "timing"]
    # The other three dropped in all three reviews; the reference's lost marks are said too.
    assert [f["lowered"] for f in found.faults] == [False, True, True, True]
    assert len(found.failures) == 2 and not found.ok
    assert (tmp_path / "out" / "fault-keys-swapped" / "review-3.json").is_file()


def test_an_answer_that_stays_unusable_is_a_review_that_failed_not_an_error(
    golden, tmp_path, collected
):
    def careless(text: str, turn: int) -> Any:
        if "frames: 31" in "\n".join(blocks(text)["candidate file configs/task.yaml"]):
            return answer_for(text, timing=("partial", []))
        return careful(text, turn)

    found = validate(golden, tmp_path / "out", reviewer(ScriptedReviewer(careless)))
    timing = found.faults[0]
    assert timing["item_levels"] == ["invalid"] and not timing["lowered"]
    assert timing["spread"]["totals"] == [None]
    assert [f["lowered"] for f in found.faults[1:]] == [True, True, True]
    written = tmp_path / "out" / "fault-fixation-one-frame-long" / "review-1.json"
    assert json.loads(written.read_text(encoding="utf-8")) == {
        "invalid": ["item 'timing': a level below full needs a finding with a citation that exists"]
    }


def test_a_fault_whose_item_was_not_assessed_did_not_lower_it():
    from alhazen.agent.tuning import rubric
    from alhazen.agent.tuning.review import Review

    def made(**levels: Any) -> Review:
        full: dict[str, str | None] = {item.id: "full" for item in rubric.ITEMS}
        full.update(levels)
        return Review(full, {}, {}, rubric.score(full), [[1, 1]], (), {})

    found = validation.judge([made()], {"blind": ("timing", [made(timing=None)])})
    assert not found.ok and found.faults[0]["item_levels"] == ["not assessed"]
    assert spread([made(), made(code="partial")])["total_range"] == 2.5
    assert validation.judge([made()], {"seen": ("timing", [made(timing="none")])}).ok


# ------------------------------------------------------------------ stopping and resuming
class Stopped(Exception):
    pass


def test_a_stopped_validation_resumes_without_repeating_a_finished_call(
    golden, tmp_path, collected
):
    count = {"calls": 0}

    def stops_at_the_fourth(text: str, turn: int) -> dict[str, Any]:
        count["calls"] += 1
        if count["calls"] == 4:
            raise Stopped
        return careful(text, turn)

    out = tmp_path / "out"
    with pytest.raises(Stopped):
        validate(golden, out, reviewer(ScriptedReviewer(stops_at_the_fourth)), repeat=2)
    assert len(list((out / "calls").glob("*.json"))) == 3
    assert collected == ["reference", "fault-fixation-one-frame-long"]

    opener = ScriptedReviewer(careful)
    found = validate(golden, out, reviewer(opener), repeat=2)
    assert found.ok
    # Ten reviews in all; three were answered before the stop, and no record is made twice.
    assert len(opener.requests) == 7
    assert collected == [
        "reference",
        "fault-fixation-one-frame-long",
        *(f"fault-{name}" for name in FAULT_NAMES[1:]),
    ]

    def never(text: str, turn: int) -> Any:
        raise AssertionError("a finished call was made again")

    again = validate(golden, out, reviewer(ScriptedReviewer(never)), repeat=2)
    assert again.as_dict() == found.as_dict() and len(collected) == 5
    assert not list(out.rglob("*.partial"))


def test_evidence_is_collected_again_when_the_files_or_the_seeds_change(
    golden, tmp_path, collected
):
    settings = validation.Settings()
    folder = tmp_path / "out" / "candidate"
    first = validation.kept_evidence(golden.files, folder, settings)
    assert validation.kept_evidence(golden.files, folder, settings).as_dict() == first.as_dict()
    assert collected == ["candidate"]
    validation.kept_evidence({**golden.files, "notes.md": b"x"}, folder, settings)
    validation.kept_evidence(
        {**golden.files, "notes.md": b"x"}, folder, validation.Settings(seeds=(2,))
    )
    assert collected == ["candidate"] * 3


def test_another_gateway_is_asked_again(golden, tmp_path, collected):
    opener = ScriptedReviewer(careful)
    out = tmp_path / "out"
    review_candidate(golden, golden.files, out, reviewer(opener))
    review_candidate(golden, golden.files, out, reviewer(opener))
    assert len(opener.requests) == 1
    other = Reviewer("openai", "gpt-5", KEY, base_url="https://gateway.test/openai", opener=opener)
    review_candidate(golden, golden.files, out, other)
    assert len(opener.requests) == 2


def test_evidence_made_without_a_sandbox_is_not_kept_as_the_files_evidence(
    golden, tmp_path, monkeypatch
):
    calls = []

    def collect(files, **options):
        calls.append(1)
        return Evidence(not_produced=[{"part": "sessions", "why": "no sandbox"}])

    monkeypatch.setattr(validation, "collect", collect)
    for _ in range(2):
        validation.kept_evidence(golden.files, tmp_path / "out", validation.Settings())
    assert len(calls) == 2

    # Nor is a record without its pictures: the host may have a window next time.
    def no_window(files, **options):
        calls.append(1)
        return Evidence(
            isolation="bubblewrap", not_produced=[{"part": "pictures", "why": "no Xvfb"}]
        )

    monkeypatch.setattr(validation, "collect", no_window)
    for _ in range(2):
        validation.kept_evidence(golden.files, tmp_path / "other", validation.Settings())
    assert len(calls) == 4

    # A record kept for other files does not stay marked as theirs once it is replaced.
    monkeypatch.setattr(validation, "collect", lambda files, **options: Evidence(isolation="x"))
    validation.kept_evidence(golden.files, tmp_path / "other", validation.Settings())
    assert (tmp_path / "other" / "source.json").is_file()
    monkeypatch.setattr(validation, "collect", no_window)
    validation.kept_evidence({"run.py": b""}, tmp_path / "other", validation.Settings())
    assert not (tmp_path / "other" / "source.json").exists()


# ------------------------------------------------------------------ review_candidate
def test_a_candidate_is_reviewed_against_the_entry_and_the_reviews_are_written(
    golden, tmp_path, collected
):
    candidate = golden_module.apply_fault(golden.files, golden.fault("keys-swapped"))
    opener = ScriptedReviewer(careful)
    out = tmp_path / "out"
    first, second = review_candidate(golden, candidate, out, reviewer(opener), repeat=2)
    assert first.levels["responses"] == "none" and first.score.total == 85.0
    assert second.as_dict() == first.as_dict() and len(opener.requests) == 2
    assert collected == ["reference", "candidate"]
    assert first.record["sha256"]["reference_files"] == golden.sha256
    written = json.loads((out / "candidate" / "review-2.json").read_text(encoding="utf-8"))
    assert written == first.as_dict()

    wrong = ScriptedReviewer(lambda text, turn: "not JSON")
    with pytest.raises(ReviewInvalid, match="not one JSON object"):
        review_candidate(golden, candidate, tmp_path / "other", reviewer(wrong))
    assert len(wrong.requests) == 2


# ------------------------------------------------------------------ the command line
@pytest.fixture()
def shell(monkeypatch, collected):
    """``alhazen tune`` with a key in the environment and the provider answered here."""
    opener = ScriptedReviewer(careful)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.delenv("ALHAZEN_AGENT_BASE_URL", raising=False)
    monkeypatch.setattr("urllib.request.urlopen", opener)
    return opener


def model(*arguments: str) -> list[str]:
    return [*arguments, "--provider", "openai", "--model", "gpt-5"]


def test_validate_prints_the_report_and_exits_0_when_every_expectation_holds(
    tmp_path, shell, capsys
):
    entry, out = write_entry(tmp_path / "entry"), tmp_path / "out"
    assert main(model("tune", "validate", str(entry), "--out", str(out), "--repeat", "2")) == 0
    said = capsys.readouterr()
    assert (
        "reference against itself: as expected; expected total 100 of 100, totals [100.0, 100.0]"
    ) in said.out
    assert "    timing: expected full, got ['full', 'full']" in said.out
    assert (
        "fault keys-swapped: responses lowered (reference ['full', 'full'], fault "
        "['none', 'none']); other items moved: none; "
        "totals [85.0, 85.0]"
    ) in said.out
    assert "FAILED" not in said.err and KEY not in said.out + said.err
    assert len(shell.requests) == 10 and (out / "validation.json").is_file()


def test_validate_exits_1_and_says_which_expectation_failed(tmp_path, shell, capsys):
    shell.decide = lambda text, turn: answer_for(text)  # full marks for everything
    entry = write_entry(tmp_path / "entry")
    assert main(model("tune", "validate", str(entry), "--out", str(tmp_path / "out"))) == 1
    said = capsys.readouterr()
    assert (
        "fault fixation-one-frame-long: timing NOT LOWERED (reference ['full'], fault ['full'])"
    ) in said.out
    assert said.err.count("FAILED: fault ") == 4


def test_review_prints_each_item_and_writes_the_reviews(tmp_path, shell, collected, capsys):
    entry = write_entry(tmp_path / "entry")
    candidate = tmp_path / "candidate"
    golden = golden_module.load(entry)
    for path, body in golden_module.apply_fault(golden.files, golden.fault("keys-swapped")).items():
        (candidate / path).parent.mkdir(parents=True, exist_ok=True)
        (candidate / path).write_bytes(body)
    out = tmp_path / "out"
    assert main(model("tune", "review", str(entry), str(candidate), "--out", str(out))) == 0
    said = capsys.readouterr().out
    assert "review 1: total 85 of 100" in said
    assert said.startswith("request: ") and " characters, about " in said.split("\n")[0]
    assert "    left out of it: " in said.split("\n")[1]
    assert "    Responses and feedback: none\n        - The keys are swapped." in said
    assert "    Runs a full session: full" in said
    assert (out / "candidate" / "review-1.json").is_file()

    # An output folder inside the candidate's is not read as part of the candidate.
    inside = candidate / "reviews"
    for _ in range(2):
        assert main(model("tune", "review", str(entry), str(candidate), "--out", str(inside))) == 0
    # Once for the first folder and once for this one: the second run read it back.
    assert collected.count("candidate") == 2
    assert "review 1: total 85" in capsys.readouterr().out

    shell.decide = lambda text, turn: "I cannot say."
    other = tmp_path / "other"
    assert main(model("tune", "review", str(entry), str(candidate), "--out", str(other))) == 1
    assert "could not be used after one more request" in capsys.readouterr().err


def test_an_entry_that_cannot_be_used_and_a_missing_key_stop_before_anything_runs(
    tmp_path, shell, capsys, monkeypatch
):
    entry = write_entry(tmp_path / "entry", title="")
    assert main(model("tune", "validate", str(entry), "--out", str(tmp_path / "out"))) == 2
    assert "  - title is missing or empty" in capsys.readouterr().err
    entry = write_entry(tmp_path / "good")
    monkeypatch.delenv("OPENAI_API_KEY")
    assert main(model("tune", "validate", str(entry), "--out", str(tmp_path / "out"))) == 2
    assert "no API key: set OPENAI_API_KEY in the environment" in capsys.readouterr().err
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    arguments = model("tune", "validate", str(entry), "--out", str(tmp_path / "out"))
    assert main([*arguments, "--repeat", "0"]) == 2
    assert shell.requests == [] and not (tmp_path / "out").exists()


def test_the_entry_and_the_output_are_hidden_from_the_code_that_runs(tmp_path, shell, monkeypatch):
    seen: list[tuple[Path, ...]] = []
    real = validation.collect

    def collect(files, *, protect, **options):
        seen.append(tuple(Path(p) for p in protect))
        return real(files, protect=protect, **options)

    monkeypatch.setattr(validation, "collect", collect)
    entry, out = write_entry(tmp_path / "entry"), tmp_path / "out"
    assert main(model("tune", "validate", str(entry), "--out", str(out))) == 0
    assert seen and all({entry, out} <= set(protect) for protect in seen)
