"""The checks every AI-made experiment passes before it is saved, and the base files' text.

A drafted experiment (``check_draft_files``) and a changed copy (``apply_change``) are
checked the way an upload is: safe relative paths, text files, a bounded count and size, a
top-level run.py and pyproject.toml. ``parse_draft`` and ``parse_change`` apply the same
checks to one JSON answer. Shared by ``builder`` (which assembles the result) and ``drafts``
(which writes the files in bounded requests), so both use one rule set.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from alhazen.platform_client.errors import InvalidRequest
from alhazen.platform_client.safety import safe_relative

MAX_GENERATED_FILES = 60
MAX_GENERATED_BYTES = 2 * 1024 * 1024
# Changing an experiment: how much of the base experiment's text goes with a request (the rest is
# named, not sent) and how large one file may be to be sent (or rewritten) at all.
MAX_BASE_CHARS = 180_000
MAX_BASE_FILE_CHARS = 40_000

# Sent first, so a bounded request still carries what a change most often touches.
_FIRST = ("README.md", "pyproject.toml", "run.py", "docs/experiment.json", "docs/methods.md")


def rank_path(path: str) -> tuple[int, str]:
    """The order base files are sent in: the files above, then configs, src, tests, docs."""
    if path in _FIRST:
        return (0, f"{_FIRST.index(path):02d}")
    top = path.split("/", 1)[0]
    return ({"configs": 1, "src": 2, "tests": 3, "docs": 4}.get(top, 5), path)


def base_files_text(files: dict[str, bytes]) -> str:
    """The base experiment's files as the request carries them: every UTF-8 text file in
    full, run.py, pyproject.toml, docs and configs first, up to MAX_BASE_CHARS; binary,
    large and remaining files are named as omitted, never silently dropped."""
    sent: list[str] = []
    omitted: list[str] = []
    total = 0
    for path in sorted(files, key=rank_path):
        raw = files[path]
        try:
            text = raw.decode("utf-8") if b"\0" not in raw else None
        except UnicodeDecodeError:
            text = None
        if text is None:
            omitted.append(f"{path} (binary, {len(raw)} bytes)")
        elif len(text) > MAX_BASE_FILE_CHARS or total + len(text) > MAX_BASE_CHARS:
            omitted.append(f"{path} (text, {len(text)} characters, not sent)")
        else:
            total += len(text)
            sent.append(f"=== {path} ===\n{text}")
    out = "The experiment's files:\n\n" + "\n\n".join(sent)
    if omitted:
        out += "\n\nOmitted (kept as they are):\n" + "\n".join("- " + o for o in omitted)
    return out


def json_answer(text: str) -> dict[str, Any]:
    """Take the first complete object; ignore surrounding prose or a Markdown fence.

    Only a complete outer object is accepted: do not rescue nested objects from a
    truncated answer. All path, file-type, count and byte checks still run afterwards.
    """
    raw = str(text or "").strip()
    start = raw.find("{")
    if start < 0:
        raise InvalidRequest(
            "The model did not answer with the JSON object of files it was asked for; try again"
        )
    try:
        data, _ = json.JSONDecoder().raw_decode(raw, start)
    except ValueError as error:
        raise InvalidRequest(
            "The model did not answer with the JSON object of files it was asked for; try again"
        ) from error
    if not isinstance(data, dict):
        raise InvalidRequest("The model's answer has no files; try again")
    return data


def check_draft_files(written: Mapping[Any, Any]) -> dict[str, bytes]:
    """A whole drafted experiment ``{path: text}`` as ``{path: bytes}``: safe relative
    paths, text files, a top-level run.py and pyproject.toml, at most MAX_GENERATED_FILES
    files and MAX_GENERATED_BYTES. Anything else is InvalidRequest naming what was wrong."""
    files: dict[str, bytes] = {}
    total = 0
    for path, body in written.items():
        if not isinstance(body, str):
            raise InvalidRequest(f"The draft's {path!r} is not a text file")
        clean = safe_relative(path)
        if clean in files:
            raise InvalidRequest(f"The draft names {clean!r} twice")
        encoded = body.encode("utf-8")
        total += len(encoded)
        files[clean] = encoded
    if not files:
        raise InvalidRequest("The model's answer has no files; try again")
    if len(files) > MAX_GENERATED_FILES:
        raise InvalidRequest(
            f"The draft has {len(files)} files; at most {MAX_GENERATED_FILES} are accepted"
        )
    if total > MAX_GENERATED_BYTES:
        raise InvalidRequest("The draft is larger than 2 MB")
    missing = [n for n in ("run.py", "pyproject.toml") if n not in files]
    if missing:
        raise InvalidRequest(
            "The draft is not an alhazen experiment: it lacks " + " and ".join(missing)
        )
    return files


def apply_change(
    written: Mapping[Any, Any], deleted: Iterable[Any], base: dict[str, bytes]
) -> dict[str, bytes]:
    """``base`` with ``written`` files written and ``deleted`` removed, checked the way an
    upload is: safe relative paths, text files, deletions of files that exist, a top-level
    run.py and pyproject.toml after the change, bounded count and size, and at least one
    file actually different. Anything else is InvalidRequest."""
    if len(written) > MAX_GENERATED_FILES:
        raise InvalidRequest(
            f"The change writes {len(written)} files; at most {MAX_GENERATED_FILES} are accepted"
        )
    out = dict(base)
    for path in deleted:
        clean = safe_relative(path) if isinstance(path, str) else safe_relative("")
        if clean not in out:
            raise InvalidRequest(
                f"The change deletes {clean!r}, which the experiment does not have"
            )
        del out[clean]
    total = 0
    for path, body in written.items():
        if not isinstance(body, str):
            raise InvalidRequest(f"The change's {path!r} is not a text file")
        clean = safe_relative(path)
        encoded = body.encode("utf-8")
        total += len(encoded)
        out[clean] = encoded
    if total > MAX_GENERATED_BYTES:
        raise InvalidRequest("The change is larger than 2 MB")
    missing = [n for n in ("run.py", "pyproject.toml") if n not in out]
    if missing:
        raise InvalidRequest(
            "After the change it is not an alhazen experiment: it lacks " + " and ".join(missing)
        )
    if out == base:
        raise InvalidRequest("The model changed nothing; say more precisely what should differ")
    return out


def parse_draft(text: str) -> tuple[str, dict[str, bytes]]:
    """One JSON answer ``{summary, files}`` as (summary, checked files)."""
    data = json_answer(text)
    if not isinstance(data.get("files"), dict):
        raise InvalidRequest("The model's answer has no files; try again")
    files = check_draft_files(data["files"])
    return " ".join(str(data.get("summary") or "").split())[:2000], files


def parse_change(text: str, base: dict[str, bytes]) -> tuple[str, dict[str, bytes]]:
    """One JSON answer ``{summary, files, delete}`` applied to ``base``: (summary, the
    copy's new files)."""
    data = json_answer(text)
    written = data.get("files") if isinstance(data.get("files"), dict) else None
    deleted = data.get("delete") if data.get("delete") is not None else []
    if written is None or not isinstance(deleted, list):
        raise InvalidRequest("The model's answer has no files to change; try again")
    out = apply_change(written, deleted, base)
    return " ".join(str(data.get("summary") or "").split())[:2000], out


__all__ = [
    "MAX_BASE_CHARS",
    "MAX_BASE_FILE_CHARS",
    "MAX_GENERATED_BYTES",
    "MAX_GENERATED_FILES",
    "apply_change",
    "base_files_text",
    "check_draft_files",
    "json_answer",
    "parse_change",
    "parse_draft",
    "rank_path",
]
