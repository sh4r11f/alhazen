"""The run's journal: an append-only record written while the session runs.

``trials.csv``, ``events.csv`` and ``frames.csv`` are written at teardown,
from memory. A process that dies without a teardown (a power cut, a kill, a
segfault in a driver) would take every trial with it. The journal is what
survives: one JSON object per line in ``<base>_journal.jsonl``, appended as
the session goes and forced onto the disk at the end of every trial.

Line kinds, each with a ``type``:

- ``header`` — the first line: ``schema_version`` and what a recovery needs
  that only the running session knew (``reward``, ``ul_per_pulse``).
- ``trial`` — one trials.csv row: ``i`` (its position in trials.csv)
  and ``row``.
- ``event`` — one bus event: ``i`` (its position in events.csv) and ``row``.
- ``frames`` — one trial's batch of frame intervals: ``i`` (the position of
  the first in frames.csv) and ``records``, each
  ``[trial_index, t, interval_s, dropped]``.
- ``gaze`` — one trial's batch of per-frame gaze inputs, on a session with
  an eye tracker: ``i`` (the position of the first among the run's gaze
  records) and ``records``, each in ``GAZE_COLUMNS`` order:
  ``[trial_index, frame_index, t_flip, t_sample, valid, x_px, y_px,
  correction_dx_px, correction_dy_px, time_base, t_read]``. ``t_flip`` is the flip that showed
  the frame the input was read for, the same time as that frame's ``t`` in
  ``frames``; ``t_sample`` is the sample's own time as the tracker backend
  stamped it on the session clock (null with no sample); ``valid`` is
  whether there was a sample; the position is the one the phases were
  handed (centered px, y up, corrected) and the correction is the drift
  correction then in force, in px. ``time_base`` says what ``t_sample`` is
  the time of: ``device_sample`` (the tracker's own timestamp for the
  sample, mapped to the session clock: the TRACKPixx3), ``first_read`` or
  ``read`` (when the backend read it, later than the sample by an amount
  it does not know), or null where the backend does not say. ``t_read`` is
  when the backend read the sample, where it keeps that. A journal written
  before review 1.4 has records without the last two, which read as null;
  its ``t_sample`` is a read time on the TRACKPixx3 and a first-read time on
  the EyeLink. From 1.4 a TRACKPixx3 ``t_sample`` is the device's sample
  time whenever ``time_base`` is ``device_sample``, and a read time only
  where it says ``read``. No CSV
  is exported from these: the journal is where they are kept
  (``read_journal(...).gaze``).
- ``presentations`` — one trial's rows of the presentation table, on a
  session whose task declares presentation events (data/presentations.py):
  ``i`` (the position of the first in presentations.csv) and ``rows``, each
  a mapping of that table's columns. Added without a schema bump: a reader
  from before it skips the kind, like any it does not know.
- ``presentation_faults`` — what the session found wrong with presentation
  events as it tabled them: ``i`` (how many it had found before) and
  ``faults``, sentences. Absent from a run with none. Added the same way.

Positions rather than file order, because a reward event is written the
moment it is recorded while the trial's other events wait for the trial to
end; a reader sorts by ``i`` and has events.csv's order back.

Nothing here runs per frame: events and frame intervals are batched and
written between trials. Only a reward event is written (and flushed) when it
happens, so the fluid record survives whatever ends the process.

The CSVs remain the canonical exports. ``read_journal`` and the
``*_csv_text`` functions rebuild them from a journal exactly as the session
would have written them; ``alhazen.session.recover`` does that for a run
whose session never reached its teardown.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import os
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

JOURNAL_SCHEMA_VERSION = 1
JOURNAL_SUFFIX = "_journal.jsonl"

EVENT_COLUMNS = ("trial_index", "event", "t", "payload_json")
FRAME_COLUMNS = ("trial_index", "t", "interval_s", "dropped")
GAZE_COLUMNS = (
    "trial_index",
    "frame_index",
    "t_flip",
    "t_sample",
    "valid",
    "x_px",
    "y_px",
    "correction_dx_px",
    "correction_dy_px",
    "time_base",
    "t_read",
)

# `fault` leads beside `abort_reason`: whether the rig failed on a trial is
# read next to how the trial ended, not somewhere in the alphabetical middle.
# `fault_detail` follows it, so what the device said sits beside the fault it
# describes.
_LEADING = (
    "trial_index",
    "attempt",
    "outcome",
    "completed",
    "success",
    "abort_reason",
    "fault",
    "fault_detail",
)


def ordered_trial_columns(rows: list[dict[str, Any]]) -> list[str]:
    present: set[str] = set()
    for row in rows:
        present.update(k for k, v in row.items() if v is not None)
        if "item_retry_best_effort" in row and "item_distance" in row:
            present.add("item_distance")
    leading = [c for c in _LEADING if c in present]
    trailing = sorted(c for c in present if c.startswith("t_"))
    middle = sorted(present - set(leading) - set(trailing))
    return leading + middle + trailing


def trials_csv_text(rows: list[dict[str, Any]]) -> str:
    """trials.csv's contents, with csv's own line endings."""
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=ordered_trial_columns(rows), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: v for k, v in row.items() if v is not None})
    return out.getvalue()


def events_csv_text(rows: Iterable[Mapping[str, Any]]) -> str:
    """events.csv's contents, with csv's own line endings."""
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=list(EVENT_COLUMNS))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def frames_csv_text(records: Iterable[Sequence[Any]]) -> str:
    """frames.csv's contents from ``(trial_index, t, interval_s, dropped)``
    records, with csv's own line endings."""
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(FRAME_COLUMNS)
    for trial_index, t, interval_s, dropped in records:
        writer.writerow([trial_index, f"{t:.6f}", f"{interval_s:.6f}", dropped])
    return out.getvalue()


def _cell(value: Any) -> Any:
    """One table cell as JSON holds it, so that the CSV rebuilt from the
    journal is the CSV the session would have written.

    JSON's own scalars go as they are. Anything else (a numpy integer, a
    tuple, an enum) goes as the text csv would have written for it.
    """
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, float):
        return float(value)
    return str(value)


def _row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {str(key): _cell(value) for key, value in row.items()}


def sync_directory(directory: Path) -> None:
    """Force a folder's entries (a file just created or renamed in it) onto
    the disk, where the platform allows; a file's own fsync does not."""
    flag = getattr(os, "O_DIRECTORY", None)
    if flag is None:
        return
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY | flag)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class RunJournal:
    """The writer. Opened once the run folder is a run, closed at teardown.

    A write that fails (a full disk, a folder that went away) is logged once
    and ends the journal: the session carries on with its records in memory,
    as it did before there was a journal, and its teardown still writes the
    CSVs. ``error`` then says what failed.
    """

    def __init__(self, path: Path, header: Mapping[str, Any] | None = None) -> None:
        self.path = path
        self.error: str | None = None
        # True while a trial's frames are being drawn: a reward event written
        # then is flushed to the operating system (which survives the death
        # of the process) and left for the trial's end to force onto the disk.
        self.in_trial = False
        self._lock = threading.Lock()
        self._file: io.TextIOWrapper | None = None
        try:
            self._file = path.open("a", encoding="utf-8", newline="\n")
        except OSError as error:
            self._fail(error)
            return
        self._append(
            [{"type": "header", "schema_version": JOURNAL_SCHEMA_VERSION, **(header or {})}],
            sync=True,
        )

    def trial(self, index: int, row: Mapping[str, Any]) -> None:
        self._append([{"type": "trial", "i": index, "row": _row(row)}])

    def events(self, start: int, rows: Sequence[Mapping[str, Any]]) -> None:
        self._append(
            [{"type": "event", "i": start + n, "row": _row(row)} for n, row in enumerate(rows)]
        )

    def reward_event(self, index: int, row: Mapping[str, Any]) -> None:
        """One reward event, as it is recorded: out of the process at once,
        and onto the disk too unless a trial's frames are being drawn."""
        self._append([{"type": "event", "i": index, "row": _row(row)}], sync=not self.in_trial)

    def frames(self, start: int, records: Sequence[Sequence[Any]]) -> None:
        if not records:
            return
        self._append(
            [
                {
                    "type": "frames",
                    "i": start,
                    "records": [
                        [_cell(ti), float(t), float(dt), bool(d)] for ti, t, dt, d in records
                    ],
                }
            ]
        )

    def gaze(self, start: int, records: Sequence[Sequence[Any]]) -> None:
        """One batch of per-frame gaze inputs, each in ``GAZE_COLUMNS`` order."""
        if not records:
            return
        self._append(
            [{"type": "gaze", "i": start, "records": [[_cell(v) for v in r] for r in records]}]
        )

    def presentations(self, start: int, rows: Sequence[Mapping[str, Any]]) -> None:
        """One trial's presentation rows (data/presentations.py)."""
        if not rows:
            return
        self._append([{"type": "presentations", "i": start, "rows": [_row(row) for row in rows]}])

    def presentation_faults(self, start: int, faults: Sequence[str]) -> None:
        """What the session found wrong with presentation events, as
        sentences (data/presentations.py); ``start`` is how many it had
        found before these. A line of its own, so a fault of a trial that
        made no row (an offset that is nobody's) is kept too."""
        if not faults:
            return
        self._append(
            [{"type": "presentation_faults", "i": start, "faults": [str(f) for f in faults]}]
        )

    def commit(self) -> None:
        """Force everything written so far onto the disk. Between trials."""
        self._append([], sync=True)

    def close(self) -> None:
        self.commit()
        with self._lock:
            if self._file is not None:
                try:
                    self._file.close()
                except OSError as error:
                    self._fail(error)
                self._file = None

    def _append(self, lines: list[dict[str, Any]], *, sync: bool | None = None) -> None:
        """Write ``lines``; ``sync`` True forces them onto the disk, False
        hands them to the operating system, None leaves them buffered."""
        with self._lock:
            if self._file is None:
                return
            try:
                for line in lines:
                    self._file.write(json.dumps(line, separators=(",", ":")) + "\n")
                if sync is not None:
                    self._file.flush()
                if sync:
                    os.fsync(self._file.fileno())
            except (OSError, ValueError, TypeError) as error:
                self._fail(error)

    def _fail(self, error: Exception) -> None:
        self.error = f"{type(error).__name__}: {error}"
        log.error(
            "the run's journal (%s) could not be written: %s. The session's records are "
            "still held in memory and are written at its end, but a crash from here on "
            "loses the trials after this point.",
            self.path.name,
            self.error,
        )
        file, self._file = self._file, None
        if file is not None:
            with contextlib.suppress(OSError, ValueError):
                file.close()


@dataclass
class JournalContents:
    """What a journal holds, in the CSVs' own order."""

    header: dict[str, Any] = field(default_factory=dict)
    trials: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    frames: list[list[Any]] = field(default_factory=list)
    # Per-frame gaze inputs, each in GAZE_COLUMNS order; empty for a run
    # with no tracker and for one recorded before they were journalled.
    gaze: list[list[Any]] = field(default_factory=list)
    # The presentation table's rows; empty for a run whose task declared no
    # presentation events.
    presentations: list[dict[str, Any]] = field(default_factory=list)
    # What the session found wrong with those rows as it tabled them
    # (data/presentations.py PresentationCheck), in order.
    presentation_faults: list[str] = field(default_factory=list)
    # Lines that could not be read: a last line cut short by the crash is the
    # expected one, and says so.
    problems: list[str] = field(default_factory=list)


def find_journal(run_dir: Path) -> Path | None:
    """The run's journal, or None when the run has none."""
    found = sorted(run_dir.glob(f"*{JOURNAL_SUFFIX}"))
    return found[0] if found else None


def read_journal(path: Path) -> JournalContents:
    """Read a journal, however its session ended.

    A line that is not a whole JSON object is skipped and noted in
    ``problems``: the last line of a crashed run is routinely cut short, and
    everything before it is still good. A record written twice (same kind and
    position) is read once, the first time.

    Raises ``ValueError`` for a file that is not a journal this version reads
    (no header line, or a newer ``schema_version``).
    """
    contents = JournalContents()
    trials: dict[int, dict[str, Any]] = {}
    events: dict[int, dict[str, Any]] = {}
    frames: dict[int, list[list[Any]]] = {}
    gaze: dict[int, list[list[Any]]] = {}
    presentations: dict[int, list[dict[str, Any]]] = {}
    faults: dict[int, list[str]] = {}
    raw = path.read_bytes().split(b"\n")
    last = max((n for n, line in enumerate(raw) if line.strip()), default=-1)
    for number, data in enumerate(raw[: last + 1], start=1):
        if not data.strip():
            continue
        try:
            line = json.loads(data.decode("utf-8"))
            kind = line["type"]
            if kind == "header":
                if not contents.header:
                    contents.header = line
                continue
            if not contents.header:
                break
            if kind == "trial":
                trials.setdefault(int(line["i"]), dict(line["row"]))
            elif kind == "event":
                events.setdefault(int(line["i"]), dict(line["row"]))
            elif kind == "frames":
                frames.setdefault(int(line["i"]), [list(r) for r in line["records"]])
            elif kind == "gaze":
                # A record written before a column existed reads with it null.
                gaze.setdefault(
                    int(line["i"]),
                    [[*r, *([None] * (len(GAZE_COLUMNS) - len(r)))] for r in line["records"]],
                )
            elif kind == "presentations":
                presentations.setdefault(int(line["i"]), [dict(r) for r in line["rows"]])
            elif kind == "presentation_faults":
                faults.setdefault(int(line["i"]), [str(f) for f in line["faults"]])
            # Any other kind is one a later version added: not this reader's.
        except (ValueError, KeyError, TypeError) as error:
            where = "the last line" if number == last + 1 else f"line {number}"
            cut = " (cut short: the session ended while writing it)" if number == last + 1 else ""
            contents.problems.append(f"{where} of {path.name} is unreadable{cut}: {error}")
    if not contents.header:
        raise ValueError(f"{path.name} does not start with a journal header line")
    version = contents.header.get("schema_version")
    if not isinstance(version, int) or version > JOURNAL_SCHEMA_VERSION:
        raise ValueError(
            f"{path.name} is journal schema {version!r}; this alhazen reads up to "
            f"{JOURNAL_SCHEMA_VERSION}"
        )
    contents.trials = [trials[i] for i in sorted(trials)]
    contents.events = [events[i] for i in sorted(events)]
    for start in sorted(frames):
        contents.frames.extend(frames[start])
    for start in sorted(gaze):
        contents.gaze.extend(gaze[start])
    for start in sorted(presentations):
        contents.presentations.extend(presentations[start])
    for start in sorted(faults):
        contents.presentation_faults.extend(faults[start])
    return contents
