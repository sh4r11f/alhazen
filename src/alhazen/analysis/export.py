"""A pseudonymized copy of a data root, to review and then share (scientific
review E-11), and the same copy laid out as a minimal BIDS dataset (E-12).

**The copy is pseudonymized, not anonymous.** The identifiers this module
knows are taken out or coarsened. It cannot find every identifier (below),
so somebody reads the copy before it leaves the lab. The export folder is
created for its owner alone for that reason, and the export checks that it
is: where it cannot check (no POSIX file modes, so on Windows) it refuses,
unless ``accept_unverified_permissions`` says the folders it writes in are
private by other means; the report then says the permissions were not
checked.

A data root is written for the lab that recorded it: folders and file names
carry the subject's id, ``session.json`` the initials, age, experimenter,
dates, and where the rig and params files were on the rig's disk, and
``session.log`` says all of it again in prose. ``export_deidentified`` writes
a second tree with those taken out, and leaves the data root untouched.

**An allow-list, not a filter.** Only files this module knows how to clean
are written: the three tables, the scheduler's and the data-quality
summaries, a cleaned ``session.json`` and a cleaned ``config_snapshot.yaml``,
and a new manifest. Everything else — ``session.log``, the rig and params
files as written, the live monitor's saved page, the eye tracker's native
recording, the database, training state — is left out, and the report names
it. The journal (which holds every frame's gaze input) and the tracker's
recording are added only on request, and the recording is copied as it is:
nothing here can read inside it.

**What is taken out.**

- The subject id becomes an export id (``P001``, in an order that says
  nothing about the original), in every folder and file name and in the
  metadata. The mapping is written to a key file and read again by a later
  export so a subject keeps its id. The key is the one file that undoes the
  export: it is never inside the export, its staging folder or the data
  root, it is owner-only (0600 on POSIX), and it is replaced whole, never
  edited in place. An existing file at the key's path is used only if it is
  a key: a regular file, not a link, readable by its owner alone, holding
  nothing but a mapping whose export ids are ones this module hands out
  (``P001`` to ``P999999``). Anything else is refused and left as it is,
  before anything is created.
- Exports that share a key take turns: each holds a lock (the empty file
  ``.<key name>.lock`` beside the key, left there) from reading the key to
  having written it, so two of them cannot hand out the same id or lose
  each other's subjects. The lock is between exports. A program that
  writes the key without it is not held off: the export looks at the key
  again just before replacing it and refuses if it is not the file it
  read, which catches most such writes and cannot catch one made in the
  instant between that look and the replacement. A new key is created
  with a hard link, which fails rather than replaces; where the filesystem
  has no hard links the export refuses.
- Initials, the experimenter, the command line, file paths, network
  addresses, wall-clock dates and times (a run keeps its ``duration_s``).
- Ages are coarsened to a range (``20-24``; ``90+`` at the top).
- Table columns named like an identifier (``IDENTIFYING_COLUMNS``).

**What is checked.** After writing, every text file of the export is searched
for what must not be in it: each original ``sub-<id>``, each experimenter's
name and id, the data root's own path. A hit refuses the export: ``out`` is
not created, and the tree stays in the staging folder it was written in,
which the error names (``ExportNotPublished.staging``).

**Where it is written.** In a new folder beside ``out`` that only this call
uses (``<out>.<random>.partial``, owner-only), renamed to ``out`` at the
end. No path that was there before is deleted or written over: not an
earlier ``.partial`` folder, not another export running at the same time,
not an ``out`` that something else filled in the meantime. Every folder and
file name made from the data (an id, a version, a task) is checked to be
one name inside the export before anything is written.
Initials found as a whole word are reported as warnings, not refused, since
two capital letters also occur innocently.

**What it cannot do.** It does not read free text for names (a task's own
string column, an event's payload), and it does not judge whether the task's
measurements identify a person. The report says so; the person sharing the
data remains the one who decides.

Interface: ``export_deidentified``, ``ExportOptions``, ``ExportReport``,
``ExportNotPublished``, ``coarse_age``.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml

from alhazen._atomic import replace_file
from alhazen.data import naming
from alhazen.data.manifest import write_manifest
from alhazen.data.participants import participants_path
from alhazen.data.paths import RunFolder, find_runs
from alhazen.errors import DataError
from alhazen.version import get_version

EXPORT_SCHEMA_VERSION = 1
BIDS_VERSION = "1.10.0"
REPORT_NAME = "export.json"

# Columns a task's table is not expected to have, and that say who somebody
# is when it does. Matched whole, case-insensitively.
IDENTIFYING_COLUMNS = frozenset(
    {
        "subject",
        "subject_id",
        "participant",
        "participant_id",
        "initials",
        "name",
        "experimenter",
        "experimenter_id",
        "age",
        "sex",
        "dob",
        "date_of_birth",
        "birth_date",
        "birthdate",
        "date",
    }
)

# session.json keys that are copied (after the scrub below). Anything else —
# a key a later alhazen adds — is left out and named in the report, so a new
# key is never shared before somebody has decided it can be.
_CARD_KEYS = (
    "schema_version",
    "experiment",
    "task",
    "mode",
    "training",
    "simulated",
    "devices",
    "subject_kind",
    "reward",
    "eyetracker",
    "session",
    "run",
    "seed",
    "alhazen",
    "status",
    "status_reason",
    "display_timing",
    "inter_trial_interval",
)
# Keys taken out wherever they occur in copied metadata.
_DROPPED_KEYS = frozenset(
    {"data_root", "host_ip", "ip", "address", "hostname", "host", "user", "username"}
)
_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/[^/\s]+/|~[\\/])")
_ADDRESS = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
)
PATH_REMOVED = "<path removed>"
ADDRESS_REMOVED = "<address removed>"
TIME_REMOVED = "<time removed>"

# The tables a run writes, by the ending of their file names.
# ``presentations_flagged.csv`` is a table whose rows contradicted the
# session's item identity (docs/data.md): shared under its own name, never
# as the presentation table, and left out of the BIDS layout.
_TABLES = (
    "trials.csv",
    "events.csv",
    "frames.csv",
    "paradigm.csv",
    "presentations.csv",
    "presentations_flagged.csv",
)
_TEXT_SUFFIXES = frozenset({".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".md", ".txt", ""})
# The eye tracker's native recording, and the files the viewpixx backend
# writes beside it. Copied only on request, and never read.
_RECORDING_SUFFIXES = frozenset({".edf", ".asc", ".npz", ".npy", ".h5", ".hdf5", ".parquet"})


@dataclass(frozen=True)
class ExportOptions:
    """What an export keeps. The defaults take out everything listed in the
    module docstring; each option keeps one thing, for a lab that may share
    it (animal ids, say) and has decided to."""

    layout: Literal["alhazen", "bids"] = "alhazen"
    # Ages become ranges this many years wide; ``age_top`` and above is one
    # open range ("90+").
    age_bin_years: int = 5
    age_top: int = 90
    keep_subject_ids: bool = False
    keep_dates: bool = False
    include_journal: bool = False
    include_recordings: bool = False
    # More columns to drop from every table, beside IDENTIFYING_COLUMNS.
    drop_columns: tuple[str, ...] = ()
    # Only these subjects (original ids, without ``sub-``); None: all.
    subjects: tuple[str, ...] | None = None
    # Export where the file permissions cannot be checked (Windows): the
    # caller says the folders of ``out`` and the key are private.
    accept_unverified_permissions: bool = False

    def __post_init__(self) -> None:
        if self.layout not in ("alhazen", "bids"):
            raise ValueError(f"unknown export layout {self.layout!r} (alhazen or bids)")
        if self.age_bin_years < 1:
            raise ValueError("age_bin_years must be at least 1")
        if self.age_top < self.age_bin_years:
            raise ValueError("age_top must be at least one age bin")


REVIEW_NOTE = (
    "pseudonymized, not anonymous: the known identifiers were removed or coarsened, and "
    "not every identifier can be found. Read it before sharing it."
)


class ExportNotPublished(DataError):
    """The export was written but not moved to ``out``: the check found an
    identifier in it, or ``out`` was taken meanwhile. ``staging`` is the
    folder that holds it (owner-only where that is checked), for inspection;
    delete it afterwards."""

    def __init__(self, message: str, staging: Path) -> None:
        super().__init__(message)
        self.staging = staging


@dataclass
class ExportReport:
    """What an export wrote and what it left out (also ``export.json``)."""

    out: Path
    key_path: Path | None
    layout: str
    runs: int = 0
    subjects: int = 0
    files: int = 0
    omitted: dict[str, int] = field(default_factory=dict)
    dropped_columns: dict[str, int] = field(default_factory=dict)
    dropped_card_keys: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # False when the export ran where owner-only could not be checked.
    permissions_verified: bool = True


def coarse_age(age: Any, bin_years: int = 5, top: int = 90) -> str | None:
    """An age in years as a range ``bin_years`` wide ("20-24"), ``"<top>+"``
    at ``top`` or above; None for no age, or one that is not a number."""
    try:
        years = float(age)
    except (TypeError, ValueError):
        return None
    if years != years or years < 0:  # NaN, or nonsense
        return None
    if years >= top:
        return f"{top}+"
    low = int(years // bin_years) * bin_years
    high = min(low + bin_years - 1, top - 1)
    return f"{low}-{high}" if high > low else str(low)


# ----------------------------------------------------------------------
# Cleaning
# ----------------------------------------------------------------------


def _scrub(value: Any, *, keep_dates: bool) -> Any:
    """Copied metadata with paths, addresses and (unless kept) wall-clock
    times taken out of its strings, and ``_DROPPED_KEYS`` taken out whole."""
    if isinstance(value, dict):
        return {
            key: _scrub(item, keep_dates=keep_dates)
            for key, item in value.items()
            if str(key).lower() not in _DROPPED_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(item, keep_dates=keep_dates) for item in value]
    if isinstance(value, str):
        if _PATH.match(value):
            return PATH_REMOVED
        value = _ADDRESS.sub(ADDRESS_REMOVED, value)
        if not keep_dates:
            value = _DATETIME.sub(TIME_REMOVED, value)
    return value


def _mapping(value: Any) -> dict[str, Any]:
    """``value`` when it is a mapping, else an empty one."""
    return value if isinstance(value, dict) else {}


def _duration_s(card: dict[str, Any]) -> float | None:
    try:
        started = datetime.fromisoformat(card["started"])
        ended = datetime.fromisoformat(card["ended"])
    except (KeyError, TypeError, ValueError):
        return None
    return (ended - started).total_seconds()


def _read_card(run: RunFolder) -> dict[str, Any]:
    """The run's session.json; an empty card for a run from before there
    was one, or one that cannot be read (the report says)."""
    path = run.path / "session.json"
    try:
        card = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return card if isinstance(card, dict) else {}


def _clean_card(
    card: dict[str, Any],
    run: RunFolder,
    export_id: str,
    files: dict[str, str | None],
    options: ExportOptions,
    report: ExportReport,
) -> dict[str, Any]:
    kept = {key: card[key] for key in _CARD_KEYS if key in card}
    known = set(_CARD_KEYS) | {
        "subject",
        "experimenter",
        "date",
        "created",
        "started",
        "ended",
        "rig",
        "params_file",
        "command",
        "site",
        "files",
        "journal",
        "journal_error",
        "presentations",
    }
    for key in sorted(set(card) - known):
        if key not in report.dropped_card_keys:
            report.dropped_card_keys.append(key)
    if kept.get("status") == "failed":
        # A crash's reason is the exception's own words, which quote paths.
        kept.pop("status_reason", None)
    out = _scrub(kept, keep_dates=options.keep_dates)
    # What the folder says, for a run with no card (before 2.0).
    out.setdefault("task", run.task)
    out.setdefault("session", run.session)
    out.setdefault("run", run.run)
    subject = _mapping(card.get("subject"))
    out["subject"] = {
        "id": export_id,
        "initials": None,
        "age": None,
        "age_range": coarse_age(subject.get("age"), options.age_bin_years, options.age_top),
        "sex": subject.get("sex"),
    }
    declared = card.get("presentations")
    if isinstance(declared, dict):
        # The declaration and the item-to-code mapping; never where the
        # subject's exposure ledger is, which is a path on the rig.
        out["presentations"] = _scrub(
            {key: value for key, value in declared.items() if key != "ledger"},
            keep_dates=options.keep_dates,
        )
    out["experimenter"] = None
    if "site" in card:
        out["site"] = _clean_site(card["site"], options)
    out["duration_s"] = _duration_s(card)
    if options.keep_dates:
        for key in ("date", "created", "started", "ended"):
            if key in card:
                out[key] = card[key]
    out["files"] = files
    out["deidentified"] = {
        "by": "alhazen export",
        "alhazen": get_version(),
        "schema_version": EXPORT_SCHEMA_VERSION,
    }
    return out


def _clean_site(site: Any, options: ExportOptions) -> dict[str, Any] | None:
    """A session's recording site for sharing: the receptive field's centre
    and size, the area, and where the centre came from. The note is left
    out (free text an operator typed), and an RF-map file is named by its
    checksum only, never by its path."""
    record = _mapping(site)
    if not record:
        return None
    source = record.get("source")
    if isinstance(source, dict):
        source = {
            "rfmap": PATH_REMOVED,
            "sha256": source.get("sha256"),
            "channel": source.get("channel"),
        }
    return {
        "rf_center_dva": record.get("rf_center_dva"),
        "rf_size_dva": record.get("rf_size_dva"),
        "area": _scrub(record.get("area") or "", keep_dates=options.keep_dates),
        "note": None,
        "source": source,
    }


def _clean_snapshot(
    snapshot: dict[str, Any], run: RunFolder, export_id: str, options: ExportOptions
) -> dict[str, Any]:
    """The config that ran, without where it ran or who sat it: the rig
    (no data root, paths or addresses), the task's params, and the
    provenance (versions; no creation time unless dates are kept)."""
    config = _mapping(snapshot.get("config"))
    info = _mapping(config.get("info"))
    provenance = dict(snapshot.get("provenance") or {})
    if not options.keep_dates:
        provenance.pop("created", None)
    cleaned: dict[str, Any] = {
        "config": {
            "rig": _scrub(config.get("rig") or {}, keep_dates=options.keep_dates),
            "info": {
                "subject": export_id,
                "session": info.get("session", run.session),
                "run": info.get("run", run.run),
                "task_name": info.get("task_name", run.task),
                "seed": info.get("seed"),
                "initials": None,
            },
            "task_params": _scrub(config.get("task_params") or {}, keep_dates=options.keep_dates),
        },
        "provenance": _scrub(provenance, keep_dates=options.keep_dates),
    }
    for key in ("schema_version", "experiment_version"):
        if key in snapshot:
            cleaned[key] = snapshot[key]
    if "site" in snapshot:
        cleaned["site"] = _clean_site(snapshot["site"], options)
    return cleaned


def _clean_table(text: str, drop: frozenset[str], report: ExportReport) -> str:
    """A CSV table without its identifying columns, otherwise cell for cell."""
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        return text
    header = rows[0]
    gone = [i for i, name in enumerate(header) if name.strip().lower() in drop]
    if not gone:
        return text
    for i in gone:
        report.dropped_columns[header[i]] = report.dropped_columns.get(header[i], 0) + 1
    keep = [i for i in range(len(header)) if i not in gone]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([row[i] for i in keep if i < len(row)])
    return buffer.getvalue()


def _clean_journal(text: str, drop: frozenset[str]) -> str:
    """The journal with the same columns dropped from its trial rows. A line
    that is not JSON (a last line a crash cut short) is left out."""
    lines = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        row = entry.get("row") if isinstance(entry, dict) else None
        if isinstance(row, dict):
            entry["row"] = {k: v for k, v in row.items() if str(k).strip().lower() not in drop}
        lines.append(json.dumps(entry, separators=(",", ":")))
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------
# Export ids
# ----------------------------------------------------------------------


KEY_COLUMNS = ("subject", "export_id")
# The ids _assign_ids hands out: P001 to P999, then P1000 to P999999. ASCII
# digits only; a key holding any other id is not one of this module's.
_EXPORT_ID = re.compile(r"P(?:[0-9]{3}|[1-9][0-9]{3,5})")
EXPORT_ID_MAX = 999_999
# How long an export waits for another that holds the same key.
KEY_LOCK_WAIT_S = 600.0
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _is_export_id(text: str) -> bool:
    return _EXPORT_ID.fullmatch(text) is not None and int(text[1:]) > 0


def _modes_are_private() -> bool:
    """Whether a file mode says who can read a file here, so that
    owner-only can be set and checked. Not on Windows, where an ACL does."""
    return os.name == "posix"


def _owner_only(found: os.stat_result) -> bool:
    """Ours, and no access for the group or for others (a setgid bit a
    folder inherits gives nobody access)."""
    if sys.platform == "win32":
        return False
    return found.st_uid == os.geteuid() and not found.st_mode & 0o077


def _part(name: str) -> str:
    """``name`` as one folder or file name: not empty, no separator, not
    ``.`` or ``..``, no drive."""
    if (
        not name
        or name in (".", "..")
        or any(c in name for c in "/\\\0")
        or re.match(r"[A-Za-z]:", name)
    ):
        raise DataError(
            f"{name!r} cannot be a folder or file name of the export; nothing was written"
        )
    return name


def _under(base: Path, *parts: str) -> Path:
    """``base/parts...``, each part one name, and the result inside ``base``."""
    path = base.joinpath(*(_part(part) for part in parts))
    if not path.resolve().is_relative_to(base.resolve()):
        raise DataError(f"{path} would be outside the export; nothing was written there")
    return path


@contextlib.contextmanager
def _key_lock(key: Path) -> Iterator[None]:
    """Hold the key for one export: an OS lock on ``.<key name>.lock``
    beside it, waited for up to KEY_LOCK_WAIT_S. Between exports only
    (module docstring). The lock file is empty and is left in place."""
    key.parent.mkdir(parents=True, exist_ok=True)
    path = key.parent / f".{key.name}.lock"
    refused = DataError(
        f"the key's lock file {path} is not a file of yours that can be locked; it was left "
        "as it is and nothing was exported"
    )
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | _NOFOLLOW, 0o600)
    except OSError:
        raise refused from None
    with os.fdopen(fd, "r+b") as lock:
        opened = os.fstat(lock.fileno())
        if not stat.S_ISREG(opened.st_mode):
            raise refused
        if sys.platform != "win32" and opened.st_uid != os.geteuid():
            raise refused
        deadline = time.monotonic() + KEY_LOCK_WAIT_S
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise DataError(
                        f"another export has been using the key {key} for "
                        f"{KEY_LOCK_WAIT_S:.0f} s (lock {path}); nothing was exported. Export "
                        "again when it has finished."
                    ) from None
                time.sleep(0.05)
        try:
            try:
                found = os.lstat(path)
            except OSError:
                raise refused from None
            if (found.st_dev, found.st_ino) != (opened.st_dev, opened.st_ino):
                raise refused  # a link, or the file was replaced: not everyone's lock
            yield
        finally:
            if sys.platform == "win32":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


@dataclass(frozen=True)
class _Key:
    """The key file as this export found it: the mapping, and which file it
    was (None when there was none), to tell at writing that it is the same."""

    ids: dict[str, str]
    stamp: tuple[int, int, int, int] | None


def _stamp(found: os.stat_result) -> tuple[int, int, int, int]:
    return (found.st_dev, found.st_ino, found.st_mtime_ns, found.st_size)


def _check_key_place(key: Path, root: Path, *elsewhere: Path) -> None:
    """The key is not in the data root (only read), nor in the export or its
    staging folder (shared). Resolved, so a link does not get round it."""
    place = key.resolve()
    if place.is_relative_to(root.resolve()):
        raise DataError(f"the key file {key} would be inside the data root; keep it elsewhere")
    for folder in elsewhere:
        if place.is_relative_to(folder.resolve()):
            raise DataError(f"the key file {key} would be inside the export; keep it elsewhere")


def _read_key(key: Path) -> _Key:
    """The mapping an earlier export left at ``key``, or none when nothing
    is there. Anything there that is not a private key file is refused and
    not touched (module docstring)."""
    try:
        found = os.lstat(key)
    except FileNotFoundError:
        return _Key({}, None)
    if stat.S_ISLNK(found.st_mode):
        raise DataError(f"the key file {key} is a symbolic link; name the file itself")
    if not stat.S_ISREG(found.st_mode):
        raise DataError(f"the key path {key} is not a file; it was left as it is")
    fd = os.open(key, os.O_RDONLY | _NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        opened = os.fstat(f.fileno())
        if _stamp(opened) != _stamp(found) or not stat.S_ISREG(opened.st_mode):
            raise DataError(f"the key file {key} changed while it was being read; export again")
        if sys.platform != "win32":
            if opened.st_uid != os.geteuid():
                raise DataError(f"the key file {key} belongs to another user; it was not used")
            if opened.st_mode & 0o077:
                raise DataError(
                    f"the key file {key} can be read or written by other users (mode "
                    f"{stat.S_IMODE(opened.st_mode):04o}). It maps export ids back to subjects: "
                    f"make it private (chmod 600) and export again. It was not changed."
                )
        raw = f.read()
    not_a_key = DataError(
        f"{key} exists and is not an export key (a tab-separated "
        f"{' and '.join(KEY_COLUMNS)} table whose export ids are P001 to P{EXPORT_ID_MAX}). "
        "It was left as it is and nothing was exported; name another key file."
    )
    try:
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), delimiter="\t"))
    except (UnicodeDecodeError, csv.Error):
        raise not_a_key from None
    if not rows or tuple(rows[0]) != KEY_COLUMNS:
        raise not_a_key
    ids: dict[str, str] = {}
    for row in rows[1:]:
        if len(row) != 2 or not row[0] or not _is_export_id(row[1]) or row[0] in ids:
            raise not_a_key
        ids[row[0]] = row[1]
    if len(set(ids.values())) != len(ids):
        raise not_a_key
    return _Key(ids, _stamp(opened))


def _write_key(key: Path, ids: dict[str, str], before: _Key) -> None:
    """Write the mapping at ``key``, owner-only, whole or not at all: a
    private file beside it, then moved into place. Called with the key's
    lock held, so no other export is between its reading and its writing.

    A new key is hard-linked into place, which fails when anything is at
    the path; without hard links the key is not written. An existing key is
    replaced only if it is still the file that was read. That look and the
    replacement are two steps: a program that ignores the lock and writes
    the key between them is written over (module docstring)."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
    writer.writerow(KEY_COLUMNS)
    writer.writerows(sorted(ids.items()))
    key.parent.mkdir(parents=True, exist_ok=True)
    draft = key.parent / f".{key.name}.{secrets.token_hex(8)}.tmp"
    _create_private(draft, buffer.getvalue())
    try:
        if before.stamp is None:
            try:
                os.link(draft, key)  # refuses when anything is at the key's path
            except FileExistsError:
                raise DataError(
                    f"{key} appeared while the export ran; it was left as it is and the key "
                    "was not written. Export again."
                ) from None
            except OSError as error:  # a filesystem without hard links
                raise DataError(
                    f"the key cannot be created at {key} without the chance of writing over "
                    f"a file that appears there ({error}); nothing was written there and "
                    "the export was not published. Keep the key on a filesystem with hard "
                    "links."
                ) from None
        else:

            def unchanged() -> None:
                try:
                    now = _stamp(os.lstat(key))
                except FileNotFoundError:
                    now = None
                if now != before.stamp:
                    raise DataError(
                        f"the key file {key} changed while the export ran; it was left as it "
                        "is and the key was not written. Export again."
                    )

            # Looked at again before every try: a spreadsheet that held the key
            # on Windows may have saved it before letting go.
            replace_file(draft, key, check=unchanged)
    finally:
        draft.unlink(missing_ok=True)


def _create_private(path: Path, text: str) -> None:
    """A new owner-only file holding ``text``; FileExistsError if anything,
    a link included, is at ``path``."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        if sys.platform != "win32":
            os.fchmod(f.fileno(), 0o600)  # whatever the umask
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _publish(staging: Path, out: Path, kept: str) -> None:
    """Move the finished tree to ``out``. A rename: it takes the place of
    nothing but a missing or empty folder, and fails otherwise."""
    try:
        os.rename(staging, out)
        return
    except OSError:
        pass
    if os.name == "nt" and out.is_dir() and not out.is_symlink():
        try:  # Windows does not rename onto a folder, even an empty one
            out.rmdir()  # only an empty one
            os.rename(staging, out)
            return
        except OSError:
            pass
    raise ExportNotPublished(
        f"{out} was taken while the export ran, and was left as it is. The export is "
        f"complete at {staging} ({kept}): move it yourself, or delete it and export again.",
        staging,
    )


def _assign_ids(
    subjects: list[str],
    known: dict[str, str],
    shuffle: Callable[[list[str]], None],
) -> dict[str, str]:
    """An export id for every subject: the key file's for one it knows, the
    next unused ``P<n>`` for the rest, handed out in shuffled order so the id
    says nothing about the original's place in the list."""
    ids = {s: known[s] for s in subjects if s in known}
    new = [s for s in subjects if s not in known]
    shuffle(new)
    used = {int(value[1:]) for value in known.values()}
    number = 0
    for subject in new:
        number += 1
        while number in used:
            number += 1
        if number > EXPORT_ID_MAX:
            raise DataError(f"the key holds every export id up to P{EXPORT_ID_MAX}")
        used.add(number)
        ids[subject] = f"P{number:03d}"
    return ids


def _bids_label(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text)


# ----------------------------------------------------------------------
# The export
# ----------------------------------------------------------------------


def export_deidentified(
    data_root: Path | str,
    out: Path | str,
    *,
    key_path: Path | str | None = None,
    options: ExportOptions | None = None,
    shuffle: Callable[[list[str]], None] | None = None,
) -> ExportReport:
    """Write a pseudonymized copy of ``data_root`` at ``out`` and return what
    was written and left out (module docstring). ``data_root`` is only read.

    The copy is pseudonymized, not anonymous: read it before sharing it.

    ``out`` must not exist, or be an empty folder; it is created owner-only,
    and where that cannot be checked the export is refused unless
    ``options.accept_unverified_permissions``.
    ``key_path`` is where the original-to-export id mapping is written (and
    read from, when a key is there already); it must not be inside ``out``
    or ``data_root``, and what is there must be a private key file or
    nothing. Exports sharing a key wait for each other. It defaults to
    ``<out>-key.tsv`` beside ``out``; with ``keep_subject_ids`` there is no
    key. ``shuffle`` orders the subjects new to the key (a test's; by default
    the system's random source).

    Raises DataError when there is nothing to export, ``out`` is in use, the
    key's path holds something that is not a private key, or two subjects
    would share an export id; ExportNotPublished (a DataError) when the
    check finds an identifier in what was written or ``out`` was taken
    meanwhile, with the tree left in the staging folder it names.
    """
    options = options or ExportOptions()
    root, out = Path(data_root), Path(out)
    private = _modes_are_private()
    if not private and not options.accept_unverified_permissions:
        raise DataError(
            "this system has no file modes to make the export and its key owner-only, and "
            "nothing here checks its access lists; nothing was written. Export on Linux or "
            "macOS, or, having made the folders of the export and of the key private "
            "yourself, say so (accept_unverified_permissions; "
            "--accept-unverified-permissions)."
        )
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        raise DataError(f"{out} exists and is not an empty folder; the export writes a new one")
    if out.resolve().is_relative_to(root.resolve()):
        raise DataError(f"{out} is inside the data root {root}; export to a folder outside it")
    runs = [
        run
        for run in find_runs(root)
        if options.subjects is None or run.subject in options.subjects
    ]
    if not runs:
        raise DataError(f"no run to export under {root}")
    subjects = sorted({run.subject for run in runs})
    with contextlib.ExitStack() as held:
        key: Path | None = None
        known = _Key({}, None)
        if options.keep_subject_ids:
            ids = {s: (_bids_label(s) if options.layout == "bids" else s) for s in subjects}
        else:
            key = Path(key_path) if key_path is not None else out.parent / f"{out.name}-key.tsv"
            _check_key_place(key, root, out)
            _read_key(key)  # refuses a path that is not a key before anything is created
            held.enter_context(_key_lock(key))
            known = _read_key(key)
            ids = _assign_ids(subjects, known.ids, shuffle or secrets.SystemRandom().shuffle)
        if len(set(ids.values())) != len(ids) or not all(ids.values()):
            raise DataError(
                "two subjects would share an export id (or one would have none): "
                + ", ".join(f"{s} -> {ids[s]!r}" for s in subjects)
            )
        for run in runs:  # every name made from the data, before anything is written
            _run_place(run, ids[run.subject])

        # A folder of this call's own (owner-only, a new random name): nothing
        # that was there before is written into, and nothing but it is removed.
        out.parent.mkdir(parents=True, exist_ok=True)
        partial = Path(tempfile.mkdtemp(prefix=f"{out.name}.", suffix=".partial", dir=out.parent))
        try:
            if private and not _owner_only(os.lstat(partial)):
                raise DataError(
                    f"the export's own folder could not be made owner-only in {out.parent}; "
                    "nothing was exported"
                )
            return _write_export(
                root, out, partial, runs, subjects, ids, key, known, options, private
            )
        except ExportNotPublished:
            raise  # kept, for inspection
        except BaseException:
            shutil.rmtree(partial, ignore_errors=True)
            raise


def _write_export(
    root: Path,
    out: Path,
    partial: Path,
    runs: list[RunFolder],
    subjects: list[str],
    ids: dict[str, str],
    key: Path | None,
    known: _Key,
    options: ExportOptions,
    private: bool,
) -> ExportReport:
    """Write the tree in ``partial``, check it, write the key, publish."""
    report = ExportReport(
        out=out, key_path=key, layout=options.layout, permissions_verified=private
    )
    kept = "owner-only" if private else "its permissions were not checked"
    tree = partial / "sourcedata" / "alhazen" if options.layout == "bids" else partial
    tree.mkdir(parents=True, exist_ok=True)
    drop = frozenset(IDENTIFYING_COLUMNS | {c.strip().lower() for c in options.drop_columns})

    cards: list[tuple[RunFolder, dict[str, Any], dict[str, Any], Path]] = []
    for run in runs:
        card = _read_card(run)
        if not card:
            report.warnings.append(
                f"{_export_run_name(run, ids)}: no readable session.json; its card holds only "
                "what the folder names say"
            )
        run_dir, cleaned = _export_run(run, card, ids[run.subject], tree, drop, options, report)
        cards.append((run, card, cleaned, run_dir))
    report.runs = len(cards)
    report.subjects = len(subjects)

    participants = _participants(root, subjects, ids, cards, options)
    _write_tsv(tree / "participants.tsv", participants)
    if options.layout == "bids":
        _write_bids(partial, cards, participants, options)

    forbidden, cautions = _identifiers(root, subjects, cards, options)
    report.warnings.extend(
        f"{path}: {what} occur as a word in it; check that file"
        for path, what in _find(partial, cautions, whole_word=True)
    )
    report.files = sum(1 for path in partial.rglob("*") if path.is_file()) + 1
    (partial / REPORT_NAME).write_text(
        json.dumps(_report_json(report, options), indent=2) + "\n", encoding="utf-8"
    )
    # Last, over everything written, the report included.
    leaks = _find(partial, forbidden)
    if leaks:
        listed = "; ".join(f"{path} holds {what}" for path, what in leaks[:10])
        raise ExportNotPublished(
            f"the export was refused: an identifier is still in what was written ({listed}). "
            f"Nothing was written to {out}; the tree is at {partial} ({kept}) for "
            "inspection: delete it when you have looked. Drop the column that holds it "
            "(drop_columns) or leave the subject out, then export again.",
            partial,
        )
    if key is not None:
        _check_key_place(key, root, out, partial)
        _write_key(key, {**known.ids, **ids}, known)
    _publish(partial, out, kept)
    return report


def _export_run_name(run: RunFolder, ids: dict[str, str]) -> str:
    version = f"v{run.experiment_version}/" if run.experiment_version else ""
    return f"{version}sub-{ids[run.subject]}/ses-{run.session:03d}/run-{run.run:02d}"


def _run_place(run: RunFolder, export_id: str) -> tuple[list[str], str]:
    """The run's folders under the export's tree, and the stem of its file
    names. Each is checked to be one name (``_part``): they are made from
    the data root's folder names and the key."""
    folders = [naming.version_dirname(run.experiment_version)] if run.experiment_version else []
    folders += [
        naming.subject_dirname(export_id),
        naming.session_dirname(run.session),
        naming.run_dirname(run.run, run.task) if run.task else f"run-{run.run:02d}",
    ]
    base = (
        f"{naming.subject_dirname(export_id)}_{naming.session_dirname(run.session)}"
        f"_run-{run.run:02d}"
    )
    return [_part(folder) for folder in folders], _part(base)


def _export_run(
    run: RunFolder,
    card: dict[str, Any],
    export_id: str,
    tree: Path,
    drop: frozenset[str],
    options: ExportOptions,
    report: ExportReport,
) -> tuple[Path, dict[str, Any]]:
    """One run's cleaned folder under ``tree``, in the data root's own
    layout; returns it and its cleaned card."""
    folders, base = _run_place(run, export_id)
    run_dir = _under(tree, *folders)
    run_dir.mkdir(parents=True)
    files: dict[str, str | None] = {"snapshot": None, "manifest": "manifest.yaml"}

    def omit(kind: str) -> None:
        report.omitted[kind] = report.omitted.get(kind, 0) + 1

    for path in sorted(run.path.iterdir()):
        name = path.name
        if path.is_dir():
            omit(f"{name}/")
            continue
        table = next((t for t in _TABLES if name.endswith(f"_{t}")), None)
        if table is not None:
            text = _clean_table(path.read_text(encoding="utf-8-sig"), drop, report)
            _under(run_dir, f"{base}_{table}").write_text(text, encoding="utf-8", newline="")
            files[table.split(".")[0]] = f"{base}_{table}"
        elif name.endswith("_data-quality.json"):
            quality = _scrub(
                json.loads(path.read_text(encoding="utf-8")), keep_dates=options.keep_dates
            )
            _under(run_dir, f"{base}_data-quality.json").write_text(
                json.dumps(quality, indent=2) + "\n", encoding="utf-8"
            )
        elif name.endswith("_journal.jsonl"):
            if options.include_journal:
                _under(run_dir, f"{base}_journal.jsonl").write_text(
                    _clean_journal(path.read_text(encoding="utf-8"), drop), encoding="utf-8"
                )
                files["journal"] = f"{base}_journal.jsonl"
            else:
                omit("journal")
        elif name == "config_snapshot.yaml":
            snapshot = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            (run_dir / name).write_text(
                yaml.safe_dump(_clean_snapshot(snapshot, run, export_id, options), sort_keys=False),
                encoding="utf-8",
            )
            files["snapshot"] = name
        elif path.suffix.lower() in _RECORDING_SUFFIXES:
            if options.include_recordings:
                shutil.copyfile(path, _under(run_dir, f"{base}{path.suffix.lower()}"))
                report.warnings.append(
                    f"{run_dir.relative_to(tree).as_posix()}/{base}{path.suffix.lower()}: the "
                    "eye tracker's recording was copied as it is and was not read; it can hold "
                    "its own date, and whatever messages the session sent"
                )
            else:
                omit(f"recording ({path.suffix.lower()})")
        elif name in ("session.json", "manifest.yaml"):
            continue  # written new, below
        else:
            omit(name if "_" not in name or name.startswith("rig") else name.rsplit("_", 1)[-1])

    cleaned = _clean_card(card, run, export_id, files, options, report)
    if run.experiment_version and "experiment" not in cleaned:
        cleaned["experiment"] = {"version": run.experiment_version}
    (run_dir / "session.json").write_text(
        json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    write_manifest(run_dir, run_dir / "manifest.yaml", experiment_version=run.experiment_version)
    return run_dir, cleaned


def _participants(
    root: Path,
    subjects: list[str],
    ids: dict[str, str],
    cards: list[tuple[RunFolder, dict[str, Any], dict[str, Any], Path]],
    options: ExportOptions,
) -> list[dict[str, str]]:
    """The export's registry: id, age range and sex, nothing a lab added by
    hand. Age and sex from the data root's registry, else from the
    subject's first run that says."""
    registry: dict[str, dict[str, str]] = {}
    path = participants_path(root)
    if path.exists():
        with path.open(newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                registry[row.get("participant_id") or ""] = row
    rows = []
    for subject in sorted(subjects, key=lambda s: ids[s]):
        recorded = registry.get(naming.subject_dirname(subject), {})
        age: Any = recorded.get("age") or None
        sex: Any = recorded.get("sex") or None
        for run, card, _cleaned, _dir in cards:
            said = _mapping(card.get("subject"))
            if run.subject == subject:
                age = age if age not in (None, "") else said.get("age")
                sex = sex if sex not in (None, "") else said.get("sex")
        rows.append(
            {
                "participant_id": naming.subject_dirname(ids[subject]),
                "age_range": coarse_age(age, options.age_bin_years, options.age_top) or "n/a",
                "sex": str(sex) if sex not in (None, "", "prefer_not_to_say") else "n/a",
            }
        )
    return rows


def _write_tsv(path: Path, rows: list[dict[str, str]]) -> None:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(
        buffer, fieldnames=list(rows[0]) if rows else [], delimiter="\t", lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="")


# ----------------------------------------------------------------------
# The check
# ----------------------------------------------------------------------


def _identifiers(
    root: Path,
    subjects: list[str],
    cards: list[tuple[RunFolder, dict[str, Any], dict[str, Any], Path]],
    options: ExportOptions,
) -> tuple[dict[str, str], dict[str, str]]:
    """(what must not be in the export, what is only worth a warning), each
    token with what it is, said without repeating the token."""
    forbidden: dict[str, str] = {str(root.resolve()): "the data root's path"}
    cautions: dict[str, str] = {}
    if not options.keep_subject_ids:
        for subject in subjects:
            forbidden[naming.subject_dirname(subject)] = "an original subject id"
    for _run, card, _cleaned, _dir in cards:
        who = card.get("experimenter")
        if isinstance(who, dict):
            for key in ("name", "id"):
                if isinstance(who.get(key), str) and len(who[key].strip()) >= 3:
                    forbidden[who[key].strip()] = f"an experimenter's {key}"
        initials = _mapping(card.get("subject")).get("initials")
        if isinstance(initials, str) and len(initials.strip()) >= 2:
            cautions[initials.strip()] = "a subject's initials"
    return forbidden, cautions


def _find(tree: Path, tokens: dict[str, str], *, whole_word: bool = False) -> list[tuple[str, str]]:
    """(file, what was found) for every text file under ``tree`` holding one
    of ``tokens`` — in its contents or in its own path."""
    if not tokens:
        return []
    patterns = {
        token: re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])"
            if whole_word
            else re.escape(token)
        )
        for token in tokens
    }
    found: list[tuple[str, str]] = []
    for path in sorted(tree.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(tree).as_posix()
        text = relative
        if path.suffix.lower() in _TEXT_SUFFIXES:
            text += "\n" + path.read_text(encoding="utf-8", errors="replace")
        for token, pattern in patterns.items():
            if pattern.search(text):
                found.append((relative, tokens[token]))
    return found


def _report_json(report: ExportReport, options: ExportOptions) -> dict[str, Any]:
    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "written_by": {"name": "alhazen export", "version": get_version()},
        "status": REVIEW_NOTE,
        "permissions": (
            "written owner-only (file modes, checked)"
            if report.permissions_verified
            else "not checked: this system has no file modes, and the export was run with "
            "accept_unverified_permissions"
        ),
        "layout": report.layout,
        "runs": report.runs,
        "subjects": report.subjects,
        "options": {
            "age_bin_years": options.age_bin_years,
            "age_top": options.age_top,
            "keep_subject_ids": options.keep_subject_ids,
            "keep_dates": options.keep_dates,
            "include_journal": options.include_journal,
            "include_recordings": options.include_recordings,
        },
        "removed": [
            "subject ids (replaced by export ids)" if not options.keep_subject_ids else None,
            "initials",
            "experimenter",
            "command line",
            "file paths and network addresses",
            "wall-clock dates and times" if not options.keep_dates else None,
            "exact ages (coarsened to a range)",
        ],
        "omitted_files": dict(sorted(report.omitted.items())),
        "dropped_columns": dict(sorted(report.dropped_columns.items())),
        "session_json_keys_left_out": sorted(report.dropped_card_keys),
        "warnings": report.warnings,
        "not_checked": [
            "free text in a task's own columns and in event payloads",
            "whether the measurements themselves identify a person",
            "anything inside an eye tracker's own recording, when one was included",
        ],
    }


# ----------------------------------------------------------------------
# BIDS
# ----------------------------------------------------------------------

_BIDS_README = """\
This dataset was written by `alhazen export --layout bids`.

It holds behavioural data only: for each run, the trials table
(`*_beh.tsv`) and the events table (`*_events.tsv`), with their sidecars.
All times are seconds on the alhazen session clock, a software clock: an
event's `onset` is the time alhazen stamped it with (the display flip's
software timestamp for a stimulus event, the moment the session recorded
it for an operator or session event). They are not hardware-measured
onsets.

Eye-tracking samples, frame intervals and the full configuration are not
converted to BIDS. The pseudonymized alhazen run folders they come from
are under `sourcedata/alhazen/`, with `export.json` saying what was
removed, left out and not checked.
"""


def _write_bids(
    root: Path,
    cards: list[tuple[RunFolder, dict[str, Any], dict[str, Any], Path]],
    participants: list[dict[str, str]],
    options: ExportOptions,
) -> None:
    """The BIDS files over the cleaned run folders: dataset description,
    participants, and each run's ``beh`` and ``events`` tables as TSV."""
    names = sorted(
        {str((card.get("experiment") or {}).get("name") or "") for _, card, _, _ in cards}
    )
    (root / "dataset_description.json").write_text(
        json.dumps(
            {
                "Name": " / ".join(n for n in names if n) or "alhazen export",
                "BIDSVersion": BIDS_VERSION,
                "DatasetType": "raw",
                "GeneratedBy": [{"Name": "alhazen", "Version": get_version()}],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "README").write_text(_BIDS_README, encoding="utf-8")
    # The export's own report is not a BIDS file. Nor are the presentation
    # tables of a run that has one: BIDS has no suffix for them.
    ignored = [REPORT_NAME]
    if any(any(run_dir.glob("*_presentations.csv")) for _, _, _, run_dir in cards):
        ignored += ["*_presentations.tsv", "*_presentations.json"]
    (root / ".bidsignore").write_text("".join(f"{name}\n" for name in ignored), encoding="utf-8")
    _write_tsv(root / "participants.tsv", participants)
    (root / "participants.json").write_text(
        json.dumps(
            {
                "age_range": {
                    "Description": "Age in years, coarsened to a range "
                    f"{options.age_bin_years} years wide; {options.age_top}+ is open-ended"
                },
                "sex": {"Description": "Sex as recorded for the session"},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    versions = {run.experiment_version for run, _, _, _ in cards}
    for run, _card, cleaned, run_dir in cards:
        subject = cleaned["subject"]["id"]
        entities = [f"sub-{subject}", f"ses-{run.session:03d}"]
        entities.append(f"task-{_bids_label(run.task or 'task') or 'task'}")
        if len(versions) > 1:
            # Run numbers count within an experiment version, so two
            # versions can hold the same subject, session and run.
            entities.append(f"acq-v{_bids_label(run.experiment_version or 'pre2')}")
        entities.append(f"run-{run.run:02d}")
        stem = "_".join(entities)
        beh = _under(root, f"sub-{subject}", f"ses-{run.session:03d}", "beh")
        beh.mkdir(parents=True, exist_ok=True)
        sidecar = {
            "TaskName": run.task or "task",
            "ExperimentVersion": run.experiment_version,
            "AlhazenSession": cleaned,
        }
        trials = next(iter(sorted(run_dir.glob("*_trials.csv"))), None)
        if trials is not None:
            columns = _csv_to_tsv(trials, _under(beh, f"{stem}_beh.tsv"))
            _under(beh, f"{stem}_beh.json").write_text(
                json.dumps(
                    {**sidecar, **{name: _column_description(name) for name in columns}},
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        shown = next(iter(sorted(run_dir.glob("*_presentations.csv"))), None)
        if shown is not None:
            columns = _csv_to_tsv(shown, _under(beh, f"{stem}_presentations.tsv"))
            _under(beh, f"{stem}_presentations.json").write_text(
                json.dumps(
                    {
                        name: {"Description": _PRESENTATION_DESCRIPTIONS.get(name, "")}
                        for name in columns
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        events = next(iter(sorted(run_dir.glob("*_events.csv"))), None)
        if events is not None:
            _events_to_tsv(events, _under(beh, f"{stem}_events.tsv"))
            _under(beh, f"{stem}_events.json").write_text(
                json.dumps(
                    {
                        "onset": {
                            "Description": "Seconds on the alhazen session clock when the event "
                            "was stamped: the display flip's software timestamp for a stimulus "
                            "event, the moment the session recorded it otherwise. A software "
                            "time, not a hardware-measured onset",
                            "Units": "s",
                        },
                        "duration": {"Description": "Not recorded (n/a): events are instants"},
                        "trial_type": {"Description": "The alhazen event name"},
                        "trial_index": {"Description": "The trial the event belongs to"},
                        "payload_json": {"Description": "The event's payload, as JSON"},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )


_PRESENTATION_DESCRIPTIONS = {
    "trial_index": "The trial the item was shown in",
    "attempt": "How many times the trial's condition had been served, this one included",
    "presentation": "Position of the item within the trial, from 1",
    "item": "The item's id within its stimulus set",
    "code": "The item's integer code in this session (0: no item)",
    "role": "What the item was in the trial, in the task's words",
    "onset_s": "Session clock at the flip that showed the item (a software time), s",
    "offset_s": "Session clock at the flip that removed it; n/a if none was stamped, s",
    "onset_frame": "The trial's flip (from 0) that showed the item",
    "offset_frame": "The trial's flip that removed it",
    "n_frames": "Frame intervals while the item was up",
    "n_dropped": "Of those, the intervals the frame log marks as dropped",
    "gaze_x_dva": "Mean horizontal gaze of the valid samples while it was up, degrees",
    "gaze_y_dva": "Mean vertical gaze of the valid samples while it was up, degrees",
    "gaze_max_dev_dva": "Largest distance of a valid sample from the fixation position, degrees",
    "gaze_n_missing": "Frames while it was up whose gaze input held no sample",
    "lag_s": "Time since this item's previous offset in the session, s",
    "lag_presentations": "Presentations since this item's previous offset in the session",
    "n_before_session": "The subject's presentations of the item before this session",
    "n_in_session": "Presentations of the item earlier in this session",
    "trial_outcome": "The trial's outcome",
    "trial_completed": "Whether the trial completed",
}


def _tsv_cell(value: str) -> str:
    return "n/a" if value == "" else value.replace("\t", " ").replace("\n", " ")


def _write_rows(path: Path, rows: Iterable[list[str]]) -> None:
    path.write_text(
        "".join("\t".join(_tsv_cell(cell) for cell in row) + "\n" for row in rows),
        encoding="utf-8",
        newline="",
    )


def _csv_to_tsv(source: Path, target: Path) -> list[str]:
    """Write ``source`` as TSV and return its column names."""
    with source.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    _write_rows(target, rows)
    return rows[0] if rows else []


_COLUMN_DESCRIPTIONS = {
    "trial_index": "The trial's number in the session, counting every attempt",
    "attempt": "How many times this trial's condition has been served, this one included",
    "outcome": "How the trial ended, as the task names it",
    "completed": "Whether the trial reached an outcome that counts as completed",
    "success": "Whether the outcome counts as a success",
    "fault": "The system fault the trial was flagged with, or none",
    "experiment_version": "The version of the experiment that ran the trial",
}


def _column_description(name: str) -> dict[str, str]:
    """A trials column for the BIDS sidecar: what alhazen knows of its own
    columns, and for a task's own, where its definition is."""
    if name in _COLUMN_DESCRIPTIONS:
        return {"Description": _COLUMN_DESCRIPTIONS[name]}
    if name.startswith("t_"):
        return {
            "Description": f"When the {name[2:].upper()} event was stamped, on the alhazen "
            "session clock: a software timestamp, not a hardware-measured onset",
            "Units": "s",
        }
    return {
        "Description": "A column the task or the session wrote; see the experiment's own "
        "documentation and sourcedata/alhazen (config_snapshot.yaml)"
    }


def _events_to_tsv(source: Path, target: Path) -> None:
    with source.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    extra = [c for c in (rows[0] if rows else {}) if c not in ("t", "event", "trial_index")]
    out = [["onset", "duration", "trial_type", "trial_index", *extra]]
    for row in rows:
        out.append(
            [row.get("t") or "", "", row.get("event") or "", row.get("trial_index") or ""]
            + [row.get(c) or "" for c in extra]
        )
    _write_rows(target, out)
