"""What an upload from this machine sends (alhazen.platform_client.outgoing): the last
commit by default, uncommitted changes only when asked, never credentials, data or
environments; and the key that finds the same experiment again."""

from __future__ import annotations

import subprocess
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from tests.unit.client_support import experiment

from alhazen.platform_client import bundles, outgoing


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.org", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def write(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A collection repository with one experiment folder in it, committed."""
    top = tmp_path / "collection"
    root = top / "classics" / "dots"
    root.mkdir(parents=True)
    write(root, experiment())
    git(top, "init", "-q")
    git(top, "add", "-A")
    git(top, "commit", "-qm", "first")
    git(top, "remote", "add", "origin", "git@github.com:lab/collection.git")
    return root


def names(snap: outgoing.Snapshot) -> set[str]:
    return {b[0] for b in snap.blobs}


def test_by_default_the_last_commit_is_sent_and_changes_are_counted(repo: Path):
    (repo / "README.md").write_bytes(b"# Changed\n")  # the same bytes on Windows
    (repo / "extra.py").write_text("x = 1\n")
    (repo / ".env").write_text("TOKEN=1\n")
    snap = outgoing.snapshot(repo)
    assert snap.kind == "commit" and len(snap.commit) == 40
    assert snap.changes == ["README.md", "extra.py"]  # .env is never sent, so not a change
    assert names(snap) == set(experiment())
    readme = {p: b for p, b, _ in snap.blobs}["README.md"]
    assert readme.startswith(b"# Dots")  # the committed text, not the edit


def test_uncommitted_changes_are_sent_only_when_asked(repo: Path):
    (repo / "README.md").write_bytes(b"# Changed\n")  # the same bytes on Windows
    (repo / ".env").write_text("TOKEN=1\n")
    (repo / "data" / "s1").mkdir(parents=True)
    (repo / "data" / "s1" / "session.json").write_text("{}")
    snap = outgoing.snapshot(repo, include_uncommitted=True)
    assert snap.kind == "worktree"
    assert {p: b for p, b, _ in snap.blobs}["README.md"] == b"# Changed\n"
    assert dict(snap.withheld) == {".env": "secret", "data/s1/session.json": "data"}


def test_a_clean_folder_sends_its_commit_even_when_asked_for_changes(repo: Path):
    snap = outgoing.snapshot(repo, include_uncommitted=True)
    assert snap.kind == "commit" and snap.changes == []


def test_a_folder_outside_git_sends_its_files_without_data_or_secrets(tmp_path: Path):
    root = tmp_path / "dots"
    write(
        root,
        {**experiment(), ".env.local": b"x", ".env.example": b"KEY=", "data/a/session.json": b"{}"},
    )
    snap = outgoing.snapshot(root)
    assert snap.kind == "folder" and snap.commit == ""
    assert ".env.local" not in names(snap) and ".env.example" in names(snap)
    assert not any(n.startswith("data/") for n in names(snap))


def test_the_archive_holds_the_files_under_one_folder(repo: Path):
    snap = outgoing.snapshot(repo)
    archive = zipfile.ZipFile(BytesIO(snap.archive()))
    assert sorted(archive.namelist()) == sorted(f"experiment/{n}" for n in experiment())
    assert sorted(p for p, _, _ in bundles.blobs_from_zip(snap.archive())) == sorted(experiment())


def test_a_folder_that_is_not_an_experiment_is_refused(tmp_path: Path):
    (tmp_path / "notes.txt").write_text("hi")
    with pytest.raises(outgoing.SnapshotError, match="no run.py or pyproject.toml"):
        outgoing.snapshot(tmp_path)


def test_the_key_follows_the_repository_not_the_machine(repo: Path, tmp_path: Path):
    first = outgoing.snapshot(repo, machine="Booth 1").key
    # the same repository cloned elsewhere, reached over https with credentials
    clone = tmp_path / "elsewhere"
    subprocess.run(["git", "clone", "-q", str(repo.parent.parent), str(clone)], check=True)
    git(clone, "remote", "set-url", "origin", "https://someone@github.com/lab/collection")
    assert outgoing.snapshot(clone / "classics" / "dots", machine="Booth 2").key == first
    assert len(first) == 32 and "lab" not in first


@pytest.mark.parametrize("remote", ["origin", "upstream"])
def test_the_key_ignores_git_url_rewrites(repo: Path, remote: str, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    if remote != "origin":
        git(repo, "remote", "rename", "origin", remote)
    git(repo, "remote", "set-url", remote, "https://snapshot.example/lab/collection.git")
    first = outgoing.snapshot(repo).key
    git(
        repo,
        "config",
        "url.https://mirror.example/.insteadOf",
        "https://snapshot.example/",
    )
    assert outgoing.snapshot(repo).key == first


@pytest.mark.parametrize("remote", ["origin", "upstream"])
def test_the_key_uses_the_first_remote_url(repo: Path, remote: str):
    if remote != "origin":
        git(repo, "remote", "rename", "origin", remote)
    first = outgoing.snapshot(repo).key
    git(repo, "config", "--add", f"remote.{remote}.url", "https://mirror.example/collection.git")
    assert outgoing.snapshot(repo).key == first


def test_outside_git_the_key_is_the_folder_on_this_machine(tmp_path: Path):
    root = tmp_path / "dots"
    write(root, experiment())
    assert outgoing.snapshot(root, machine="A").key == outgoing.snapshot(root, machine="A").key
    assert outgoing.snapshot(root, machine="A").key != outgoing.snapshot(root, machine="B").key


@pytest.mark.parametrize(
    ("url", "plain"),
    [
        ("git@github.com:lab/dots.git", "github.com/lab/dots"),
        ("https://user:pw@GitHub.com/lab/dots/", "github.com/lab/dots"),
        ("ssh://git@github.com:22/lab/dots.git", "github.com/lab/dots"),
    ],
)
def test_remote_addresses_are_compared_without_scheme_or_credentials(url: str, plain: str):
    assert outgoing.normalize_remote(url) == plain


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (".env", "secret"),
        ("config/.env.production", "secret"),
        (".env.example", None),
        ("certs/rig.pem", "secret"),
        ("id_ed25519", "secret"),
        ("data/s1/session.json", "data"),
        ("data-training/x.csv", "data"),
        ("analysis/data/x.csv", None),
        (".venv/lib/x.py", "environment"),
        ("pkg/__pycache__/m.pyc", "environment"),
        ("run.py", None),
    ],
)
def test_what_stays_on_the_machine(path: str, reason: str | None):
    assert bundles.withheld_reason(path) == reason
