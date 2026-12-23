"""Bounded multi-request drafts (alhazen.agent.drafts through ``build()``): the starter,
the plan, batches, cut-off retries, whole-draft limits and all-or-nothing results.
Providers are stubbed; nothing leaves."""

from __future__ import annotations

import io
import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from tests.unit.agent_support import KEY, ME, Bench, Shelf, experiment

from alhazen._scaffold import scaffold
from alhazen.agent import drafts, providers
from alhazen.agent.attachments import Attachment
from alhazen.agent.providers import ProviderError, Reply
from alhazen.platform_client.errors import InvalidRequest

TITLE = "Blink demo"
PKG = "blink_demo"
TASK = f"src/{PKG}/task.py"
REQUIRED = ("configs/task.yaml", TASK, "tests/test_task.py")  # every new plan replaces these


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Provider:
    """providers.complete stand-in: answers from a script of callables, records every call."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, provider_id, key, model, system, messages, *, max_tokens, timeout, opener):
        call = {
            "system": system,
            "text": messages[-1].text,
            "images": messages[-1].images,
            "max_tokens": max_tokens,
            "timeout": timeout,
            "key": key,
        }
        self.calls.append(call)
        step = self.steps.pop(0) if self.steps else write_asked
        out = step(call)
        if isinstance(out, Exception):
            raise out
        return out


def reply(body: Any, stop: str = "stop", out: int = 0) -> Reply:
    text = body if isinstance(body, str) else json.dumps(body)
    return Reply(text, "gpt-5", stop, input_tokens=100, output_tokens=out or 50)


def asked(call: dict[str, Any]) -> list[str]:
    found = re.search(r"Write now, each in full: (.+?)\. Answer", call["text"])
    assert found, "not a batch request"
    return found.group(1).split(", ")


def body_for(path: str) -> str:
    if path.endswith("/task.py") and path.startswith("src/"):
        # The starter's run.py and __init__.py import these names from the task module.
        cls = drafts.starter(path.split("/")[1].replace("_", " ")).task_class
        return f"# {path}\nclass {cls}:\n    pass\n\n\nclass {cls}Params:\n    pass\n"
    if path.endswith(".py"):
        return f"# {path}\nVALUE = {path!r}\n"
    if path.endswith(".json"):
        return json.dumps({"path": path})
    return f"{path}: written\n"


def write_asked(call: dict[str, Any]) -> Reply:
    return reply({"files": {p: body_for(p) for p in asked(call)}})


def plan(*paths: str, delete: list[str] | None = None, summary: str = "A plan."):
    body: dict[str, Any] = {
        "summary": summary,
        "files": [{"path": p, "purpose": f"holds {p}", "lines": 120} for p in paths],
    }
    if delete is not None:
        body["delete"] = delete
    return lambda call: reply(body)


NEW_FILES = (
    TASK,
    f"src/{PKG}/stimuli.py",
    "configs/task.yaml",
    "configs/task-demo.yaml",
    "instructions.md",
    "docs/experiment.json",
    "tests/test_task.py",
)


@pytest.fixture()
def env(monkeypatch):
    service = Shelf()
    service.add("lab", "dots", experiment())
    clock = Clock()
    saved: list[str] = []
    ai = Bench(service, clock=clock, saved=saved)

    def use(*steps: Any) -> Provider:
        fake = Provider(*steps)
        monkeypatch.setattr(providers, "complete", fake)
        return fake

    return ai, service, use, clock, saved


def starter_files(tmp_path: Path) -> dict[str, bytes]:
    root = scaffold(PKG, tmp_path / "ref")
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def saved_files(service: Shelf, made_id: str) -> dict[str, bytes]:
    return service.files(made_id)


# ---------------------------------------------------------------- New
def test_new_is_planned_then_written_in_batches_on_the_real_starter(env, tmp_path):
    ai, service, use, _, saved = env
    fake = use(plan(*NEW_FILES))
    made = ai.new_experiment(ME, TITLE, "An attentional blink demo")
    files = saved_files(service, made["id"])
    # The starter's fixed files are alhazen new's, byte for byte; nothing the model wrote.
    reference = starter_files(tmp_path)
    for path in (
        "pyproject.toml",
        "run.py",
        ".gitignore",
        "configs/rig-lab.yaml",
        "configs/rig-mac.yaml",
        f"src/{PKG}/__init__.py",
        "README.md",
    ):
        assert files[path] == reference[path], path
    for path in NEW_FILES:
        assert files[path] == body_for(path).encode(), path
    assert not any(p.startswith(("scripts/", ".github/")) for p in files)
    # One plan request, then batches of at most three files, fewer files than requests.
    batches = [asked(c) for c in fake.calls[1:]]
    assert len(fake.calls) == 4 and [len(b) for b in batches] == [3, 3, 1]
    # Parameter files and modules first, the task last of the modules, docs later.
    order = [p for b in batches for p in b]
    assert (
        order.index("configs/task.yaml") < order.index(TASK) < order.index("docs/experiment.json")
    )
    assert saved == ["new"]
    generation = made["generation"]
    assert generation["requests"] == 4 and generation["batches"] == 3 and generation["cutoffs"] == 0
    assert made["usage"] == {"input": 400, "output": 200} == generation["usage"]
    assert generation["starter"]["package"] == PKG and "run.py" in generation["starter"]["files"]
    assert [a["outcome"] for a in generation["attempts"]] == ["planned"] + ["written"] * 3
    assert made["model"] == "gpt-5" and made["stop"] == "stop"


def test_every_batch_carries_the_plan_the_names_and_what_is_written(env):
    ai, _, use, _, _ = env
    fake = use(plan(*NEW_FILES))
    ai.new_experiment(ME, TITLE, "An attentional blink demo")
    first, second, third = fake.calls[1:]
    for call in (first, second, third):
        text = call["text"]
        assert "An attentional blink demo" in text
        assert f"`{PKG}`" in text and "BlinkDemoTaskParams" in text and "--task blink-demo" in text
        assert all(f"- {p} [" in text for p in NEW_FILES)  # the whole plan, with states
        assert "=== run.py ===" in text and f"=== src/{PKG}/__init__.py ===" in text
    for path in asked(first):
        assert f"- {path} [written]" in second["text"]
        assert f"=== {path} ===\n{body_for(path)}" in second["text"]  # imports can agree
    assert f"- {asked(third)[0]} [WRITE NOW]" in third["text"]
    # The starter text a batch replaces comes with it.
    task_call = next(c for c in fake.calls[1:] if TASK in asked(c))
    assert f"Current text of {TASK}" in task_call["text"]
    assert "plan" in fake.calls[0]["system"] and "starter" in fake.calls[0]["system"]
    assert "WRITE" not in fake.calls[0]["text"]


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "run.py",
        ".gitignore",
        "configs/rig-lab.yaml",
        "configs/rig-booth.yaml",
        f"src/{PKG}/__init__.py",
        "scripts/ci_local.py",
        ".github/workflows/ci.yml",
        "uv.lock",
        "notebooks/analysis.ipynb",
        "docs/preview.png",
        "../escape.py",
        "/abs.py",
        f"src/{PKG}/sub/deep.py",
        "stimuli/attachments/01-x.png",
    ],
)
def test_new_never_lets_the_model_write_boilerplate_or_unsafe_paths(env, path):
    """The plan is asked for once more with the reason; the same plan again ends the draft."""
    ai, service, use, _, saved = env
    fake = use(plan(*REQUIRED, path), plan(*REQUIRED, path))
    with pytest.raises(InvalidRequest, match="No experiment was saved"):
        ai.new_experiment(ME, TITLE, "demo")
    assert len(fake.calls) == 2 and "previous plan was not accepted" in fake.calls[1]["text"]
    assert saved == [] and service.forks(ME) == {}


def test_a_cut_off_plan_is_asked_again_with_more_room(env):
    ai, service, use, _, saved = env
    cut = lambda c: reply({"files": [{"path": TASK}]}, stop="max_tokens")  # noqa: E731
    fake = use(cut, plan(*REQUIRED))
    made = ai.new_experiment(ME, TITLE, "demo")
    assert "previous plan was cut off" in fake.calls[1]["text"]
    assert fake.calls[1]["max_tokens"] > fake.calls[0]["max_tokens"]
    assert saved == ["new"] and made["id"] in service.forks(ME)


def test_a_corrected_plan_is_used_after_one_rejected_plan(env):
    ai, service, use, _, saved = env
    fake = use(plan(*REQUIRED, "instructions-demo.md"), plan(*REQUIRED, "instructions.md"))
    made = ai.new_experiment(ME, TITLE, "demo")
    assert "'instructions-demo.md', which it may not" in fake.calls[1]["text"]
    assert saved == ["new"] and made["id"] in service.forks(ME)


@pytest.mark.parametrize(
    "answer,why",
    [
        (lambda c: reply({"summary": "x"}), "no list of files"),
        (lambda c: reply("I would rather not"), "JSON object"),
        (
            lambda c: reply({"files": [{"path": TASK}, {"path": "configs/task.yaml"}]}),
            "does not write the experiment's own tests/test_task.py",
        ),
        (lambda c: reply({"files": [{"path": TASK}], "delete": ["README.md"]}), "deletes nothing"),
        (lambda c: reply({"files": [{"path": TASK}, {"path": TASK}]}), "twice"),
        (lambda c: reply({"files": [{"path": TASK}]}, stop="refusal"), "declined"),
        (lambda c: reply({"files": [{"path": TASK}]}, stop="length"), "plan was cut off"),
    ],
)
def test_a_bad_plan_ends_the_draft_before_any_file_is_asked(env, answer, why):
    ai, service, use, _, saved = env
    fake = use(answer, answer)
    with pytest.raises(InvalidRequest, match=why):
        ai.new_experiment(ME, TITLE, "demo")
    # Asked once more with the reason; a refusal ends it at once.
    # (A cut-off plan is asked again once too, with more room.)
    assert len(fake.calls) == (1 if why == "declined" else 2)
    assert saved == [] and service.forks(ME) == {}


def test_the_plan_is_bounded(env, monkeypatch):
    ai, _, use, _, saved = env
    monkeypatch.setattr(drafts, "MAX_MANIFEST_FILES", 4)
    big = plan(*REQUIRED, *(f"docs/d{i}.md" for i in range(4)))
    use(big, big)
    with pytest.raises(InvalidRequest, match="at most 4"):
        ai.new_experiment(ME, TITLE, "demo")
    huge = plan(*REQUIRED, *(f"docs/d{i}.md" for i in range(60)))
    use(huge, huge)
    monkeypatch.setattr(drafts, "MAX_MANIFEST_FILES", 100)
    with pytest.raises(InvalidRequest, match="more than 60 files"):
        ai.new_experiment(ME, TITLE, "demo")
    assert saved == []


@pytest.mark.parametrize(
    "batch_answer,why",
    [
        (
            lambda c: reply({"files": {**dict.fromkeys(asked(c), "x"), "run.py": "x"}}),
            "not asked for",
        ),
        (lambda c: reply({"files": dict.fromkeys(asked(c)[1:], "x")}), "missing"),
        (lambda c: reply({"files": dict.fromkeys(asked(c), 3)}), "not a text file"),
        (
            lambda c: reply({"files": dict.fromkeys(asked(c), "x")}, stop="content_filter"),
            "declined",
        ),
        (lambda c: reply('```json\n{"files": {"a'), "JSON object"),
    ],
)
def test_a_bad_batch_is_asked_again_once_then_nothing_is_saved(env, batch_answer, why):
    """A bad answer is never rescued: it is asked for once more, with the reason; a second
    bad answer ends the draft. A refusal ends it at once."""
    ai, service, use, _, saved = env
    fake = use(plan(*NEW_FILES), write_asked, batch_answer, batch_answer)
    with pytest.raises(InvalidRequest, match=why):
        ai.new_experiment(ME, TITLE, "demo")
    if why == "declined":
        assert len(fake.calls) == 3
    else:
        assert len(fake.calls) == 4
        assert "previous answer for these files was not accepted" in fake.calls[3]["text"]
        assert asked(fake.calls[3]) == asked(fake.calls[2])
    assert saved == [] and service.forks(ME) == {}


def test_a_corrected_batch_is_used_after_one_bad_answer(env):
    ai, service, use, _, saved = env
    bad = lambda c: reply('{"files": {"a')  # noqa: E731
    fake = use(plan(*NEW_FILES), write_asked, bad)
    made = ai.new_experiment(ME, TITLE, "demo")
    assert saved == ["new"] and made["id"] in service.forks(ME)
    outcomes = [a["outcome"] for a in made["generation"]["attempts"]]
    assert "not accepted" in outcomes and outcomes.count("written") == len(fake.calls) - 2


def test_an_invalid_python_file_is_asked_again_with_the_line(env):
    ai, _, use, _, _ = env
    broken = lambda c: reply({"files": dict.fromkeys(asked(c), "def broken(:\n")})  # noqa: E731
    fake = use(plan(*NEW_FILES), broken)
    ai.new_experiment(ME, TITLE, "demo")
    assert "not valid Python (line 1" in fake.calls[2]["text"]


def test_a_cut_off_batch_is_asked_again_smaller(env):
    ai, _, use, _, _ = env

    def cut(call):  # complete JSON, but cut off: never parsed
        return reply({"files": {p: body_for(p) for p in asked(call)}}, stop="length")

    fake = use(plan(*NEW_FILES), cut, cut)
    made = ai.new_experiment(ME, TITLE, "demo")
    sizes = [len(asked(c)) for c in fake.calls[1:]]
    assert sizes[:3] == [3, 2, 1] and sum(sizes[2:]) == len(NEW_FILES)
    assert asked(fake.calls[1])[:1] == asked(fake.calls[2])[:1] == asked(fake.calls[3])
    # Several files get the batch allowance; one file alone gets more (both model-capped).
    assert [c["max_tokens"] for c in fake.calls[1:4]] == [
        drafts.BATCH_OUTPUT_TOKENS,
        drafts.BATCH_OUTPUT_TOKENS,
        drafts.SINGLE_FILE_OUTPUT_TOKENS,
    ]
    outcomes = [a["outcome"] for a in made["generation"]["attempts"]]
    assert outcomes[:4] == ["planned", "cut off", "cut off", "written"]
    assert made["generation"]["cutoffs"] == 2
    assert made["generation"]["requests"] == len(fake.calls)


def test_a_single_file_cut_off_refuses_plainly(env):
    ai, service, use, _, saved = env
    cut = lambda call: reply({"files": {}}, stop="max_tokens")  # noqa: E731
    fake = use(plan(*REQUIRED), cut, cut, cut)
    with pytest.raises(
        InvalidRequest, match="configs/task.yaml was cut off .* even when written alone"
    ):
        ai.new_experiment(ME, TITLE, "demo")
    assert [len(asked(c)) for c in fake.calls[1:]] == [3, 2, 1]
    assert saved == [] and service.forks(ME) == {}


def test_output_allowances_are_capped_by_the_model(env, monkeypatch):
    ai, _, use, _, _ = env
    monkeypatch.setattr(providers, "max_output_tokens", lambda provider, model: 8_192)
    fake = use(plan(*REQUIRED))
    ai.new_experiment(ME, TITLE, "demo")
    assert all(c["max_tokens"] <= 8_192 for c in fake.calls)


def test_a_provider_error_says_what_was_spent_and_saves_nothing(env):
    ai, service, use, _, saved = env
    use(plan(*NEW_FILES), write_asked, lambda c: ProviderError("OpenAI answered 500", 500))
    with pytest.raises(ProviderError) as caught:
        ai.new_experiment(ME, TITLE, "demo")
    assert caught.value.status == 500 and "3 requests" in str(caught.value)
    assert saved == [] and service.forks(ME) == {}


def test_a_final_check_that_fails_saves_nothing(env, monkeypatch):
    ai, service, use, _, saved = env
    monkeypatch.setattr(drafts, "MAX_GENERATED_BYTES", 10**9)  # only the final check counts
    big = lambda c: reply(  # noqa: E731
        {"files": {p: body_for(p) + "#" + "x" * (2 * 1024 * 1024) for p in asked(c)}}
    )
    use(plan(*REQUIRED), big)
    with pytest.raises(InvalidRequest, match="larger than 2 MB.*No experiment was saved"):
        ai.new_experiment(ME, TITLE, "demo")
    assert saved == [] and service.forks(ME) == {}


# ---------------------------------------------------------------- whole-draft limits
def test_the_request_limit_counts_every_attempt(env, monkeypatch):
    ai, service, use, _, saved = env
    monkeypatch.setattr(drafts, "MAX_REQUESTS", 3)
    cut = lambda call: reply({"files": {}}, stop="length")  # noqa: E731
    fake = use(plan(*NEW_FILES), cut, write_asked)
    with pytest.raises(InvalidRequest, match="more than 3 requests"):
        ai.new_experiment(ME, TITLE, "demo")
    assert len(fake.calls) == 3 and saved == [] and service.forks(ME) == {}


def test_the_output_limit_is_reserved_before_each_request(env, monkeypatch):
    ai, _, use, _, saved = env
    monkeypatch.setattr(drafts, "MAX_TOTAL_OUTPUT_TOKENS", 30_000)
    # Each answer reports the whole allowance as used: the worst case.
    full = lambda c: Reply(  # noqa: E731
        json.dumps({"files": dict.fromkeys(asked(c), "x")}), "gpt-5", "stop", 10, c["max_tokens"]
    )
    fake = use(plan(*NEW_FILES), full, full, full)
    with pytest.raises(InvalidRequest, match="more than 30,000 output tokens"):
        ai.new_experiment(ME, TITLE, "demo")
    charged = 50 + sum(c["max_tokens"] for c in fake.calls[1:])  # the plan reported 50
    assert charged <= 30_000 and saved == []
    # The last request was shrunk to what was left rather than overshooting.
    assert fake.calls[-1]["max_tokens"] < drafts.BATCH_OUTPUT_TOKENS


def test_the_input_limit_is_checked_before_sending(env, monkeypatch):
    ai, _, use, _, saved = env
    monkeypatch.setattr(drafts, "MAX_TOTAL_INPUT_TOKENS", 1_000)
    fake = use()
    with pytest.raises(InvalidRequest, match="input tokens"):
        ai.new_experiment(ME, TITLE, "demo")
    assert fake.calls == [] and saved == []


def test_each_timeout_honours_what_is_left_of_the_deadline(env, monkeypatch):
    ai, service, use, clock, saved = env
    monkeypatch.setattr(drafts, "DEADLINE_SECONDS", 900)
    seen = []

    def slow(step):
        def run(call):
            seen.append((clock.t, call["timeout"]))
            clock.t += 400
            return step(call)

        return run

    use(slow(plan(*NEW_FILES)), slow(write_asked), slow(write_asked), slow(write_asked))
    with pytest.raises(InvalidRequest, match="did not finish within 900 seconds"):
        ai.new_experiment(ME, TITLE, "demo")
    assert all(t <= 1000 + 900 - start for start, t in seen)
    assert seen[-1][1] < drafts.REQUEST_TIMEOUT_MAX and saved == [] and service.forks(ME) == {}


def test_the_budget_never_passes_its_limits():
    clock = Clock()
    budget = drafts.Budget(clock)
    budget.max_output = 20_000
    out, _ = budget.reserve(10, 16_000)
    budget.charge(None, 10, out)  # a failed attempt costs its reservation
    out2, _ = budget.reserve(10, 16_000)
    assert out == 16_000 and out2 == 4_000 and budget.requests == 2
    budget.charge(Reply("", "m", "stop", 5, out2), 10, out2)
    with pytest.raises(drafts.DraftStopped):
        budget.reserve(10, 16_000)
    assert budget.output_tokens == 20_000 and budget.input_tokens == 15


# ---------------------------------------------------------------- Fork
def test_fork_is_planned_and_written_in_batches_with_deletes(env):
    ai, service, use, _, saved = env
    fake = use(
        plan("configs/task.yaml", "src/dots/new.py", "README.md", delete=["docs/methods.md"])
    )
    service_files = experiment(**{"docs/methods.md": b"# Methods\n"})
    service.add("lab", "dots", service_files, version="1.3.0")
    made = ai.fork_experiment(ME, "lab", "dots", "Eighty trials")
    files = saved_files(service, made["id"])
    base = experiment()
    assert "docs/methods.md" not in files and files["run.py"] == base["run.py"]
    assert files["src/dots/new.py"] == body_for("src/dots/new.py").encode()
    assert saved == ["change"] and made["generation"]["deleted"] == ["docs/methods.md"]
    batch = fake.calls[1]["text"]
    assert "Current text of configs/task.yaml" in batch and "=== run.py ===" in batch
    assert "- docs/methods.md [deleted]" in batch and "Eighty trials" in batch
    assert '"delete"' in fake.calls[0]["system"] and "=== run.py ===" in fake.calls[0]["text"]
    assert "(version 1.3.0)" in fake.calls[0]["text"]


@pytest.mark.parametrize(
    "answer,why",
    [
        (plan(delete=["run.py"]), "deletes run.py"),
        (plan(delete=["nope.txt"]), "does not have"),
        (plan("README.md", delete=["README.md"]), "both writes and deletes"),
        (plan(), "changed nothing"),
        (plan("../x.py"), "unsafe path"),
    ],
)
def test_a_bad_fork_plan_saves_nothing(env, answer, why):
    ai, service, use, _, saved = env
    fake = use(answer, answer)
    with pytest.raises(InvalidRequest, match=why):
        ai.fork_experiment(ME, "lab", "dots", "change it")
    assert len(fake.calls) == 2 and saved == [] and service.forks(ME) == {}


def test_fork_refuses_to_rewrite_binary_or_unsent_files(env):
    ai, service, use, _, saved = env
    service.add(
        "lab", "big", experiment(**{"stim.png": b"\x89PNG\0\0", "data.csv": b"1," * 30_000})
    )
    fake = use(plan("configs/task.yaml"))
    ai.fork_experiment(ME, "lab", "big", "change it")
    assert "not sent (binary, large or machine files" in fake.calls[1]["text"]
    assert "data.csv, stim.png" in fake.calls[1]["text"] and "1,1,1," not in fake.calls[1]["text"]
    saved.clear()
    for path, why in (("stim.png", "binary"), ("data.csv", "too large")):
        use(plan(path), plan(path))
        with pytest.raises(InvalidRequest, match=why):
            ai.fork_experiment(ME, "lab", "big", "change it")
    assert saved == []


def test_a_failed_fork_batch_saves_nothing(env):
    ai, service, use, _, saved = env
    no = lambda c: reply("no")  # noqa: E731
    use(plan("a.py", "b.py", "c.py", "d.py"), write_asked, no, no)
    with pytest.raises(InvalidRequest, match="No experiment was saved"):
        ai.fork_experiment(ME, "lab", "dots", "change it")
    assert saved == [] and service.forks(ME) == {}


# ---------------------------------------------------------------- attachments and keys
def png() -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (4, 3), "red").save(stream, format="PNG")
    return stream.getvalue()


@pytest.mark.parametrize("kind", ["new", "fork"])
def test_attachments_keep_their_bytes_go_with_every_request_and_cannot_be_replaced(env, kind):
    ai, service, use, _, saved = env
    raw = png()
    upload = [Attachment("target.png", raw, "image/png")]

    def run(*steps):
        fake = use(*steps)
        if kind == "new":
            return ai.new_experiment(ME, TITLE, "use the image", files=upload), fake
        return ai.fork_experiment(ME, "lab", "dots", "use the image", files=upload), fake

    target = ("configs/task.yaml",) if kind == "fork" else REQUIRED
    made, fake = run(plan(*target, "instructions.md"))
    files = saved_files(service, made["id"])
    source = next(p for p in files if p.startswith("stimuli/attachments/"))
    assert files[source] == raw
    assert all(len(c["images"]) == 1 and source in c["text"] for c in fake.calls)
    saved.clear()
    with pytest.raises(InvalidRequest, match="attached source file|may not"):
        run(plan(*target, source), plan(*target, source))
    if kind == "fork":
        with pytest.raises(InvalidRequest, match="attached source file"):
            run(plan(*target, delete=[source]), plan(*target, delete=[source]))
    assert saved == []


def test_the_key_is_never_in_answers_errors_or_logs(env, caplog):
    ai, _, use, _, _ = env
    caplog.set_level(logging.DEBUG)
    fake = use(plan(*NEW_FILES))
    made = ai.new_experiment(ME, TITLE, "demo")
    assert all(c["key"] == KEY for c in fake.calls)  # it reaches the provider adapter only
    assert KEY not in json.dumps(made, default=str) and KEY not in caplog.text
    use(plan(*REQUIRED), lambda c: reply("nope"), lambda c: reply("nope"))
    with pytest.raises(InvalidRequest) as caught:
        ai.new_experiment(ME, TITLE, "demo")
    assert KEY not in str(caught.value)
