"""``alhazen tune``: the two commands, from the command line's side."""

from __future__ import annotations

import json
import sys

import pytest
from tests.unit.test_agent_tuning_compare import experiment

from alhazen.agent.isolated import Checker
from alhazen.agent.tuning import load
from alhazen.cli.main import main


def test_compare_prints_every_row_and_marks_the_ones_that_differ(tmp_path, capsys):
    experiment().write(tmp_path / "reference")
    experiment(fixation_frames=31).write(tmp_path / "candidate")
    assert main(["tune", "compare", str(tmp_path / "reference"), str(tmp_path / "candidate")]) == 0
    out = capsys.readouterr().out
    assert "[same] session 1: design: completed trials per condition" in out
    assert "[differs] session 1: rendered trial, picture durations in frames" in out
    assert '    difference [1, "key", 0]' in out
    assert "(sessions/0/rendered/trials/0/pictures)" in out

    assert (
        main(
            ["tune", "compare", "--json", str(tmp_path / "reference"), str(tmp_path / "candidate")]
        )
        == 0
    )
    rows = json.loads(capsys.readouterr().out)
    assert {
        "measure",
        "reference",
        "candidate",
        "difference",
        "reference_at",
        "candidate_at",
    } <= set(rows[0])
    assert [r["difference"] for r in rows if r["measure"].endswith("in frames")] == [
        [1, "key", 0]
    ] * 2


def test_compare_says_when_a_folder_holds_no_evidence(tmp_path, capsys):
    experiment().write(tmp_path / "reference")
    assert main(["tune", "compare", str(tmp_path / "reference"), str(tmp_path / "nothing")]) == 2
    assert "CANNOT READ THE EVIDENCE" in capsys.readouterr().err


def test_evidence_without_a_sandbox_writes_what_was_not_produced(tmp_path, capsys, monkeypatch):
    # The reason can hold what the experiment printed: nothing of it steers the terminal.
    why = "no bwrap\x1b[2J\r"
    monkeypatch.setattr(Checker, "detect", classmethod(lambda cls, protect=(): (None, why)))
    project = tmp_path / "project"
    project.mkdir()
    (project / "run.py").write_text("TASKS = {}\n", encoding="utf-8")
    out = tmp_path / "out"
    assert main(["tune", "evidence", str(project), "--out", str(out), "--seed", "3", "4"]) == 1
    assert "NOT PRODUCED: sessions: no bwrap?[2J?\n" in capsys.readouterr().err
    written = load(out)
    assert written.seeds == [3, 4] and written.sessions == []
    assert [p.name for p in out.iterdir()] == ["evidence.json"]


def test_a_project_measured_from_its_own_environment_keeps_that_environment(tmp_path, monkeypatch):
    from alhazen.cli import tune_cli

    project, out = tmp_path / "experiment", tmp_path / "out"
    for name in (".venv", "data", "configs"):
        (project / name).mkdir(parents=True)
    assert tune_cli._hidden(project, out) == [project, out]
    monkeypatch.setattr(sys, "prefix", str(project / ".venv"))
    assert tune_cli._hidden(project, out) == [project / "configs", project / "data", out]


def test_files_git_does_not_track_yet_are_part_of_the_project(tmp_path):
    import shutil
    import subprocess

    from alhazen.platform_client.bundles import blobs_from_dir

    if shutil.which("git") is None:
        pytest.skip("no git on this host")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("ignored/\n")
    for folder in ("ignored", "data", "data-rehearsal", ".venv"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "old.csv").write_text("a session's records")
    (tmp_path / "new.yaml").write_text("n: 1")
    subprocess.run(["git", "add", ".gitignore"], cwd=tmp_path, check=True)
    assert [b[0] for b in blobs_from_dir(tmp_path)] == [".gitignore"]
    assert [b[0] for b in blobs_from_dir(tmp_path, untracked=True)] == [".gitignore", "new.yaml"]
