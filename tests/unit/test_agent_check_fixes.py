"""Checks that used to give a wrong answer (alhazen.agent.sessions, drafts, providers).
Every fixture is invented; providers are scripted and nothing reaches a network."""

from __future__ import annotations

from typing import Any

import pytest
from tests.unit.agent_support import ME, Bench, Shelf, _Response, experiment
from tests.unit.test_agent_review import (
    GOOD_TASK,
    REQUIRED,
    TASK,
    TITLE,
    Clock,
    FakeChecker,
    Provider,
    failing,
    passing,
    plan,
    repair,
    write,
)

from alhazen.agent import drafts, providers, sessions
from alhazen.agent.attachments import Attachment
from alhazen.agent.isolated import Report, Step
from alhazen.platform_client.errors import InvalidRequest


def expectation(**condition: Any) -> sessions.Expectation:
    found = sessions.parse(
        {
            "condition_column": "contrast",
            "conditions": [{"value": 0.5, "trials": 2, **condition}],
        }
    )
    assert found is not None
    return found


def compared(expected: sessions.Expectation, rows: list[dict[str, Any]]) -> sessions.Result:
    return sessions.compare(
        expected, rows, "trials file", finished=True, timed_out=False, seconds=1.0, limit=60.0
    )


# ---------------------------------------------------------------- sessions nobody answers in
def test_a_session_without_responses_needs_no_response_column():
    rows = [{"contrast": "0.5", "completed": "true"}, {"contrast": "0.5", "completed": "true"}]
    result = compared(expectation(), rows)
    assert result.ok and result.status == "completed", result.mismatches
    # Not a failure, but said where a person reads it: the result, its line and the report.
    note = (
        "the trial records have no response_key column: the plan names it but states no "
        "expected response, so responses were not recorded and not checked"
    )
    assert result.notes == (note,)
    assert result.as_dict()["notes"] == [note]
    assert result.line().endswith(". Note: " + note)


def test_a_recorded_response_column_leaves_no_note():
    rows = [{"contrast": "0.5", "completed": "true", "response_key": "left"}] * 2
    result = compared(expectation(), rows)
    assert result.ok and result.notes == () and "Note" not in result.line()


def test_a_stated_response_still_needs_its_column():
    rows = [{"contrast": "0.5", "completed": "true"}, {"contrast": "0.5", "completed": "true"}]
    result = compared(expectation(response="left"), rows)
    assert not result.ok
    assert "the trial records have no response_key column" in result.mismatches


# ---------------------------------------------------------------- the review of a draft
@pytest.fixture()
def bench(monkeypatch):
    shelf = Shelf()
    clock = Clock()

    def make(checker: Any = None) -> Bench:
        return Bench(shelf, clock=clock, checker=checker, checker_reason="no sandbox")

    def use(*steps: Any) -> Provider:
        fake = Provider(*steps)
        monkeypatch.setattr(providers, "complete", fake)
        return fake

    return make, shelf, use, clock


def new_test_fails() -> Report:
    step = Step("tests (pytest)", False, 1.0, 1, False, "1 failed", failed_tests=("t::new",))
    return Report(True, "fake", steps=[step])


def test_an_inherited_static_problem_does_not_excuse_a_change_from_its_tests(bench):
    make, shelf, use, _ = bench
    shelf.add("lab", "old", experiment(**{"src/dots/legacy.py": b"def broken(:\n"}))
    checker = FakeChecker(passing(), new_test_fails(), passing())
    fake = use(plan("README.md"), write({}), repair({"README.md": "# Fixed\n"}))
    made = make(checker).fork_experiment(ME, "lab", "old", "Say what changed")
    # The base as it was, the change, and the change again after its repair: all were run.
    assert len(checker.runs) == 3 and "src/dots/legacy.py" in checker.runs[0]["files"]
    assert "t::new" in fake.calls[-1]["text"] and made["checks"]["repairs"] == 1
    assert any("legacy.py" in line for line in made["checks"]["inherited"])


def test_a_repair_that_cannot_be_run_again_is_not_returned(bench):
    make, shelf, use, clock = bench
    checker = FakeChecker(failing("tests (pytest)", "E   assert 1 == 2\n1 failed"))

    def late_repair(call):
        clock.t += drafts.DEADLINE_SECONDS - drafts.MIN_REQUEST_SECONDS - 30
        return repair({"tests/test_task.py": "def test_x():\n    assert True\n"})(call)

    use(plan(*REQUIRED), write({TASK: GOOD_TASK}), late_repair)
    with pytest.raises(drafts.DraftStopped) as stopped:
        make(checker).new_experiment(ME, TITLE, "demo")
    message = str(stopped.value)
    assert "could not be rechecked" in message and "tests (pytest) failed" in message
    assert "No experiment was saved" in message
    assert len(checker.runs) == 1 and shelf.forks() == {}


def test_a_problem_inside_an_attached_python_original_is_not_the_draft_s(bench):
    make, shelf, use, _ = bench
    original = Attachment("old_analysis.py", b"def broken(:\n", "text/x-python")
    fake = use(plan(*REQUIRED), write({TASK: GOOD_TASK}))
    made = make().new_experiment(ME, TITLE, "demo", files=[original])
    assert len(fake.calls) == 2 and made["checks"]["repairs"] == 0
    kept = [p for p in made["files"] if p.startswith("stimuli/attachments/")]
    assert len(kept) == 1 and made["files"][kept[0]] == b"def broken(:\n"


# ---------------------------------------------------------------- Google model ids
@pytest.mark.parametrize("model", ["gemini-2.5-pro", "models/gemini-2.5-pro"])
def test_a_google_model_is_the_same_by_name_or_by_resource_name(model):
    seen = []

    def opener(request, timeout):
        seen.append(request.full_url)
        return _Response({"candidates": [{"content": {"parts": [{"text": "yes"}]}}]})

    providers.complete(
        "google",
        "key",
        model,
        "sys",
        [providers.Message("user", "hello")],
        max_tokens=30,
        opener=opener,
    )
    assert seen[0].split("?")[0].endswith("/models/gemini-2.5-pro:generateContent")
    assert providers.supports_images("google", model)
    assert providers.max_output_tokens("google", model) == providers.max_output_tokens(
        "google", "gemini-2.5-pro"
    )


# ---------------------------------------------------------------- a methods section
def test_a_forty_thousand_character_description_fits_the_whole_draft_limits(bench):
    make, shelf, use, _ = bench
    methods = ("Observers reported the tilt of a grating. " * 1_000)[:40_000].rstrip()
    methods = methods + "." * (40_000 - len(methods))
    assert len(methods) == 40_000
    fake = use(plan(*REQUIRED), write({}), repair({TASK: GOOD_TASK}))
    made = make().new_experiment(ME, TITLE, methods)
    # The plan, one batch and one repair: each carried the description whole, never cut.
    assert len(fake.calls) == 3 and all(methods in call["text"] for call in fake.calls)
    assert made["checks"]["repairs"] == 1
    generation = made["generation"]
    limits = generation["limits"]
    assert limits["requests"] == 32 and limits["inputTokens"] == 2_000_000
    assert generation["requests"] == 3 <= limits["requests"]
    # What the draft reserved before each request (an upper bound: a token per byte of the
    # prompts, the guide and the request) stays far inside the whole-draft input limit.
    reserved = sum(drafts.input_bound(call["system"], call["text"], 0) for call in fake.calls)
    assert 3 * 40_000 < reserved < limits["inputTokens"] // 4, reserved
    with pytest.raises(InvalidRequest, match="40,001 characters long; at most 40,000"):
        make().new_experiment(ME, TITLE, methods + "x")
    assert len(fake.calls) == 3


def test_problems_in_attached_originals_do_not_crowd_out_the_draft_s_own():
    from alhazen.agent import contracts

    files: dict[str, bytes] = {
        f"attached/original_{n:02d}.py": b"def broken(:\n" for n in range(45)
    }
    files["src/dots/task.py"] = b"def also_broken(:\n"
    skipped = [p for p in files if p.startswith("attached/")]
    assert len(contracts.check(files)) == contracts.MAX_PROBLEMS
    found = contracts.check(files, skip=skipped)
    assert [p.path for p in found] == ["src/dots/task.py"]
