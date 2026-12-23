"""``alhazen.agent.build`` and ``alhazen build``: the headless entry points.

The provider is scripted (``providers.complete`` is replaced), so nothing leaves the
process and no real key exists. What is checked: a build returns the files and the report
and writes nothing; a refused draft returns and writes nothing; the key never reaches a
result, an output stream, a log or a file; the guide can be replaced and is hashed; and a
host without a sandbox says that only static checks ran.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from tests.unit.agent_support import KEY, experiment
from tests.unit.test_agent_batched_drafts import (
    NEW_FILES,
    PKG,
    REQUIRED,
    TASK,
    TITLE,
    Provider,
    body_for,
    plan,
    reply,
)
from tests.unit.test_agent_review import FakeChecker, passing

from alhazen.agent import Built, build, builder, drafts, isolated, prompts, providers
from alhazen.agent.attachments import Attachment
from alhazen.cli.main import main
from alhazen.platform_client.errors import InvalidRequest

ROOT = Path(__file__).resolve().parents[2]
GUIDE = "# A different guide\n\nWrite the smallest experiment that runs.\n"
GUIDE_SHA = hashlib.sha256(GUIDE.encode()).hexdigest()
REFUSE = lambda call: reply("I would rather not")  # noqa: E731


@pytest.fixture()
def use(monkeypatch):
    def use(*steps: Any) -> Provider:
        fake = Provider(*steps)
        monkeypatch.setattr(providers, "complete", fake)
        return fake

    return use


def ask(**changes: Any) -> Built:
    request: dict[str, Any] = dict(
        title=TITLE, brief="An attentional blink demo", provider="openai", model="gpt-5", key=KEY
    )
    request.update(changes)
    return build(**request)


# ---------------------------------------------------------------- build()
def test_build_returns_the_whole_experiment_and_its_report_and_writes_nothing(use, tmp_path):
    fake = use(plan(*NEW_FILES))
    before = sorted(tmp_path.rglob("*"))
    built = ask()
    assert sorted(tmp_path.rglob("*")) == before
    assert {"pyproject.toml", "run.py", f"src/{PKG}/__init__.py", *NEW_FILES} <= set(built.files)
    assert built.files[TASK] == body_for(TASK).encode() and built.summary == "A plan."
    report = built.report
    assert set(report) == {
        "provider",
        "model",
        "stop",
        "usage",
        "generation",
        "checks",
        "knowledge",
    }
    assert report["provider"] == "openai" and report["model"] == "gpt-5"
    assert report["usage"] == {"input": 400, "output": 200} and len(fake.calls) == 4
    assert report["generation"]["starter"]["package"] == PKG
    assert report["checks"]["static"] == "passed"
    assert report["knowledge"] == {
        "sha256": hashlib.sha256(prompts.knowledge().encode()).hexdigest(),
        "source": "packaged",
    }
    assert "Experiment title: Blink demo" in fake.calls[0]["text"]


def test_without_a_checker_only_static_checks_run_and_the_report_says_so(use):
    use(plan(*REQUIRED))
    checks = ask().report["checks"]
    assert checks["execution"]["ran"] is False
    assert checks["execution"]["reason"] == builder.NO_CHECKER
    assert "execution checks not run" in checks["line"]


def test_a_checker_runs_the_draft_and_the_report_carries_its_steps(use):
    use(plan(*REQUIRED))
    checker = FakeChecker(passing())
    checks = ask(checker=checker).report["checks"]
    assert checks["execution"]["ran"] is True and checks["execution"]["ok"] is True
    assert checker.runs[0]["task"] == "blink-demo"


def test_a_refused_draft_raises_with_the_reason_and_returns_nothing(use):
    use(REFUSE, REFUSE)
    with pytest.raises(drafts.DraftStopped, match="JSON object.*No experiment was saved"):
        ask()
    use(lambda call: reply({"files": [{"path": TASK}]}, stop="refusal"))
    with pytest.raises(InvalidRequest, match="declined"):
        ask()


def test_an_existing_experiment_is_changed_from_its_files(use):
    fake = use(plan("configs/task.yaml", "src/dots/new.py", delete=["README.md"]))
    base = experiment()
    built = ask(title="Dots", brief="Eighty trials", base=base, version="1.3.0")
    assert "README.md" not in built.files and built.files["run.py"] == base["run.py"]
    assert built.files["src/dots/new.py"] == body_for("src/dots/new.py").encode()
    assert built.report["generation"]["deleted"] == ["README.md"]
    assert "starter" not in built.report["generation"]
    first = fake.calls[0]
    assert "Experiment: Dots (version 1.3.0)" in first["text"] and "Eighty trials" in first["text"]
    assert "=== run.py ===" in first["text"] and '"delete"' in first["system"]
    assert base == experiment()  # the caller's files are not touched
    use(plan("configs/task.yaml"))
    assert "(version unversioned)" in fake_text(use, base)
    # The existing experiment's title is used as it is, even a blank one.
    fake = use(plan("configs/task.yaml"))
    ask(title=" ", brief="x", base=base)
    assert "Experiment:   (version unversioned)" in fake.calls[0]["text"]


def fake_text(use, base) -> str:
    fake = use(plan("configs/task.yaml"))
    ask(title="Dots", brief="x", base=base)
    return fake.calls[0]["text"]


def test_the_request_is_checked_before_anything_is_asked(use):
    fake = use()
    for changes, why in [
        ({"title": "  "}, "Name the experiment"),
        ({"brief": ""}, "Describe the experiment"),
        ({"brief": "", "base": experiment()}, "what should change"),
        ({"brief": "x" * 40_001}, "40,001 characters long; at most 40,000 are accepted"),
        ({"provider": "nobody"}, "Unknown AI provider"),
        ({"key": ""}, "API key"),
        ({"knowledge": "  "}, "knowledge text is empty"),
        ({"knowledge": Path("no-such-guide.md")}, "cannot be read"),
    ]:
        with pytest.raises(InvalidRequest, match=why):
            ask(**changes)
    assert fake.calls == []


def test_the_key_reaches_the_provider_only(use, caplog):
    caplog.set_level(logging.DEBUG)
    fake = use(plan(*REQUIRED))
    built = ask()
    assert all(call["key"] == KEY for call in fake.calls)
    assert KEY not in json.dumps(built.report, default=str) and KEY not in built.summary
    assert not any(KEY.encode() in raw for raw in built.files.values())
    use(REFUSE, REFUSE)
    with pytest.raises(InvalidRequest) as refused:
        ask()
    assert KEY not in str(refused.value) and KEY not in caplog.text


@pytest.mark.parametrize("as_path", [False, True])
def test_a_given_guide_replaces_the_packaged_one_and_is_hashed(use, tmp_path, as_path):
    fake = use(plan(*REQUIRED))
    if as_path:
        (tmp_path / "guide.md").write_text(GUIDE, encoding="utf-8")
        built = ask(knowledge=tmp_path / "guide.md")
        source = str(tmp_path / "guide.md")
    else:
        built, source = ask(knowledge=GUIDE), "text"
    assert built.report["knowledge"] == {"sha256": GUIDE_SHA, "source": source}
    packaged = prompts.knowledge()[:300]
    assert fake.calls and all(GUIDE in c["system"] for c in fake.calls)
    assert not any(packaged in c["system"] for c in fake.calls)


def test_the_guide_reaches_repairs_too(use):
    good = "class BlinkDemoTask:\n    pass\n\n\nclass BlinkDemoTaskParams:\n    pass\n"
    broken = lambda c: reply({"files": dict.fromkeys(REQUIRED, "# nothing\n")})  # noqa: E731
    fake = use(plan(*REQUIRED), broken, lambda c: reply({"files": {TASK: good}, "note": "x"}))
    built = ask(knowledge=GUIDE)
    assert built.report["checks"]["repairs"] == 1 and GUIDE in fake.calls[-1]["system"]


def test_attached_files_are_kept_unchanged_in_the_result(use):
    use(plan(*REQUIRED))
    built = ask(files=[Attachment("notes.md", b"# Methods\n\nTwo keys.\n", "text/markdown")])
    kept = [p for p in built.files if p.startswith("stimuli/attachments/")]
    assert len(kept) == 1 and built.files[kept[0]] == b"# Methods\n\nTwo keys.\n"


# ---------------------------------------------------------------- alhazen build
@pytest.fixture()
def cli(use, monkeypatch, tmp_path, capsys):
    """Runs ``alhazen build`` in-process with OPENAI_API_KEY set and no sandbox found."""
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        isolated.Checker, "detect", classmethod(lambda cls, protect=(): (None, "no sandbox here"))
    )
    out = tmp_path / "made"

    def run(*extra: str, brief: bool = True, into: Path = out) -> tuple[int, str, str]:
        argv = ["build", "--title", TITLE, "--provider", "openai", "--model", "gpt-5"]
        argv += ["--out", str(into), *extra]
        if brief:
            argv += ["--brief", "An attentional blink demo"]
        code = main(argv)
        streams = capsys.readouterr()
        return code, streams.out, streams.err

    return run, out


def test_the_command_writes_the_experiment_and_says_what_was_checked(cli, use):
    run, out = cli
    use(plan(*NEW_FILES))
    code, stdout, stderr = run()
    assert code == 0
    written = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
    assert {"pyproject.toml", "run.py", *NEW_FILES} <= written
    assert (out / TASK).read_text(encoding="utf-8") == body_for(TASK)
    assert f"Wrote {len(written)} files to {out}" in stdout and "A plan." in stdout
    assert "execution checks not run: no sandbox here" in stdout
    assert "Static checks only: no sandbox here." in stderr
    assert "Knowledge: packaged (sha256 " in stdout


def test_json_prints_the_report_and_nothing_else_on_stdout(cli, use):
    run, out = cli
    use(plan(*REQUIRED))
    code, stdout, _ = run("--json")
    report = json.loads(stdout)
    assert code == 0 and report["ok"] is True and report["out"] == str(out)
    assert report["knowledge"]["source"] == "packaged" and len(report["knowledge"]["sha256"]) == 64
    assert report["checks"]["execution"]["reason"] == "no sandbox here"
    assert report["usage"] == {"input": 200, "output": 100}


def test_a_refused_draft_writes_nothing_and_exits_non_zero_with_the_reason(cli, use):
    run, out = cli
    use(REFUSE, REFUSE)
    code, stdout, stderr = run()
    assert code == 1 and not out.exists() and stdout == ""
    assert "alhazen build: " in stderr and "JSON object" in stderr
    assert "No experiment was saved" in stderr
    use(REFUSE, REFUSE)
    code, stdout, _ = run("--json")
    assert code == 1 and not out.exists()
    assert json.loads(stdout)["ok"] is False and "JSON object" in json.loads(stdout)["error"]


def test_the_key_is_never_printed_logged_or_written(cli, use, caplog):
    run, out = cli
    caplog.set_level(logging.DEBUG)
    fake = use(plan(*NEW_FILES))
    code, stdout, stderr = run("--json")
    assert code == 0 and all(call["key"] == KEY for call in fake.calls)
    assert KEY not in stdout + stderr + caplog.text
    for path in out.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path
    # Not even when the provider's own message repeats it.
    use(lambda call: providers.ProviderError(f"OpenAI refused the key {KEY}", 401))
    code, stdout, stderr = run(into=out.with_name("second"))
    assert code == 1 and KEY not in stdout + stderr and "[key]" in stderr
    assert not out.with_name("second").exists()


def test_the_key_is_not_an_argument_and_a_missing_one_is_named(cli, use, monkeypatch):
    run, out = cli
    fake = use()
    with pytest.raises(SystemExit):
        run("--key", KEY)
    with pytest.raises(SystemExit):
        run("--api-key", KEY)
    monkeypatch.delenv("OPENAI_API_KEY")
    code, _, stderr = run()
    assert code == 1 and "set OPENAI_API_KEY in the environment" in stderr
    assert fake.calls == [] and not out.exists()


def test_an_out_folder_that_is_not_empty_is_refused_before_anything_is_asked(cli, use):
    run, out = cli
    fake = use()
    out.mkdir()
    (out / "notes.txt").write_text("mine", encoding="utf-8")
    code, _, stderr = run()
    assert code == 1 and "exists and is not an empty folder" in stderr and fake.calls == []
    assert [p.name for p in out.iterdir()] == ["notes.txt"]
    (out / "notes.txt").unlink()
    use(plan(*REQUIRED))
    assert run()[0] == 0 and (out / "run.py").is_file()  # an empty folder is fine


def test_a_folder_filled_while_the_draft_was_made_is_not_written_over(cli, use):
    run, out = cli

    def fill(call):
        out.mkdir(exist_ok=True)
        (out / "theirs.txt").write_text("another build", encoding="utf-8")
        return plan(*REQUIRED)(call)

    use(fill)
    code, _, stderr = run()
    assert code == 1 and "is no longer empty; nothing was written" in stderr
    assert [p.name for p in out.iterdir()] == ["theirs.txt"]


def test_a_knowledge_file_is_used_and_its_hash_reported(cli, use, tmp_path):
    run, _ = cli
    guide = tmp_path / "guide-v2.md"
    guide.write_text(GUIDE, encoding="utf-8")
    fake = use(plan(*REQUIRED))
    code, stdout, _ = run("--knowledge", str(guide), "--json")
    assert code == 0
    assert json.loads(stdout)["knowledge"] == {"sha256": GUIDE_SHA, "source": str(guide)}
    assert all(GUIDE in call["system"] for call in fake.calls)
    code, _, stderr = run("--knowledge", str(tmp_path / "missing.md"), into=tmp_path / "other")
    assert code == 1 and "cannot be read" in stderr


def test_methods_and_attachments_are_read_from_files(cli, use, tmp_path):
    run, out = cli
    methods = tmp_path / "methods.txt"
    methods.write_text("Observers reported the tilt of a grating.", encoding="utf-8")
    figure = tmp_path / "timeline.csv"
    figure.write_text("phase,ms\nfixation,500\n", encoding="utf-8")
    fake = use(plan(*REQUIRED))
    code, _, _ = run("--methods", str(methods), "--attach", str(figure), brief=False)
    assert code == 0 and "Observers reported the tilt" in fake.calls[0]["text"]
    assert "timeline.csv" in fake.calls[0]["text"]
    kept = list((out / "stimuli" / "attachments").iterdir())
    assert len(kept) == 1 and kept[0].read_bytes() == figure.read_bytes()
    with pytest.raises(SystemExit):  # one of --brief and --methods, not both
        run("--methods", str(methods))


def test_a_sandbox_found_on_the_host_is_the_one_that_checks(cli, use, monkeypatch):
    run, _ = cli
    checker = FakeChecker(passing())
    monkeypatch.setattr(
        isolated.Checker, "detect", classmethod(lambda cls, protect=(): (checker, ""))
    )
    use(plan(*REQUIRED))
    code, stdout, stderr = run()
    assert code == 0 and len(checker.runs) == 1 and "Static checks only" not in stderr
    assert "Checks passed: tests (pytest)" in stdout


# ---------------------------------------------------------------- packaging
def test_importing_alhazen_or_its_command_line_does_not_load_the_agent():
    code = (
        "import sys, alhazen\n"
        "from alhazen.cli.main import main\n"
        "main(['rigs'])\n"
        "loaded = sorted(m for m in sys.modules if m.startswith('alhazen.agent'))\n"
        "assert not loaded, loaded\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


def test_the_knowledge_file_names_no_private_experiment():
    text = prompts.knowledge()
    assert "## 5. Lessons\n" in text and "britten-1992" in text
    assert "lab's own" not in text and "Lessons from" not in text


@pytest.mark.slow
def test_a_built_wheel_carries_the_knowledge_file(tmp_path):
    built = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(tmp_path / "dist"),
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert built.returncode == 0, built.stderr[-2000:]
    wheel = next((tmp_path / "dist").glob("alhazen_vision-*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        packed = archive.read("alhazen/agent/knowledge/experiment-anatomy.md")
    # A Windows checkout may hold the file with CRLF line ends; reading it as text does not.
    assert packed.decode("utf-8").replace("\r\n", "\n") == prompts.knowledge()
