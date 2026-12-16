"""The exposure ledger: what each subject has been shown, across sessions.

One SQLite file beside the subject registry, at the data root::

    <data_root>/participants.tsv
    <data_root>/exposure/exposure.sqlite3
    <data_root>/exposure/csv/exposure.csv            one row per subject and item
    <data_root>/exposure/csv/exposure_sessions.csv   one row per session and item
    <data_root>/exposure/backups/

A subject is the registry's ``participant_id``. An item is its id together
with the name of its image set and, when the set knows it, the checksum of
its file: an item whose file changed is a different picture, and is counted
apart.

The ledger keeps what each session contributed and derives the totals from
that, so recording is idempotent per session id: a session recorded twice
changes nothing, and a run recovered a week later (session/recover.py) is
added then. What it counts is the run's presentation table
(data/presentations.py) — every item that reached the screen, interrupted
trials included.

It is written only for real data: a ``run`` or ``training`` session with no
stand-in device and not a rehearsal (``exposure_refusal``). A simulated,
test or rehearsal session can read it and never writes it; demo and movie
modes run no session at all.

Conventions are the people registry's (cli/people.py): the schema version is
SQLite's ``user_version``; a file from a newer alhazen is refused, with
nothing changed; a file from an older one is upgraded after a backup into
``backups/``, and not at all if the backup cannot be written; the CSV copies
are rewritten atomically after every write and are copies, never read back.
An alhazen from before the ledger does not look inside ``exposure/``.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alhazen.data.atomic import replace_atomically
from alhazen.data.presentations import (
    FLAGGED_SUFFIX,
    PRESENTATIONS_SUFFIX,
    PresentationEvents,
    check_presentation_events,
    check_presentation_rows,
    read_presentations,
)
from alhazen.errors import DataError

SCHEMA_VERSION = 1
DIRECTORY_NAME = "exposure"
DATABASE_NAME = "exposure.sqlite3"
BUSY_TIMEOUT_MS = 10_000

# The modes whose sessions have a real subject looking at the screen.
WRITING_MODES = frozenset({"run", "training"})

TOTAL_COLUMNS = (
    "subject",
    "image_set",
    "item",
    "checksum",
    "n_presentations",
    "total_s",
    "first_date",
    "last_date",
    "n_sessions",
    "sessions",
)
SESSION_COLUMNS = (
    "session_id",
    "subject",
    "date",
    "recorded",
    "image_set",
    "item",
    "checksum",
    "n_presentations",
    "total_s",
)

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    date TEXT NOT NULL,
    recorded TEXT NOT NULL,
    n_presentations INTEGER NOT NULL
);
CREATE TABLE exposures (
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    subject TEXT NOT NULL,
    image_set TEXT NOT NULL,
    item TEXT NOT NULL,
    checksum TEXT NOT NULL DEFAULT '',
    n_presentations INTEGER NOT NULL,
    total_s REAL NOT NULL,
    PRIMARY KEY (session_id, image_set, item, checksum)
);
CREATE INDEX exposures_by_subject ON exposures (subject, image_set, item)
"""

# Schema step -> the statements that bring a file one version up to it.
# Version 1 is the first; a later version adds its step here.
_MIGRATIONS: dict[int, tuple[str, ...]] = {}


class ExposureError(DataError):
    """The exposure ledger cannot be read or written as asked."""


class ExposureRefused(ExposureError):
    """The run is not real data, and the ledger records only real data."""


@dataclass(frozen=True)
class ExposureView:
    """What one subject had seen of this session's items when it began.

    Handed to a task as ``setup.exposure``, read once before the first
    trial and not changed by the session itself. ``available`` is False
    when there was no ledger to read: every count is then 0 and the
    presentation table's ``n_before_session`` is left empty.

    An item is the image, not the id: its set, its id and, when known, its
    file's checksum. ``count`` is of that exact key, so the same id in
    another set, or other bytes under the same set and id, are another
    item and are not counted. What the ledger cannot tell apart is kept
    apart too: presentations of the same set and id where one side's
    checksum is not known (this session's, or the recording session's) are
    ``unverified`` — possibly this image, never counted as it, and enough
    to keep the item out of ``novel``.
    """

    subject: str = ""
    image_set: str = ""
    available: bool = False
    # item id -> (set name, checksum or "") of this session's items; an id
    # not named is in ``image_set`` with no known checksum.
    _identity: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    # The subject's ledger rows: (set name, item id, checksum, presentations).
    _rows: tuple[tuple[str, str, str, int], ...] = ()

    def identity(self, item: str) -> tuple[str, str]:
        """The (set name, checksum) ``item`` is looked up under; the
        checksum is "" when this session does not know it."""
        return self._identity.get(item, (self.image_set, ""))

    def _split(self, item: str) -> tuple[int, int, int]:
        """(exact, unverified, other versions) presentations of ``item``."""
        image_set, checksum = self.identity(item)
        exact = unverified = other = 0
        for row_set, row_item, row_checksum, n in self._rows:
            if row_item != item or row_set != image_set:
                continue
            if row_checksum == checksum:
                exact += n
            elif not row_checksum or not checksum:
                unverified += n
            else:
                other += n
        return exact, unverified, other

    def count(self, item: str) -> int:
        """How many times the subject was shown this item — this set, id
        and checksum — before this session."""
        return self._split(item)[0]

    def unverified(self, item: str) -> int:
        """Presentations of this set and id that may or may not have been
        this image: recorded without a checksum when this session knows
        one, or with one when this session knows none."""
        return self._split(item)[1]

    def other_versions(self, item: str) -> int:
        """Presentations of this set and id under another known checksum:
        a different image, reported and never counted."""
        return self._split(item)[2]

    def counts(self) -> dict[str, int]:
        """Every item id the subject has seen as this session's item -> its
        ``count``. Ids seen only under another set or checksum are absent."""
        found = {item: self.count(item) for _, item, _, _ in self._rows}
        return {item: n for item, n in sorted(found.items()) if n}

    def novel(self, items: Iterable[str]) -> list[str]:
        """Those of ``items`` the subject has certainly never been shown, in
        order: no counted presentation and no unverified one."""
        return [item for item in items if not self.count(item) and not self.unverified(item)]

    def familiar(self, items: Iterable[str], at_least: int = 1) -> list[str]:
        """Those of ``items`` shown ``at_least`` times or more, in order.
        Unverified presentations do not make an item familiar."""
        return [item for item in items if self.count(item) >= at_least]


def exposure_refusal(card: Mapping[str, Any]) -> str | None:
    """Why the run this session.json describes must not be written to the
    ledger, or None when it is real data.

    The rule every real-data decision uses: only a mode that drives a real
    subject (``run``, ``training``), with no device a stand-in
    (``simulated`` null) and not a rehearsal.
    """
    mode = card.get("mode")
    if mode not in WRITING_MODES:
        return (
            f"its mode is {mode!r}: only run and training sessions show items to a real "
            "subject, and the exposure ledger records nothing else"
        )
    simulated = card.get("simulated")
    if simulated:
        devices = ", ".join(simulated.get("devices") or ()) if isinstance(simulated, dict) else ""
        return (
            f"it is a rehearsal (stand-in devices: {devices or 'yes'}): the exposure ledger "
            "records only real data"
        )
    presentations = card.get("presentations")
    ledger = presentations.get("ledger") if isinstance(presentations, dict) else None
    if isinstance(ledger, dict) and ledger.get("write") is False:
        return str(ledger.get("reason") or "its session was not one that records exposure")
    return None


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def session_id_of(card: Mapping[str, Any]) -> str:
    """The run's identity in the ledger, from its session.json: experiment
    version, subject, session, run, task and date, and the training stage
    for a training run (whose runs are numbered apart from the
    experiment's)."""
    experiment = _mapping(card.get("experiment"))
    subject = _mapping(card.get("subject"))
    training = _mapping(card.get("training")) or None
    prefix = ""
    if training is not None:
        prefix = f"training-{training.get('ladder')}-{training.get('stage')}/"
    return (
        f"{prefix}v{experiment.get('version')}/sub-{subject.get('id')}/"
        f"ses-{int(card.get('session') or 0):03d}/run-{int(card.get('run') or 0):02d}/"
        f"task-{card.get('task')}/{card.get('date')}"
    )


def _iso_date(stamp: Any) -> str:
    text = str(stamp or "")
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


class ExposureLedger:
    """The ledger under ``<data_root>/exposure``.

    Constructing one touches nothing: reading a ledger that does not exist
    answers as an empty one and creates no file. The file, its folders and
    the CSV copies appear with the first ``record_session``.
    """

    def __init__(self, data_root: Path | str) -> None:
        self.directory = Path(data_root) / DIRECTORY_NAME
        self.path = self.directory / DATABASE_NAME
        self.csv_dir = self.directory / "csv"
        self.backup_dir = self.directory / "backups"
        # Set when a write upgraded the file: from, to and the backup taken.
        self.upgraded: dict[str, Any] | None = None

    def exists(self) -> bool:
        return self.path.is_file()

    # -- the database ---------------------------------------------------------

    @contextlib.contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA synchronous = FULL")
            db.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            yield db
        finally:
            db.close()

    def schema_version(self) -> int | None:
        """The file's schema version, or None when there is no file."""
        if not self.exists():
            return None
        with self._connection() as db:
            return int(db.execute("PRAGMA user_version").fetchone()[0])

    def check_schema(self) -> None:
        """Refuse a ledger a newer alhazen wrote; anything else is readable."""
        version = self.schema_version()
        if version is not None and version > SCHEMA_VERSION:
            raise ExposureError(
                f"{self.path} was written by a newer alhazen (exposure schema {version}; this "
                f"version reads up to {SCHEMA_VERSION}). Nothing was changed. Use the alhazen "
                "that wrote it, or a newer one."
            )

    def _open_for_writing(self) -> None:
        """Create the schema in a new file, upgrade an older one (after a
        backup), refuse a newer one."""
        self.directory.mkdir(parents=True, exist_ok=True)
        self.check_schema()
        with self._connection() as db:
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
            tables = db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
            if version == 0 and not tables:
                db.execute("BEGIN IMMEDIATE")
                try:
                    # Asked again under the write lock: another session may
                    # have created it since.
                    if int(db.execute("PRAGMA user_version").fetchone()[0]) == 0:
                        for statement in _SCHEMA.split(";"):
                            if statement.strip():
                                db.execute(statement)
                        for step in range(2, SCHEMA_VERSION + 1):
                            for statement in _MIGRATIONS[step]:
                                db.execute(statement)
                        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                db.execute("COMMIT")
                return
            if version == 0:
                raise ExposureError(
                    f"{self.path} is not an exposure ledger (it holds tables and no schema "
                    "version). Nothing was changed."
                )
        if version < SCHEMA_VERSION:
            self._upgrade(version)

    def _upgrade(self, version: int) -> None:
        try:
            backup = self.backup(f"before-exposure-schema-{SCHEMA_VERSION}")
        except (OSError, sqlite3.Error) as exc:
            raise ExposureError(
                f"{self.path} is exposure schema {version} and must be upgraded to "
                f"{SCHEMA_VERSION}, but no backup could be written first ({exc}). Nothing was "
                f"changed; free space or fix permissions in {self.backup_dir}, then start again."
            ) from exc
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                current = int(db.execute("PRAGMA user_version").fetchone()[0])
                if current >= SCHEMA_VERSION:
                    db.execute("ROLLBACK")
                    return
                for step in range(current + 1, SCHEMA_VERSION + 1):
                    for statement in _MIGRATIONS[step]:
                        db.execute(statement)
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        self.upgraded = {"from": current, "to": SCHEMA_VERSION, "backup": str(backup)}

    def backup(self, reason: str) -> Path:
        """A consistent copy of the database (SQLite's online backup), named
        by the time and the reason."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        slug = re.sub(r"[^a-z0-9]+", "-", reason.lower()).strip("-") or "backup"
        target = self.backup_dir / f"exposure-{stamp}-{slug}.sqlite3"
        with self._connection() as source:
            copy = sqlite3.connect(target)
            try:
                source.backup(copy)
            finally:
                copy.close()
        return target

    # -- writing --------------------------------------------------------------

    def record_session(
        self,
        session_id: str,
        *,
        subject: str,
        date: str,
        image_set: str,
        presentations: Iterable[Mapping[str, Any]],
        checksums: Mapping[str, str] | None = None,
        sets: Mapping[str, str] | None = None,
    ) -> bool:
        """Add one session's presentations; False, with nothing changed,
        when the session is already in the ledger.

        ``presentations`` are the rows of its presentation table. A row
        counts once whatever its trial's outcome; its time on screen is its
        offset minus its onset, and nothing for a presentation whose offset
        was never stamped (it is still counted). ``date`` is the session's
        date, YYYY-MM-DD or YYYYMMDD. ``sets`` names the set of an item that
        is not in ``image_set`` (a session that showed several sets).
        """
        if not session_id or not subject:
            raise ExposureError("an exposure record needs a session id and a subject")
        checksums = checksums or {}
        sets = sets or {}
        per_item: dict[str, list[float]] = {}
        n_rows = 0
        for row in presentations:
            item = str(row.get("item") or "")
            if not item:
                continue
            n_rows += 1
            tally = per_item.setdefault(item, [0, 0.0])
            tally[0] += 1
            try:
                shown = float(row["offset_s"]) - float(row["onset_s"])
            except (KeyError, TypeError, ValueError):
                shown = 0.0
            tally[1] += max(shown, 0.0)
        self._open_for_writing()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                known = db.execute(
                    "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
                ).fetchone()
                if known is not None:
                    db.execute("ROLLBACK")
                    return False
                db.execute(
                    "INSERT INTO sessions(session_id, subject, date, recorded, n_presentations) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        session_id,
                        subject,
                        _iso_date(date),
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        n_rows,
                    ),
                )
                db.executemany(
                    "INSERT INTO exposures(session_id, subject, image_set, item, checksum, "
                    "n_presentations, total_s) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            session_id,
                            subject,
                            str(sets.get(item) or image_set),
                            item,
                            str(checksums.get(item) or ""),
                            int(n),
                            float(seconds),
                        )
                        for item, (n, seconds) in sorted(per_item.items())
                    ],
                )
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        self.export_csv()
        return True

    # -- reading --------------------------------------------------------------

    def sessions(self) -> list[dict[str, Any]]:
        """Every recorded session: id, subject, date, when it was recorded
        and how many presentations it held."""
        if not self.exists():
            return []
        self.check_schema()
        with self._connection() as db:
            return [dict(r) for r in db.execute("SELECT * FROM sessions ORDER BY session_id")]

    def has_session(self, session_id: str) -> bool:
        return any(s["session_id"] == session_id for s in self.sessions())

    def totals(
        self, subject: str | None = None, image_set: str | None = None
    ) -> list[dict[str, Any]]:
        """One row per subject and item (``TOTAL_COLUMNS``): presentations,
        seconds on screen, first and last date, and the sessions behind
        them. ``subject`` and ``image_set`` narrow it."""
        if not self.exists():
            return []
        self.check_schema()
        where, args = [], []
        if subject is not None:
            where.append("e.subject = ?")
            args.append(subject)
        if image_set is not None:
            where.append("e.image_set = ?")
            args.append(image_set)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with self._connection() as db:
            found = db.execute(
                "SELECT e.subject, e.image_set, e.item, e.checksum, e.session_id, "
                "e.n_presentations, e.total_s, s.date FROM exposures e "
                f"JOIN sessions s ON s.session_id = e.session_id {clause} "
                "ORDER BY e.subject, e.image_set, e.item, e.checksum, s.date, e.session_id",
                args,
            ).fetchall()
        rows: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for r in found:
            key = (r["subject"], r["image_set"], r["item"], r["checksum"])
            row = rows.setdefault(
                key,
                {
                    "subject": r["subject"],
                    "image_set": r["image_set"],
                    "item": r["item"],
                    "checksum": r["checksum"],
                    "n_presentations": 0,
                    "total_s": 0.0,
                    "first_date": r["date"],
                    "last_date": r["date"],
                    "n_sessions": 0,
                    "sessions": [],
                },
            )
            row["n_presentations"] += int(r["n_presentations"])
            row["total_s"] += float(r["total_s"])
            row["first_date"] = min(row["first_date"], r["date"])
            row["last_date"] = max(row["last_date"], r["date"])
            row["sessions"].append(r["session_id"])
            row["n_sessions"] = len(row["sessions"])
        return list(rows.values())

    def id_totals(self, subject: str, image_set: str | None = None) -> dict[str, int]:
        """item id -> presentations for one subject (and one image set),
        every set and checksum of an id added together.

        For reporting only: an id is not an image (two sets can share one,
        and a file can change under one), so this must not decide what is
        novel or fill ``n_before_session``. A session asks ``view``.
        """
        counts: dict[str, int] = {}
        for row in self.totals(subject, image_set):
            counts[row["item"]] = counts.get(row["item"], 0) + row["n_presentations"]
        return counts

    def view(
        self,
        subject: str,
        image_set: str = "",
        *,
        sets: Mapping[str, str] | None = None,
        checksums: Mapping[str, str] | None = None,
    ) -> ExposureView:
        """What the subject has seen of a session's items, as a task reads
        it. ``image_set`` is the set of the session's items, ``sets`` the
        set of an item that is in another (a session of several), and
        ``checksums`` the file checksum of each item that has one. Every
        count is of the item's own (set, id, checksum); see ``ExposureView``
        for what is counted when a checksum is not known."""
        if not self.exists():
            return ExposureView(subject=subject, image_set=image_set)
        sets, checksums = sets or {}, checksums or {}
        identity = {
            item: (str(sets.get(item) or image_set), str(checksums.get(item) or ""))
            for item in {*sets, *checksums}
        }
        rows = tuple(
            (row["image_set"], row["item"], row["checksum"], int(row["n_presentations"]))
            for row in self.totals(subject)
        )
        return ExposureView(
            subject=subject, image_set=image_set, available=True, _identity=identity, _rows=rows
        )

    # -- the CSV copies -------------------------------------------------------

    def export_csv(self) -> list[Path]:
        """Rewrite both CSV copies from the database, atomically."""
        self.csv_dir.mkdir(parents=True, exist_ok=True)
        totals = [
            {**row, "sessions": ";".join(row["sessions"]), "total_s": f"{row['total_s']:.6f}"}
            for row in self.totals()
        ]
        with self._connection() as db:
            contributions = [
                dict(r)
                for r in db.execute(
                    "SELECT e.session_id, e.subject, s.date, s.recorded, e.image_set, e.item, "
                    "e.checksum, e.n_presentations, printf('%.6f', e.total_s) AS total_s "
                    "FROM exposures e JOIN sessions s ON s.session_id = e.session_id "
                    "ORDER BY e.session_id, e.image_set, e.item, e.checksum"
                )
            ]
        written = []
        for name, columns, rows in (
            ("exposure.csv", TOTAL_COLUMNS, totals),
            ("exposure_sessions.csv", SESSION_COLUMNS, contributions),
        ):
            buffer = io.StringIO(newline="")
            writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            replace_atomically(self.csv_dir / name, buffer.getvalue(), newline="")
            written.append(self.csv_dir / name)
        return written


def read_exposure(
    data_root: Path | str, subject: str, image_set: str | None = None
) -> list[dict[str, Any]]:
    """The ledger's rows for one subject (``ExposureLedger.totals``): what
    ``alhazen exposure`` prints and the dashboard's data API returns."""
    return ExposureLedger(data_root).totals(subject, image_set)


@dataclass(frozen=True)
class RecordedExposure:
    """What ``record_run_exposure`` did."""

    session_id: str
    recorded: bool  # False: the session was in the ledger already
    n_presentations: int
    ledger: Path


def record_run_exposure(
    run_dir: Path | str, *, data_root: Path | str | None = None
) -> RecordedExposure:
    """Record a run's presentation table in the exposure ledger.

    Read from the run folder alone, so it serves a session's teardown and a
    run recovered later alike. Refused (``ExposureRefused``) for a run that
    is not real data, and an ``ExposureError`` for one with no presentation
    table. ``data_root`` is where the ledger is; by default the place the
    session recorded (session.json's ``presentations.ledger.root``).
    """
    run_dir = Path(run_dir)
    card_path = run_dir / "session.json"
    if not card_path.is_file():
        raise ExposureError(f"{run_dir} has no session.json: it is not a run directory")
    card = json.loads(card_path.read_text(encoding="utf-8"))
    refusal = exposure_refusal(card)
    if refusal is not None:
        raise ExposureRefused(f"{run_dir} is not recorded in the exposure ledger: {refusal}")
    tables = sorted(run_dir.glob(f"*{PRESENTATIONS_SUFFIX}"))
    flagged = sorted(run_dir.glob(f"*{FLAGGED_SUFFIX}"))
    if not tables and flagged:
        raise ExposureRefused(
            f"{run_dir} is not recorded in the exposure ledger: its presentation table is "
            f"flagged ({flagged[0].name}): rows contradicted the session's item identity, so "
            "which image each was is in doubt (docs/data.md, a flagged run)"
        )
    if not tables:
        raise ExposureError(
            f"{run_dir} holds no *{PRESENTATIONS_SUFFIX}: its task declared no presentation "
            "events, or its session never reached teardown (alhazen recover rebuilds it)"
        )
    declared = _mapping(card.get("presentations"))
    ledger_record = _mapping(declared.get("ledger"))
    root = data_root if data_root is not None else ledger_record.get("root")
    if not root:
        raise ExposureError(
            f"{run_dir}/session.json does not say where its exposure ledger is; name the data root"
        )
    rows = read_presentations(tables[0])
    # The table is held to the session's mapping here too, whoever wrote
    # it: a teardown, a recovery, or a hand after a flagged run.
    faults = check_presentation_rows(
        rows, _mapping(declared.get("codes")) if declared.get("declared") else None
    )
    # ... and so are the run's events, where an offset that is nobody's
    # shows and the table cannot.
    events = sorted(run_dir.glob("*_events.csv"))
    if events and declared.get("onset") and declared.get("offset"):
        with events[0].open(newline="", encoding="utf-8-sig") as f:
            faults += check_presentation_events(
                list(csv.DictReader(f)),
                PresentationEvents(onset=declared["onset"], offset=declared["offset"]),
                _mapping(declared.get("codes")) if declared.get("declared") else None,
            )
    if faults:
        raise ExposureRefused(
            f"{run_dir} is not recorded in the exposure ledger: {tables[0].name} contradicts "
            f"the session's item identity ({len(faults)} fault(s), the first: {faults[0]})"
        )
    ledger = ExposureLedger(root)
    session_id = session_id_of(card)
    subject = _mapping(card.get("subject"))
    recorded = ledger.record_session(
        session_id,
        subject=str(subject.get("id") or ""),
        date=str(card.get("date") or ""),
        image_set=str(declared.get("image_set") or ""),
        presentations=rows,
        checksums=declared.get("checksums") or {},
        sets=declared.get("sets") or {},
    )
    return RecordedExposure(
        session_id=session_id, recorded=recorded, n_presentations=len(rows), ledger=ledger.path
    )
