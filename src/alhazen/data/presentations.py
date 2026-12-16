"""The presentation table: one row for every stimulus item that reached the
screen.

A *presentation* is one item on screen from one flip (its onset) to a later
flip (its offset), inside a trial. A trial can hold several. A task opts in by
declaring which two of its events are the onset and the offset
(``Task.presentations = PresentationEvents("STIM_ON", "STIM_OFF")``) and
queues them with ``ctx.emit_on_flip(name, payload)``; the payload carries
``item``, ``code``, ``presentation`` (1-based position within the trial) and
``role``. The session builds ``<base>_presentations.csv`` from those events,
the frame log and the per-frame gaze log (session/recorder.py); the task
never writes it. A task that declares nothing gets no table.

This module is the arithmetic and the file format, with no session in it:

- ``assign_item_codes`` — the one function that gives a session's items
  their codes (sorted ids, 1-based; 0 means "no item").
- ``ItemSet`` — a session's declared items: the set's name, the ids and,
  where known, each file's checksum.
- ``PresentationTable`` — fed one trial at a time, in order; keeps what the
  lag and count columns need from the trials before.
- ``presentations_csv_text`` / ``read_presentations`` — the file.

What the columns mean is docs/data.md §"The presentation table".
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alhazen.errors import ConfigError

PRESENTATIONS_SUFFIX = "_presentations.csv"
# A table whose rows contradicted the session's item identity (docs/data.md).
FLAGGED_SUFFIX = "_presentations_flagged.csv"

PRESENTATION_COLUMNS: tuple[str, ...] = (
    "trial_index",
    "attempt",
    "presentation",
    "item",
    "code",
    "role",
    "onset_s",
    "offset_s",
    "onset_frame",
    "offset_frame",
    "n_frames",
    "n_dropped",
    "gaze_x_dva",
    "gaze_y_dva",
    "gaze_max_dev_dva",
    "gaze_n_missing",
    "lag_s",
    "lag_presentations",
    "n_before_session",
    "n_in_session",
    "trial_outcome",
    "trial_completed",
)

# An item id: stable within its stimulus set, and safe in a CSV cell, a JSON
# key and a file name.
ITEM_ID = re.compile(r"[A-Za-z0-9_.:/-]+")
# The code of "no item".
NO_ITEM_CODE = 0


def check_item_id(item: object) -> str:
    """``item`` as an item id, or a ConfigError naming what is wrong with it."""
    if not isinstance(item, str) or ITEM_ID.fullmatch(item) is None:
        raise ConfigError(
            f"{item!r} is not an item id: an id is a non-empty string of letters, digits and "
            "_ . : / - (the shared presentation contract, docs/data.md)"
        )
    return item


def assign_item_codes(items: Iterable[str]) -> dict[str, int]:
    """The session's item-to-code mapping: the sorted item ids, numbered
    from 1.

    Sorted as plain strings (code point order), so the mapping depends on
    the set and never on the order a task listed it in or on the machine's
    locale. An id given twice is one item. 0 is never assigned: it means "no
    item". Every producer and reader of item codes — the stimulus set, the
    presentation table, the neural recording's event words — uses this one.
    """
    ids = sorted({check_item_id(item) for item in items})
    return {item: number for number, item in enumerate(ids, start=1)}


@dataclass(frozen=True)
class PresentationEvents:
    """Which of a task's events are a presentation's onset and its offset.

    ``fixation_dva`` is where the subject is asked to look while items are
    up, in degrees from the screen centre (x right, y up): what
    ``gaze_max_dev_dva`` is measured from. A task whose fixation position
    changes from trial to trial names the two trial-record fields that hold
    it, in degrees, in ``fixation_fields``; a trial whose row lacks them
    falls back to ``fixation_dva``.
    """

    onset: str = "STIM_ON"
    offset: str = "STIM_OFF"
    fixation_dva: tuple[float, float] = (0.0, 0.0)
    fixation_fields: tuple[str, str] | None = None

    def __post_init__(self) -> None:
        if not self.onset or not self.offset or self.onset == self.offset:
            raise ConfigError(
                "a presentation needs two different event names, one for its onset and one "
                f"for its offset; got onset={self.onset!r}, offset={self.offset!r}"
            )


@dataclass(frozen=True)
class ItemSet:
    """The items a session can show: the set's name, the item ids and, where
    known, the checksum of each item's file (item id -> hex digest).

    A session that shows several sets names each item's own in ``sets``
    (item id -> set name): an item not named there belongs to ``name``. An
    item id is one item in the session, so it has one set.
    """

    name: str
    items: tuple[str, ...]
    checksums: Mapping[str, str] = field(default_factory=dict)
    sets: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "items", tuple(self.items))
        object.__setattr__(self, "checksums", dict(self.checksums))
        object.__setattr__(self, "sets", dict(self.sets))
        codes = assign_item_codes(self.items)
        for what, given in (("a checksum", self.checksums), ("a set", self.sets)):
            unknown = sorted(set(given) - set(codes))
            if unknown:
                raise ConfigError(
                    f"item set {self.name!r} gives {what} for {unknown[:3]}, which it does "
                    "not list as an item"
                )

    @property
    def codes(self) -> dict[str, int]:
        """item id -> code (``assign_item_codes``)."""
        return assign_item_codes(self.items)

    def set_of(self, item: str) -> str:
        """The name of the set ``item`` belongs to."""
        return self.sets.get(item, self.name)

    @property
    def set_names(self) -> tuple[str, ...]:
        """Every set name the items belong to, sorted."""
        return tuple(sorted({self.set_of(item) for item in self.items} or {self.name}))


@dataclass
class _Last:
    """An item's most recent presentation in the session."""

    offset_s: float | None
    position: int  # how many presentations the session had shown, this one included


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _payload(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        payload = json.loads(row.get("payload_json") or "{}")
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _position_of(value: Any) -> int | None:
    """A payload's ``presentation`` as a position in the trial (a whole
    number above 0), else None. Never raises, whatever JSON gave."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 1 else None


def _code_of(value: Any) -> int | None:
    """``value`` as an item code (a whole number above 0), else None. A CSV
    cell is text, so "3" is 3; True and 3.5 are not codes."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = int(value) if value.strip().isdigit() else None
    return value if isinstance(value, int) and value > NO_ITEM_CODE else None


class PresentationCheck:
    """Whether presentation rows name their items consistently, row by row.

    ``declared`` is the session's item-to-code mapping when its task
    declared an item set (``ItemSet.codes``): a row must then name a
    declared item with that item's code. None is a task that declared no
    set: a row must give a valid id and a positive code, an item must keep
    one code through the session and a code one item. Either way a
    position is used once in a served trial (``trial_index``, ``attempt``,
    ``presentation``).

    ``check`` returns what is wrong with one row, as sentences; nothing for
    a row that is right. A row that is wrong is never "corrected": the
    caller keeps it as it was acquired and flags the run (docs/data.md).
    """

    def __init__(self, declared: Mapping[str, int] | None = None) -> None:
        self._declared = dict(declared) if declared else None
        self._code_of_item: dict[str, int] = {}
        self._item_of_code: dict[int, str] = {}
        self._positions: set[tuple[str, ...]] = set()

    def check(self, row: Mapping[str, Any]) -> list[str]:
        where = (
            f"trial {row.get('trial_index')} attempt {row.get('attempt')} "
            f"presentation {row.get('presentation')}"
        )
        faults: list[str] = []
        item, code = row.get("item"), _code_of(row.get("code"))
        valid_id = isinstance(item, str) and ITEM_ID.fullmatch(item) is not None
        if not valid_id:
            faults.append(f"{where}: {item!r} is not an item id")
        if code is None:
            faults.append(
                f"{where}: code {row.get('code')!r} of item {item!r} is not a positive whole number"
            )
        if valid_id and self._declared is not None:
            assert isinstance(item, str)
            if item not in self._declared:
                faults.append(f"{where}: item {item!r} is not in the session's declared item set")
            elif code is not None and code != self._declared[item]:
                faults.append(
                    f"{where}: item {item!r} was sent with code {code}, and the session's "
                    f"mapping gives it {self._declared[item]}"
                )
        elif valid_id and code is not None:
            assert isinstance(item, str)
            first = self._code_of_item.setdefault(item, code)
            if first != code:
                faults.append(
                    f"{where}: item {item!r} was sent with code {code} after code {first}"
                )
            owner = self._item_of_code.setdefault(code, item)
            if owner != item:
                faults.append(f"{where}: code {code} names item {item!r} after item {owner!r}")
        if _code_of(row.get("presentation")) is None:
            faults.append(
                f"{where}: position {row.get('presentation')!r} is not a positive whole number"
            )
        position = tuple(str(row.get(k)) for k in ("trial_index", "attempt", "presentation"))
        if position in self._positions:
            faults.append(f"{where}: this position is used twice in the trial")
        self._positions.add(position)
        return faults


def check_presentation_rows(
    rows: Iterable[Mapping[str, Any]], declared: Mapping[str, int] | None = None
) -> list[str]:
    """Everything ``PresentationCheck`` finds wrong with ``rows``, in order.
    Rows as the session built them or as read from the CSV."""
    check = PresentationCheck(declared)
    return [fault for row in rows for fault in check.check(row)]


class PresentationTable:
    """The session's presentation rows, built one trial at a time.

    ``add_trial`` is given one served trial — a row for the trials table or
    not — and returns the rows of its presentations, in onset order. Trials
    are given in the order they ran: the lag and count columns of a row
    depend on the rows before it.

    ``px_to_deg`` converts a distance from the screen centre in px to
    degrees (``Screen.px2deg``); None leaves the gaze position columns empty.
    ``before`` is the subject's count of each item before this session (the
    exposure ledger); None — no ledger was read — leaves
    ``n_before_session`` empty, and an item the ledger does not hold is 0.
    ``frame_period_s`` is the display's refresh period: with it ``n_dropped``
    counts the refreshes each late interval missed (a flip two refreshes late
    is 2, as the frame QA counts them); without it, the late intervals.

    ``declared`` is the session's item-to-code mapping when the task
    declared an item set, None when it declared none. Every row is held to
    it (``PresentationCheck``), and every offset event to the presentation
    it closes. What is wrong is kept in ``faults`` and never repaired: the
    rows stay as the events gave them, and a table with a fault is a
    flagged one (``flagged``), which the session writes under another name
    and keeps out of the exposure ledger.
    """

    def __init__(
        self,
        spec: PresentationEvents,
        *,
        px_to_deg: Callable[[float], float] | None = None,
        before: Mapping[str, int] | None = None,
        frame_period_s: float | None = None,
        declared: Mapping[str, int] | None = None,
    ) -> None:
        self.spec = spec
        self._check = PresentationCheck(declared)
        # What is wrong with the rows so far, and the same per add_trial.
        self.faults: list[str] = []
        self.last_faults: list[str] = []
        self._frame_period_s = frame_period_s
        self._px_to_deg = px_to_deg
        self._before = dict(before) if before is not None else None
        self.rows: list[dict[str, Any]] = []
        self._last: dict[str, _Last] = {}
        self._onsets: list[float] = []  # onset times of every row so far, in order
        self._counts: dict[str, int] = {}
        # item -> code as the events carried them, for session.json.
        self.codes_seen: dict[str, int] = {}

    @property
    def flagged(self) -> bool:
        """Whether a row or an offset event contradicted the session's item
        identity: the table is then not one to trust or to count."""
        return bool(self.faults)

    def _missed(self, interval_s: Any) -> int:
        """Refreshes a late interval missed (display.frames.missed_refreshes)."""
        period, interval = self._frame_period_s, _number(interval_s)
        if not period or interval is None:
            return 1
        return max(1, math.floor(interval / period + 0.5) - 1)

    def add_trial(
        self,
        trial_index: Any,
        *,
        attempt: Any = None,
        outcome: str | None = None,
        completed: bool | None = None,
        ended: bool = True,
        events: Sequence[Mapping[str, Any]] = (),
        frames: Sequence[Sequence[Any]] = (),
        gaze: Sequence[Sequence[Any]] | None = None,
        fixation_dva: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        """The rows of one trial's presentations, appended to ``rows``.

        ``events`` are the trial's event rows (``journal.EVENT_COLUMNS``),
        ``frames`` its frame-log records (``FRAME_COLUMNS``: one per flip
        after the trial's first) and ``gaze`` its per-frame gaze inputs
        (``GAZE_COLUMNS``), or None on a session with no eye tracker.
        ``ended`` is whether the trial ran to its end, whatever its outcome:
        the engine then blanked the screen, and the trial's last flip is the
        one that removed an item still up.
        """
        self.last_faults = []
        onsets = [e for e in events if e.get("event") == self.spec.onset]
        offsets = [e for e in events if e.get("event") == self.spec.offset]
        if not onsets and not offsets:
            return []
        # Each onset's place in the trial as its payload gave it (its
        # ordinal when it gave none), and the offset event that is its own.
        named = [
            _payload(onset).get("presentation", position)
            for position, onset in enumerate(onsets, start=1)
        ]
        matched, offset_faults = self._match_offsets(
            f"trial {trial_index} attempt {attempt}", onsets, named, offsets
        )
        flips = [float(record[1]) for record in frames]
        dropped = [self._missed(record[2]) if record[3] else 0 for record in frames]
        last_flip = flips[-1] if flips and ended else None
        made: list[dict[str, Any]] = []
        fixation = fixation_dva if fixation_dva is not None else self.spec.fixation_dva
        for position, onset in enumerate(onsets, start=1):
            payload = _payload(onset)
            onset_s = float(onset["t"])
            # As acquired; a value a table cell cannot hold, as its JSON.
            number = named[position - 1]
            if isinstance(number, bool) or not isinstance(number, int | float | str):
                number = json.dumps(number, sort_keys=True)
            offset_s = matched[position - 1]
            if offset_s is None and last_flip is not None and last_flip > onset_s:
                offset_s = last_flip
            item = str(payload.get("item", ""))
            code = payload.get("code", NO_ITEM_CODE)
            if item and isinstance(code, int) and not isinstance(code, bool):
                self.codes_seen.setdefault(item, code)

            # Frame k+1 of a trial is the flip that closed the frame log's
            # k-th interval; the trial's first flip (frame 0) has none.
            onset_frame = _frame_of(flips, onset_s)
            offset_frame = _frame_of(flips, offset_s) if offset_s is not None else None
            shown = [
                i
                for i, t in enumerate(flips)
                if t > onset_s and (offset_s is None or t <= offset_s)
            ]
            last = self._last.get(item)
            n_in_session = self._counts.get(item, 0)
            lag_s: float | None = None
            lag_presentations: int | None = None
            if last is not None:
                if last.offset_s is not None:
                    lag_s = onset_s - last.offset_s
                    lag_presentations = sum(1 for t in self._onsets if t >= last.offset_s)
                else:
                    # Its previous offset was never stamped: the time is not
                    # known, the count of presentations after it is.
                    lag_presentations = len(self._onsets) - last.position
            row: dict[str, Any] = {
                "trial_index": trial_index,
                "attempt": attempt,
                "presentation": number,
                "item": item,
                "code": code,
                "role": payload.get("role"),
                "onset_s": onset_s,
                "offset_s": offset_s,
                "onset_frame": onset_frame,
                "offset_frame": offset_frame,
                "n_frames": len(shown),
                "n_dropped": sum(dropped[i] for i in shown),
                **self._gaze(gaze, onset_s, offset_s, fixation),
                "lag_s": lag_s,
                "lag_presentations": lag_presentations,
                "n_before_session": (
                    self._before.get(item, 0) if self._before is not None else None
                ),
                "n_in_session": n_in_session,
                "trial_outcome": outcome,
                "trial_completed": completed,
            }
            self.last_faults += self._check.check(row)
            if _position_of(named[position - 1]) is None and _code_of(number) is not None:
                # Text that reads as a number in the table: the event's
                # position was still not one.
                self.last_faults.append(
                    f"trial {trial_index} attempt {attempt} presentation {number}: position "
                    f"{named[position - 1]!r} is not a positive whole number"
                )
            self._onsets.append(onset_s)
            self._counts[item] = n_in_session + 1
            self._last[item] = _Last(offset_s=offset_s, position=len(self._onsets))
            made.append(row)
        self.last_faults += offset_faults
        self.faults += self.last_faults
        self.rows.extend(made)
        return made

    def fault(self, sentence: str) -> None:
        """Flag the table for something found outside ``add_trial``."""
        self.last_faults.append(sentence)
        self.faults.append(sentence)

    @staticmethod
    def _match_offsets(
        where: str,
        onsets: Sequence[Mapping[str, Any]],
        named: Sequence[Any],
        offsets: Sequence[Mapping[str, Any]],
    ) -> tuple[list[float | None], list[str]]:
        """Each onset's offset time (None when no offset event is its own)
        and what is wrong with the trial's offset events.

        An offset that names a position is the offset of the onset with
        that position, and must come after it. One that names none (the
        older form) closes the earliest presentation that began before it
        and has no offset yet. A presentation may have no offset event:
        the caller falls back to the flip that blanked the screen. Every
        offset event must be some presentation's: one that is nobody's, a
        second for the same presentation, one at or before its onset, or
        one that names another item or code than its onset did, is a fault.
        """
        faults: list[str] = []
        onset_s = [float(onset["t"]) for onset in onsets]
        numbers = [_position_of(value) for value in named]
        taken: list[int | None] = [None] * len(onsets)  # onset -> index of its offset
        payloads = [_payload(event) for event in offsets]
        times = [float(event["t"]) for event in offsets]

        def take(onset: int, offset: int) -> None:
            taken[onset] = offset
            given = _payload(onsets[onset])
            for key in ("item", "code"):
                if key in payloads[offset] and payloads[offset][key] != given.get(key):
                    faults.append(
                        f"{where} presentation {named[onset]!r}: its offset names {key} "
                        f"{payloads[offset][key]!r}, and its onset named {given.get(key)!r}"
                    )

        unnumbered: list[int] = []
        for index, payload in enumerate(payloads):
            if "presentation" not in payload or payload["presentation"] is None:
                unnumbered.append(index)
                continue
            raw = payload["presentation"]
            number = _position_of(raw)
            if number is None:
                faults.append(
                    f"{where}: an offset names position {raw!r}, which is not a positive "
                    "whole number"
                )
                continue
            same = [i for i, n in enumerate(numbers) if n == number]
            if not same:
                faults.append(
                    f"{where}: an offset names presentation {number}, which the trial did not show"
                )
                continue
            free = [i for i in same if taken[i] is None]
            if not free:
                faults.append(f"{where} presentation {number}: two offsets name it")
                continue
            after = [i for i in free if onset_s[i] < times[index]]
            if not after:
                faults.append(
                    f"{where} presentation {number}: its offset (t={times[index]:.6f}) is "
                    f"not after its onset (t={onset_s[free[0]]:.6f})"
                )
                continue
            take(after[0], index)
        for index in sorted(unnumbered, key=lambda i: times[i]):
            open_before = [
                i for i in range(len(onsets)) if taken[i] is None and onset_s[i] < times[index]
            ]
            if not open_before:
                faults.append(
                    f"{where}: an offset (t={times[index]:.6f}) follows no presentation "
                    "that is still up"
                )
                continue
            take(min(open_before, key=lambda i: onset_s[i]), index)
        return [times[i] if i is not None else None for i in taken], faults

    def _gaze(
        self,
        gaze: Sequence[Sequence[Any]] | None,
        onset_s: float,
        offset_s: float | None,
        fixation: tuple[float, float],
    ) -> dict[str, Any]:
        empty: dict[str, Any] = {
            "gaze_x_dva": None,
            "gaze_y_dva": None,
            "gaze_max_dev_dva": None,
            "gaze_n_missing": None,
        }
        if gaze is None:
            return empty
        # A record's t_flip is the flip that followed the read, so a sample
        # read while the item was up has onset < t_flip <= offset.
        during = [
            r
            for r in gaze
            if float(r[2]) > onset_s and (offset_s is None or float(r[2]) <= offset_s)
        ]
        valid = [
            (float(r[5]), float(r[6]))
            for r in during
            if r[4] and _number(r[5]) is not None and _number(r[6]) is not None
        ]
        summary = dict(empty, gaze_n_missing=len(during) - len(valid))
        if not valid or self._px_to_deg is None:
            return summary
        degrees = [(self._px_to_deg(x), self._px_to_deg(y)) for x, y in valid]
        summary["gaze_x_dva"] = sum(x for x, _ in degrees) / len(degrees)
        summary["gaze_y_dva"] = sum(y for _, y in degrees) / len(degrees)
        summary["gaze_max_dev_dva"] = max(
            math.hypot(x - fixation[0], y - fixation[1]) for x, y in degrees
        )
        return summary


def _frame_of(flips: Sequence[float], t: float) -> int:
    """The trial frame (0-based flip count) whose flip was stamped ``t``."""
    return sum(1 for flip in flips if flip <= t)


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, float):
        return repr(value)
    return value


def check_presentation_events(
    events: Iterable[Mapping[str, Any]],
    spec: PresentationEvents,
    declared: Mapping[str, int] | None = None,
) -> list[str]:
    """What is wrong with a run's presentation events, from the events
    alone (``_events.csv`` rows or the journal's): everything the session
    checked as it tabled them, offsets that are nobody's included. The
    attempt of a trial is not in its events, so the sentences say
    ``attempt None``."""
    by_trial: dict[str, list[Mapping[str, Any]]] = {}
    for event in events:
        if event.get("event") in (spec.onset, spec.offset):
            by_trial.setdefault(str(event.get("trial_index")), []).append(event)
    table = PresentationTable(spec, declared=declared)
    for trial_index, mine in by_trial.items():
        try:
            table.add_trial(trial_index, events=mine)
        except Exception as error:  # a row nothing can be made of is a fault
            table.fault(f"trial {trial_index}: its presentation events cannot be tabled ({error})")
    return table.faults


def same_fault(sentence: str) -> str:
    """A fault without its attempt, to tell one said twice (by the session,
    with the attempt, and from the events alone, without)."""
    return re.sub(r" attempt \S+", "", sentence)


def flagged_path(path: Path) -> Path:
    """Where a flagged table is written in place of ``path``
    (``<base>_presentations.csv`` -> ``<base>_presentations_flagged.csv``):
    a name no reader of presentation tables looks for."""
    return path.with_name(path.name[: -len(PRESENTATIONS_SUFFIX)] + FLAGGED_SUFFIX)


def presentations_csv_text(rows: Iterable[Mapping[str, Any]]) -> str:
    """The table as CSV text: ``PRESENTATION_COLUMNS`` in order, an empty
    cell for a value that is not known."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(PRESENTATION_COLUMNS)
    for row in rows:
        writer.writerow([_cell(row.get(name)) for name in PRESENTATION_COLUMNS])
    return buffer.getvalue()


def read_presentations(path: Path | str) -> list[dict[str, str]]:
    """The rows of a ``*_presentations.csv``, cells as text ("" for empty)."""
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]
