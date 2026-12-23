"""Draft parsing and output stops: provider responses are stubbed, no external calls."""

from __future__ import annotations

import json

import pytest
from tests.unit.agent_support import ME, Bench, Shelf, experiment

from alhazen.agent import drafts, providers
from alhazen.agent.checks import parse_change, parse_draft
from alhazen.agent.providers import Reply
from alhazen.platform_client.errors import BundleError, InvalidRequest

DRAFT = {
    "summary": "One compact experiment",
    "files": {
        "run.py": "TASKS = {}\nPARAMETERS = {}\n",
        "pyproject.toml": '[project]\nname = "compact"\nversion = "0.1.0"\n',
    },
}


@pytest.mark.parametrize(
    "wrap",
    [
        lambda s: s + "\nThe experiment is ready.",
        lambda s: "Here it is:\n```json\n" + s + "\n```\nDone.",
        lambda s: "```\n" + s + "\n```",
        lambda s: "Notes before:\n" + s + "\nNotes after.",
    ],
)
def test_draft_accepts_first_complete_object_with_surrounding_prose(wrap):
    summary, files = parse_draft(wrap(json.dumps(DRAFT)))
    assert summary == "One compact experiment"
    assert files["run.py"].startswith(b"TASKS")


def test_change_accepts_fence_and_trailing_prose_without_relaxing_path_checks():
    base = experiment()
    answer = {"summary": "Shorter task", "files": {"README.md": "# Changed\n"}, "delete": []}
    summary, changed = parse_change("Before\n```json\n" + json.dumps(answer) + "\n```\nAfter", base)
    assert summary == "Shorter task" and changed["README.md"] == b"# Changed\n"
    answer["files"]["../escape.py"] = "bad"
    with pytest.raises((InvalidRequest, BundleError)):
        parse_change(json.dumps(answer) + "\nAfter", base)


def test_partial_outer_object_is_not_rescued_as_a_nested_object():
    with pytest.raises(InvalidRequest):
        parse_draft('{"summary":"unfinished","files":{"files":{"run.py":"x","pyproject.toml":"x"}}')


@pytest.fixture()
def assistant():
    service = Shelf()
    service.add("lab", "dots", experiment())
    return Bench(service, key="stub-key"), service


NEW = ("configs/task.yaml", "src/dots/task.py", "tests/test_task.py")


def _plan(kind: str, *paths: str) -> str:
    paths = paths or (NEW if kind == "new" else ("README.md",))
    return json.dumps({"summary": "Plan", "files": [{"path": p, "purpose": "x"} for p in paths]})


@pytest.mark.parametrize("kind", ["new", "fork"])
@pytest.mark.parametrize("stop", ["max_tokens", "length", "MAX_TOKENS"])
@pytest.mark.parametrize("valid_json", [False, True])
def test_output_limit_stop_is_plain_error_and_saves_no_partial_copy(
    assistant, monkeypatch, kind, stop, valid_json
):
    """A cut-off answer is never parsed: not the plan, and not a lone file."""
    ai, service = assistant
    path = "src/dots/task.py" if kind == "new" else "README.md"
    body = json.dumps({"files": {path: "x = 1\n"}}) if valid_json else '{"files":{"a":"unfin'
    plan = _plan(kind, path) if kind == "fork" else _plan(kind)
    if kind == "new":  # the three files are cut off together, then two, then one alone
        steps = [plan, body, body, body]
        stops = ["stop", stop, stop, stop]
    else:
        steps, stops = [plan, body], ["stop", stop]
    answers = iter([Reply(s, "gpt-5", stop=st) for s, st in zip(steps, stops, strict=True)])
    monkeypatch.setattr(providers, "complete", lambda *args, **kw: next(answers))
    before = service.forks(ME)
    with pytest.raises(InvalidRequest, match="cut off at the model's output limit"):
        if kind == "new":
            ai.new_experiment(ME, "Dots", "One short task")
        else:
            ai.fork_experiment(ME, "lab", "dots", "Change it")
    assert service.forks(ME) == before
    monkeypatch.setattr(
        providers, "complete", lambda *args, **kw: Reply(_plan(kind), "gpt-5", stop=stop)
    )
    with pytest.raises(InvalidRequest, match="The plan was cut off"):
        ai.new_experiment(ME, "Dots", "x") if kind == "new" else ai.fork_experiment(
            ME, "lab", "dots", "x"
        )
    assert service.forks(ME) == before


@pytest.mark.parametrize("kind", ["new", "fork"])
def test_request_budgets_come_from_the_model_and_the_draft_limits(assistant, monkeypatch, kind):
    ai, _ = assistant
    monkeypatch.setattr(providers, "max_output_tokens", lambda provider, model: 12_000)
    seen = []
    paths = NEW if kind == "new" else ("README.md",)
    files = dict.fromkeys(paths, "# New\n")
    if kind == "new":  # the names the starter's run.py and __init__.py import
        files["src/dots/task.py"] = (
            "class DotsTask:\n    pass\n\n\nclass DotsTaskParams:\n    pass\n"
        )
    answers = iter([_plan(kind), json.dumps({"files": files})])

    def complete(*args, **kw):
        seen.append(kw)
        return Reply(next(answers), "gpt-5", stop="stop")

    monkeypatch.setattr(providers, "complete", complete)
    if kind == "new":
        ai.new_experiment(ME, "Dots", "One short task")
    else:
        ai.fork_experiment(ME, "lab", "dots", "Change it")
    assert [s["max_tokens"] for s in seen] == [min(drafts.MANIFEST_OUTPUT_TOKENS, 12_000), 12_000]
    assert all(0 < s["timeout"] <= 600 for s in seen)
