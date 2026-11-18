"""The run manifest: every artifact a run produced, hashed.

Written last at teardown, after all other files. The manifest is the anchor
for provenance and later syncing/archiving: a run directory whose files match
its manifest is complete and untampered; one that doesn't tells you exactly
which file to distrust.

Two ways to write one, for two different moments:

- `write_manifest` hashes everything in the directory. The session's
  teardown calls it once, when every file there is the session's own.
- `add_to_manifest` records the files a later step wrote (a report, a saved
  alignment) and leaves every other entry as the session recorded it. That
  is what keeps a damaged file detectable: re-hashing the whole directory
  after a file changed would record the damage as the truth.

Schema 2 (alhazen 2.0) adds ``experiment_version``: the version of the
experiment the run's data is filed under, so the manifest names the protocol
as well as the bytes. A schema 1 manifest, written before 2.0, has no such
key and is read exactly as before.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from pathlib import Path

import yaml

from alhazen.data.atomic import replace_atomically

log = logging.getLogger(__name__)

MANIFEST_SCHEMA_VERSION = 2


def sha256_file(path: Path) -> str:
    """A file's sha256 as hex, read in 1 MiB chunks so a large file never
    has to fit in memory.

    Public so an analysis results bundle (analysis/results.py) hashes its
    inputs by the same rule the run manifest does, and a bundle's input can
    be compared with the run manifest's entry for the same file.
    """
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _entry(run_dir: Path, path: Path) -> dict[str, object]:
    """One file's manifest entry."""
    return {
        # Forward slashes on every platform: the manifest is part of the
        # run's record, and a run written on Windows must verify on the
        # machine that analyses it.
        "path": path.relative_to(run_dir).as_posix(),
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
    }


def _write(manifest_path: Path, manifest: dict[str, object]) -> None:
    """Replace the whole manifest without leaving a partial update."""
    replace_atomically(manifest_path, yaml.safe_dump(manifest, sort_keys=False))


def write_manifest(
    run_dir: Path, manifest_path: Path, *, experiment_version: str | None = None
) -> None:
    """Hash every file in ``run_dir`` into a new manifest.

    For the session's own teardown. Anything written into a finished run
    afterwards goes through `add_to_manifest` instead: this function would
    also re-hash a file that has changed since, and record the change as
    what the session wrote.

    ``experiment_version`` is recorded beside the hashes when given; the
    session always gives it. It is optional here only for a caller hashing a
    folder that is not a session's run.
    """
    artifacts = [
        _entry(run_dir, path)
        for path in sorted(run_dir.rglob("*"))
        if path.is_file() and path != manifest_path
    ]
    manifest: dict[str, object] = {"schema_version": MANIFEST_SCHEMA_VERSION}
    if experiment_version is not None:
        manifest["experiment_version"] = experiment_version
    manifest["artifacts"] = artifacts
    _write(manifest_path, manifest)


def add_to_manifest(run_dir: Path, manifest_path: Path, written: Iterable[Path]) -> None:
    """Record files just written into a finished run, and touch nothing else.

    Each file in ``written`` gets its entry — added, or replaced when an
    earlier save wrote the same file (a report saved again). Every other
    entry keeps the hash the session recorded, so a file damaged since the
    session still fails `verify_manifest` after a report or an alignment has
    been saved beside it; and a file nobody recorded stays unlisted.

    Everything else in the manifest — its ``schema_version``, the
    ``experiment_version`` — is kept exactly as the session wrote it. A
    schema 1 manifest from before 2.0 stays schema 1: stamping the current
    number on it would claim keys it does not have.

    A run with no manifest is left without one. Its session never finished
    teardown, which is what ``load_run`` reports ("manifest.yaml is
    missing"); a manifest made now would list whatever happens to be in the
    directory and call the run complete. The file is still written — only
    not recorded — and a warning says so.
    """
    files = [Path(path) for path in written]  # a list: it is walked twice
    if not manifest_path.exists():
        log.warning(
            "%s has no manifest (its session never finished teardown), so %s was not "
            "recorded in one; a manifest is not made after the fact",
            run_dir,
            ", ".join(path.name for path in files),
        )
        return
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    artifacts: list[dict[str, object]] = manifest["artifacts"]
    # Where each recorded path sits, so a rewritten file's entry is replaced
    # in place and the rest of the list stays exactly as it was.
    position = {entry["path"]: index for index, entry in enumerate(artifacts)}
    for path in files:
        entry = _entry(run_dir, path)
        index = position.get(entry["path"])
        if index is None:
            position[entry["path"]] = len(artifacts)
            artifacts.append(entry)
        else:
            artifacts[index] = entry
    # The same mapping, its artifacts list updated in place: every other key
    # keeps its value and its place in the file.
    _write(manifest_path, manifest)


def verify_manifest(run_dir: Path, manifest_path: Path) -> list[str]:
    """Return a list of problems (empty = verified). Missing files and hash
    mismatches are reported; extra files are reported too — a run directory
    is append-only by manifest rewrite, never by unrecorded files."""
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    listed: set[str] = set()
    for entry in manifest["artifacts"]:
        rel, expected = entry["path"], entry["sha256"]
        listed.add(rel)
        path = run_dir / rel
        if not path.exists():
            problems.append(f"missing: {rel}")
        elif sha256_file(path) != expected:
            problems.append(f"hash mismatch: {rel}")
    for path in sorted(run_dir.rglob("*")):
        if path.is_file() and path != manifest_path:
            rel = path.relative_to(run_dir).as_posix()
            if rel not in listed:
                problems.append(f"unlisted file: {rel}")
    return problems
