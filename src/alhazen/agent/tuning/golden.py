"""A golden entry: one published experiment with a reference implementation checked by hand.

An entry is a folder kept outside this package and outside any public repository::

    golden.json
    methods.txt          the paper's methods text
    reference/           the reference implementation's files, nothing else

``golden.json``::

    {
      "version": 1,
      "title": "...",
      "methods": "methods.txt",
      "reference": {"folder": "reference", "commit": "<hex>", "sha256": "<hex>"},
      "deviations": [{"id": "...", "text": "...", "value": ...}],
      "unstated": [{"id": "...", "text": "...", "value": ...}],
      "expected": [{"item": "<rubric item id>", "level": "full" | "partial" | "none",
                    "deviations": ["<deviation id>"], "audit": "..."}],
      "faults": [{"name": "...", "item": "<rubric item id>",
                  "edits": [{"path": "...", "find": "...", "replace": "..."}]}]
    }

``deviations`` are the places the reference knowingly departs from the paper and
``unstated`` the values the paper does not give, each with the value the reference uses.
``expected`` is the level the reference itself must get on each rubric item a deviation
touches, when it is judged against the methods as any candidate is: decided by a person
who checked the reference against the paper, written down before any reviewer is run, with
``audit`` saying what was checked. Every deviation is named by one of its entries; an item
without an entry is expected at full marks. It is never taken from a reviewer's answer.
``faults`` are planted errors: exact edits to the reference and the rubric item that must
drop when a reviewer sees the result (``apply_fault``).

``reference.sha256`` is ``files_sha256`` of the files under ``reference.folder``: a
reference that has changed since it was checked is refused. ``load`` reads the folder and
says everything that is wrong with it at once.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from alhazen.agent.tuning import rubric

VERSION = 1
MAX_FILE_BYTES = 8 * 1024 * 1024
_HEX = re.compile(r"[0-9a-f]+\Z")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")


class GoldenError(ValueError):
    """A golden entry that cannot be used. ``problems`` lists each thing wrong with it."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Stated:
    """A known deviation of the reference from the paper, or a value the paper leaves
    unstated, with the value the reference uses."""

    id: str
    text: str
    value: Any

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text, "value": self.value}


@dataclass(frozen=True)
class Expected:
    """The ``level`` the reference must get on rubric ``item`` because of ``deviations``
    (their ids), and what was checked to decide it (``audit``)."""

    item: str
    level: str
    deviations: tuple[str, ...]
    audit: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "item": self.item,
            "level": self.level,
            "deviations": list(self.deviations),
            "audit": self.audit,
        }


@dataclass(frozen=True)
class Edit:
    path: str
    find: str
    replace: str


@dataclass(frozen=True)
class Fault:
    """A planted error: ``edits`` to the reference's files, and the rubric ``item`` whose
    level must be lower for the result than for the reference."""

    name: str
    item: str
    edits: tuple[Edit, ...]


@dataclass(frozen=True)
class Golden:
    title: str
    methods: str
    files: dict[str, bytes]
    commit: str
    sha256: str
    deviations: tuple[Stated, ...]
    unstated: tuple[Stated, ...]
    faults: tuple[Fault, ...]
    expected: tuple[Expected, ...] = ()

    def expected_levels(self) -> dict[str, str]:
        """The level the reference must get on every rubric item: full marks, except
        where ``expected`` says otherwise."""
        levels = {item.id: rubric.FULL for item in rubric.ITEMS}
        levels.update({entry.item: entry.level for entry in self.expected})
        return levels

    def fault(self, name: str) -> Fault:
        for fault in self.faults:
            if fault.name == name:
                return fault
        raise KeyError(name)


def files_sha256(files: Mapping[str, bytes]) -> str:
    """One sha256 over a set of files: for each path in sorted order, the path, a zero
    byte, the length in bytes as decimal digits, a zero byte and the bytes."""
    digest = hashlib.sha256()
    for path in sorted(files):
        body = files[path]
        digest.update(path.encode("utf-8") + b"\0" + str(len(body)).encode() + b"\0" + body)
    return digest.hexdigest()


def apply_fault(files: Mapping[str, bytes], fault: Fault) -> dict[str, bytes]:
    """``files`` with ``fault``'s edits made, in order. Each ``find`` must occur exactly
    once in its file as the edits before it left it."""
    out = dict(files)
    problems: list[str] = []
    for number, edit in enumerate(fault.edits, start=1):
        where = f"fault {fault.name!r}, edit {number}"
        if edit.path not in out:
            problems.append(f"{where}: the reference has no file {edit.path!r}")
            continue
        try:
            text = out[edit.path].decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{where}: {edit.path!r} is not UTF-8 text")
            continue
        found = text.count(edit.find)
        if found != 1:
            problems.append(
                f"{where}: its find text occurs {found} times in {edit.path!r}, not once"
            )
            continue
        out[edit.path] = text.replace(edit.find, edit.replace).encode("utf-8")
    if problems:
        raise GoldenError(problems)
    return out


def load(folder: str | os.PathLike[str]) -> Golden:
    """The golden entry in ``folder``, or ``GoldenError`` with everything wrong with it."""
    root = Path(folder)
    problems: list[str] = []
    try:
        data = json.loads((root / "golden.json").read_text(encoding="utf-8"))
    except OSError as error:
        raise GoldenError([f"golden.json cannot be read: {error.strerror or error}"]) from None
    except ValueError as error:
        raise GoldenError([f"golden.json is not JSON: {error}"]) from None
    if not isinstance(data, dict):
        raise GoldenError(["golden.json is not a JSON object"])
    known = {
        "version", "title", "methods", "reference", "deviations", "unstated", "expected", "faults",
    }  # fmt: skip
    problems += [f"golden.json has an unknown key {key!r}" for key in sorted(set(data) - known)]
    if data.get("version") != VERSION:
        problems.append(f"version is {data.get('version')!r}; this alhazen reads {VERSION}")
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        problems.append("title is missing or empty")

    methods = ""
    path = _inside(root, data.get("methods"), "methods", problems)
    if path is not None:
        try:
            methods = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            problems.append(f"methods: {data['methods']!r} cannot be read as UTF-8 text: {error}")
        else:
            if not methods.strip():
                problems.append(f"methods: {data['methods']!r} is empty")

    reference = data.get("reference")
    files: dict[str, bytes] = {}
    commit: Any = ""
    digest: Any = ""
    if not isinstance(reference, dict):
        problems.append("reference is missing or is not an object")
    else:
        commit, digest = reference.get("commit"), reference.get("sha256")
        if not (isinstance(commit, str) and 7 <= len(commit) <= 64 and _HEX.match(commit)):
            problems.append("reference.commit is not a commit id (7 to 64 hex digits)")
        if not (isinstance(digest, str) and len(digest) == 64 and _HEX.match(digest)):
            problems.append("reference.sha256 is not 64 hex digits")
        base = _inside(root, reference.get("folder"), "reference.folder", problems)
        if base is not None:
            files = _read_files(root, base, problems)
            actual = files_sha256(files)
            if not files:
                problems.append(f"reference.folder {reference['folder']!r} holds no file")
            elif isinstance(digest, str) and actual != digest:
                problems.append(
                    f"the reference has changed: the sha256 of its {len(files)} files is "
                    f"{actual}, and reference.sha256 says {digest}"
                )

    seen: set[str] = set()
    deviations = _stated(data.get("deviations"), "deviations", seen, problems)
    unstated = _stated(data.get("unstated"), "unstated", seen, problems)
    expected: tuple[Expected, ...] = ()
    if isinstance(data.get("deviations"), list):  # else there is nothing to name
        expected = _expected(data.get("expected", []), deviations, problems)
    faults = _faults(data.get("faults"), problems)
    floor = {entry.item for entry in expected if entry.level == rubric.NONE}
    problems += [
        f"fault {fault.name!r} must lower {fault.item!r}, which the reference is expected "
        "to get at the lowest level: it cannot show anything"
        for fault in faults
        if fault.item in floor
    ]
    if files and not any("the reference has changed" in p for p in problems):
        for fault in faults:
            try:
                apply_fault(files, fault)
            except GoldenError as error:
                problems += error.problems
    if problems:
        raise GoldenError(problems)
    return Golden(
        title=str(title).strip(),
        methods=methods,
        files=files,
        commit=str(commit),
        sha256=str(digest),
        deviations=deviations,
        unstated=unstated,
        faults=faults,
        expected=expected,
    )


def _inside(root: Path, value: Any, what: str, problems: list[str]) -> Path | None:
    """``value`` as a path inside ``root``, links followed; None, with the problem said,
    for anything else."""
    if not isinstance(value, str) or not value:
        problems.append(f"{what} is missing or is not a path")
        return None
    parts = PurePosixPath(value.replace("\\", "/")).parts
    if PurePosixPath(value).is_absolute() or ":" in value or ".." in parts:
        problems.append(f"{what}: {value!r} is not a path inside the entry's folder")
        return None
    path = root.joinpath(*parts)
    if not _within(path, root):
        problems.append(f"{what}: {value!r} leads outside the entry's folder")
        return None
    if not path.exists():
        problems.append(f"{what}: {value!r} does not exist")
        return None
    return path


def _within(path: Path, root: Path) -> bool:
    real, top = os.path.realpath(path), os.path.realpath(root)
    return real == top or real.startswith(top.rstrip(os.sep) + os.sep)


def _read_files(root: Path, base: Path, problems: list[str]) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    if not base.is_dir():
        problems.append(f"reference.folder {base.name!r} is not a folder")
        return files
    for current, dirs, names in os.walk(base):
        dirs.sort()
        for name in sorted([*names, *dirs]):
            path = Path(current) / name
            relative = path.relative_to(base).as_posix()
            if not _within(path, root):
                problems.append(f"reference: {relative!r} is a link that leaves the entry's folder")
                if name in dirs:
                    dirs.remove(name)
            elif path.is_file():
                if path.stat().st_size > MAX_FILE_BYTES:
                    problems.append(
                        f"reference: {relative!r} is larger than {MAX_FILE_BYTES} bytes"
                    )
                else:
                    files[relative] = path.read_bytes()
    return files


def _stated(value: Any, what: str, seen: set[str], problems: list[str]) -> tuple[Stated, ...]:
    if not isinstance(value, list):
        problems.append(f"{what} is missing or is not a list (an empty list says there are none)")
        return ()
    out = []
    for number, item in enumerate(value, start=1):
        where = f"{what}, entry {number}"
        if not isinstance(item, dict) or set(item) != {"id", "text", "value"}:
            problems.append(f"{where}: must have exactly id, text and value")
            continue
        if not isinstance(item["id"], str) or not _NAME.match(item["id"]):
            problems.append(f"{where}: id must be lower-case letters, digits and hyphens")
        elif item["id"] in seen:
            problems.append(f"{where}: id {item['id']!r} is used twice")
        elif not isinstance(item["text"], str) or not item["text"].strip():
            problems.append(f"{where}: text is empty")
        else:
            seen.add(item["id"])
            out.append(Stated(item["id"], item["text"].strip(), item["value"]))
    return tuple(out)


def _expected(
    value: Any, deviations: tuple[Stated, ...], problems: list[str]
) -> tuple[Expected, ...]:
    if not isinstance(value, list):
        problems.append("expected is not a list")
        return ()
    items = {item.id for item in rubric.ITEMS if item.id != rubric.GATE}
    known = {deviation.id for deviation in deviations}
    out: list[Expected] = []
    for number, entry in enumerate(value, start=1):
        where = f"expected, entry {number}"
        if not isinstance(entry, dict) or set(entry) != {"item", "level", "deviations", "audit"}:
            problems.append(f"{where}: must have exactly item, level, deviations and audit")
            continue
        item, level, named, audit = (entry[k] for k in ("item", "level", "deviations", "audit"))
        wrong = len(problems)
        if not isinstance(item, str) or item not in items:
            problems.append(
                f"{where}: item {item!r} is not a rubric item a reviewer fills "
                f"({', '.join(sorted(items))})"
            )
        elif any(item == other.item for other in out):
            problems.append(f"{where}: item {item!r} is given twice")
        if not isinstance(level, str) or level not in rubric.VALUES:
            problems.append(f"{where}: level {level!r} is not full, partial or none")
        if (
            not isinstance(named, list)
            or not named
            or not all(isinstance(name, str) for name in named)
        ):
            problems.append(f"{where}: deviations must list at least one deviation id")
        else:
            problems += [
                f"{where}: {name!r} is not the id of a deviation"
                for name in named
                if name not in known
            ]
        if not isinstance(audit, str) or not audit.strip():
            problems.append(f"{where}: audit is empty; say what was checked to decide the level")
        if len(problems) == wrong:
            out.append(Expected(item, level, tuple(named), audit.strip()))
    covered = {name for entry in out for name in entry.deviations}
    problems += [
        f"deviation {deviation.id!r} is in no entry of expected: say which rubric item it "
        "touches and the level the reference must get there"
        for deviation in deviations
        if deviation.id not in covered and not any(p.startswith("expected") for p in problems)
    ]
    return tuple(out)


def _faults(value: Any, problems: list[str]) -> tuple[Fault, ...]:
    if not isinstance(value, list):
        problems.append("faults is missing or is not a list (an empty list says there are none)")
        return ()
    items = {item.id for item in rubric.ITEMS}
    out: list[Fault] = []
    for number, fault in enumerate(value, start=1):
        where = f"faults, entry {number}"
        if not isinstance(fault, dict) or set(fault) != {"name", "item", "edits"}:
            problems.append(f"{where}: must have exactly name, item and edits")
            continue
        name, edits = fault["name"], fault["edits"]
        wrong = len(problems)
        if not isinstance(name, str) or not _NAME.match(name):
            problems.append(f"{where}: name must be lower-case letters, digits and hyphens")
        elif any(name == other.name for other in out):
            problems.append(f"{where}: name {name!r} is used twice")
        if not isinstance(fault["item"], str) or fault["item"] not in items:
            problems.append(
                f"{where}: item {fault['item']!r} is not a rubric item ({', '.join(sorted(items))})"
            )
        if not isinstance(edits, list) or not edits:
            problems.append(f"{where}: edits must be a list with at least one edit")
            continue
        made = []
        for index, edit in enumerate(edits, start=1):
            if (
                not isinstance(edit, dict)
                or set(edit) != {"path", "find", "replace"}
                or not all(isinstance(edit[key], str) for key in edit)
            ):
                problems.append(f"{where}, edit {index}: must have exactly path, find and replace")
            elif not edit["find"] or edit["find"] == edit["replace"]:
                problems.append(f"{where}, edit {index}: find is empty or equal to replace")
            else:
                made.append(Edit(edit["path"], edit["find"], edit["replace"]))
        if len(problems) == wrong:
            out.append(Fault(name, fault["item"], tuple(made)))
    return tuple(out)


__all__ = [
    "Edit",
    "Expected",
    "Fault",
    "Golden",
    "GoldenError",
    "Stated",
    "apply_fault",
    "files_sha256",
    "load",
]
