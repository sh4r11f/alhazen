"""What an upload from this machine sends: an experiment folder, snapshotted.

A rig's dashboard uploads an experiment registered on it into its owner's library
(uploads.py is the platform's side). This module decides which files that is, without
the dashboard or the network:

- a folder in a git repository sends its **last commit** by default, read from git
  objects as a catalogue refresh reads them (``sources.read_tree``), so the upload is
  exactly a version someone could check out. Uncommitted changes are sent only when the
  person asks (``include_uncommitted``): then the tracked and new, not ignored, files as
  they are on disk. Either way the snapshot says how many files differ from the commit;
- a folder outside git sends its files the way a directory snapshot does
  (``bundles.blobs_from_dir``);
- in every case credentials, private keys, session data, environments and caches are
  left out (``bundles.withhold``), and the snapshot lists what was left out and why.

``key`` names the experiment across uploads without naming the machine's paths: a hash of
the repository's address and the folder in it (or, outside git, of the folder's path and
the machine). Uploading the same experiment again finds the same copy on the platform.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import re
import stat
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alhazen.platform_client import bundles, sources
from alhazen.platform_client.errors import BundleError, SourceError
from alhazen.platform_client.safety import safe_relative

# A dirty-file list shown on the page is cut here; the count is always complete.
SHOWN_CHANGES = 20


class SnapshotError(Exception):
    """The folder cannot be uploaded as it is; the message says why, in words for the
    person at the rig."""


def _git(root: Path, *args: str) -> bytes | None:
    """git's output in ``root``, or None when git is missing or the command fails."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_TRACE")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        done = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, check=False, env=env, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


@dataclass(frozen=True)
class GitPlace:
    """Where a folder sits in git: the repository's top, the folder in it ("" for the
    top), the commit HEAD names ("" before the first commit) and the remote's address."""

    top: Path
    subdir: str
    commit: str
    remote: str


def git_place(root: Path) -> GitPlace | None:
    """The folder's place in git, or None when it is not in a work tree (or git is not
    installed)."""
    root = Path(root)
    out = _git(root, "rev-parse", "--show-toplevel")
    if out is None:
        return None
    top = Path(out.decode("utf-8", errors="replace").strip())
    try:
        subdir = root.resolve().relative_to(top.resolve()).as_posix()
    except ValueError:
        return None
    subdir = "" if subdir == "." else subdir
    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    remote = _git(root, "config", "--get-all", "remote.origin.url")
    if remote is None:
        names = (_git(root, "remote") or b"").decode().split()
        remote = _git(root, "config", "--get-all", f"remote.{names[0]}.url") if names else None
    return GitPlace(
        top,
        subdir,
        head.decode().strip() if head else "",
        remote.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip() if remote else "",
    )


def normalize_remote(url: str) -> str:
    """A repository address without its scheme, credentials or ``.git``:
    ``git@github.com:lab/dots.git`` and ``https://user@github.com/lab/dots`` are both
    ``github.com/lab/dots``."""
    text = url.strip()
    m = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)(?::\d+)?/(.*)$", text)
    if m:
        host, rest = m.groups()
    else:
        m = re.match(r"^(?:[^@/]*@)?([^/:]+):(.*)$", text)
        if not m:
            return text.rstrip("/").removesuffix(".git")
        host, rest = m.groups()
    rest = rest.strip("/").removesuffix(".git").strip("/")
    return f"{host.lower()}/{rest}"


def experiment_key(root: Path, place: GitPlace | None, machine: str = "") -> str:
    """The experiment's name across uploads (see the module docstring)."""
    if place is not None and place.remote:
        basis = f"git\n{normalize_remote(place.remote)}\n{place.subdir}"
    else:
        basis = f"path\n{Path(root).resolve()}\n{machine or platform.node()}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


@dataclass
class Snapshot:
    """The files an upload of ``root`` sends. ``kind`` is ``commit`` (the last commit),
    ``worktree`` (the files as they are, with uncommitted changes) or ``folder`` (not in
    git, or no commit yet); ``changes`` are the experiment's files that differ from the
    commit (whichever kind was taken), ``withheld`` the files left out and why."""

    root: Path
    kind: str
    commit: str
    key: str
    blobs: list[bundles.Blob]
    withheld: list[tuple[str, str]]
    changes: list[str] = field(default_factory=list)

    @property
    def files(self) -> int:
        return len(self.blobs)

    @property
    def size(self) -> int:
        """The files' total size in bytes (before compression)."""
        return sum(len(b[1]) for b in self.blobs)

    def archive(self) -> bytes:
        """The files as a zip archive under one folder (the platform strips it)."""
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
            for path, raw, executable in self.blobs:
                info = zipfile.ZipInfo(f"experiment/{path}", date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = ((0o755 if executable else 0o644) | stat.S_IFREG) << 16
                zipped.writestr(info, raw)
        return out.getvalue()

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "commit": self.commit[:12],
            "changes": len(self.changes),
            "changed": self.changes[:SHOWN_CHANGES],
            "files": self.files,
            "bytes": self.size,
            "withheld": [{"path": p, "reason": r} for p, r in self.withheld],
        }


def _changes(root: Path) -> list[str]:
    """The files under ``root`` that differ from HEAD (changed, added, deleted, new and
    not ignored), relative to ``root``: only those an upload would carry."""
    tracked = _git(root, "diff", "--name-only", "--relative", "-z", "HEAD", "--", ".") or b""
    new = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".") or b""
    names = {n for n in (tracked + b"\0" + new).decode("utf-8", errors="replace").split("\0") if n}
    return sorted(n for n in names if bundles.withheld_reason(n) is None)


def _worktree_blobs(root: Path) -> list[bundles.Blob]:
    """The tracked and new (not ignored) files under ``root`` as they are on disk."""
    out = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", ".")
    if out is None:
        raise SnapshotError("git could not list the folder's files")
    blobs: list[bundles.Blob] = []
    for name in sorted({n for n in out.decode("utf-8").split("\0") if n}):
        path = root / name
        if path.is_symlink():
            raise SnapshotError(f"{name} is a symbolic link; links are not accepted")
        if not path.is_file():
            continue  # deleted from the work tree but still in the index
        blobs.append((safe_relative(name), path.read_bytes(), 1 if os.access(path, os.X_OK) else 0))
    return blobs


def snapshot(root: Path, *, include_uncommitted: bool = False, machine: str = "") -> Snapshot:
    """What an upload of the experiment in ``root`` sends (see the module docstring).
    Raises SnapshotError when the folder cannot be read as an experiment."""
    root = Path(root)
    if not root.is_dir():
        raise SnapshotError(f"{root} is not a folder")
    place = git_place(root)
    key = experiment_key(root, place, machine)
    changes: list[str] = []
    commit = ""
    try:
        if place is None:
            kind = "folder"
            blobs = bundles.blobs_from_dir(root)
        elif not place.commit:
            kind = "folder"
            blobs = _worktree_blobs(root)
        else:
            commit, changes = place.commit, _changes(root)
            if include_uncommitted and changes:
                kind, blobs = "worktree", _worktree_blobs(root)
            else:
                kind = "commit"
                blobs = sources.read_tree(place.top, commit, place.subdir).blobs()
    except (BundleError, SourceError, OSError) as error:
        raise SnapshotError(str(error)) from error
    kept, withheld = bundles.withhold(blobs)
    if not any(p in ("run.py", "pyproject.toml") for p, _, _ in kept):
        where = f"commit {commit[:7]}" if kind == "commit" else "the folder"
        raise SnapshotError(f"{where} has no run.py or pyproject.toml at the experiment's top")
    return Snapshot(root, kind, commit, key, kept, withheld, changes)
