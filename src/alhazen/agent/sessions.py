"""The completed simulated session of a drafted experiment (new experiments only).

The crash check (``isolated._settle_simulation``) asks whether a short session runs at all.
This asks more of a finite task with fixed conditions: that the whole session ran and its
trial records hold the trials that were expected before anything was run. The expectation
is stated once, with the plan, and never changes afterwards; the records are read from the
session the checker ran itself, never from what a model says happened.

It checks execution and recording only: not what was drawn, and not what a person perceives.
"""

from __future__ import annotations

import csv
import io
import json
import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alhazen.agent import readback

MAX_CONDITIONS = 12
MAX_TRIALS_PER_CONDITION = 50
MAX_TOTAL_TRIALS = 120  # the session runs in real time inside one check step
MAX_RECORD_BYTES = 4 * 1024 * 1024
MAX_ROWS = 2_000
EVIDENCE_CHARS = 4_000
EVIDENCE = ("trials", "log", "events")
# A session stopped at its time limit was still running trials when the last one ended no
# longer before the stop than the larger of these: so many typical trials, so many seconds.
STALL_TRIALS = 3
STALL_SECONDS = 5.0

_COLUMN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_FALSE = ("false", "0", "no", "")


def canon(value: Any) -> str:
    """One spelling per value, so ``-10``, ``-10.0`` and ``"-10.00"`` are the same
    condition whether it came from JSON, a CSV cell or a journal row."""
    if isinstance(value, bool):
        return str(value).lower()
    text = str(value).strip()
    try:
        number = float(text)
    except ValueError:
        return text
    if number != number or number in (float("inf"), float("-inf")):
        return text
    return format(number, ".12g")


@dataclass(frozen=True)
class Expected:
    value: str
    trials: int
    response: str | None  # None: the response is reported, not checked


@dataclass(frozen=True)
class Expectation:
    """What a completed session must have recorded, fixed before the first run."""

    condition_column: str
    response_column: str
    conditions: tuple[Expected, ...]

    @property
    def total(self) -> int:
        return sum(c.trials for c in self.conditions)

    def describe(self) -> str:
        rows = "; ".join(
            f"{self.condition_column}={c.value}: {c.trials} completed trial"
            f"{'s' if c.trials != 1 else ''}"
            + (f", {self.response_column}={c.response}" if c.response is not None else "")
            for c in self.conditions
        )
        return f"{self.total} completed trials in one session ({rows})"

    def as_dict(self) -> dict[str, Any]:
        return {
            "conditionColumn": self.condition_column,
            "responseColumn": self.response_column,
            "conditions": [
                {"value": c.value, "trials": c.trials, "response": c.response}
                for c in self.conditions
            ],
            "total": self.total,
        }


def parse(data: Any) -> Expectation | None:
    """The plan's ``session`` object, checked. None when the plan states none (the task is
    not a finite fixed-condition one, or the plan does not say); ValueError naming what is
    wrong with one that is stated."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("the plan's session is not an object")
    column = data.get("condition_column")
    response_column = data.get("response_column", "response_key")
    for name, what in ((column, "condition_column"), (response_column, "response_column")):
        if not isinstance(name, str) or not _COLUMN.match(name):
            raise ValueError(f"the plan's session {what} is not a trial-record column name")
    entries = data.get("conditions")
    if not isinstance(entries, list) or not entries:
        raise ValueError("the plan's session lists no conditions")
    if len(entries) > MAX_CONDITIONS:
        raise ValueError(
            f"the plan's session lists {len(entries)} conditions; at most {MAX_CONDITIONS} "
            "are checked"
        )
    conditions: list[Expected] = []
    for entry in entries:
        if not isinstance(entry, dict) or isinstance(entry.get("value"), (dict, list, type(None))):
            raise ValueError("each session condition is an object with a value and trials")
        value = canon(entry["value"])
        trials = entry.get("trials")
        if isinstance(trials, bool) or not isinstance(trials, int):
            raise ValueError(f"session condition {value!r} has no whole number of trials")
        if not 1 <= trials <= MAX_TRIALS_PER_CONDITION:
            raise ValueError(
                f"session condition {value!r} expects {trials} trials; 1 to "
                f"{MAX_TRIALS_PER_CONDITION} are checked"
            )
        response = entry.get("response")
        if response is not None and (
            isinstance(response, (dict, list)) or not str(response).strip()
        ):
            raise ValueError(f"session condition {value!r} has an unusable response")
        if any(c.value == value for c in conditions):
            raise ValueError(f"the plan's session names condition {value!r} twice")
        conditions.append(
            Expected(value, trials, None if response is None else canon(response)[:40])
        )
    expectation = Expectation(str(column), str(response_column), tuple(conditions))
    if expectation.total > MAX_TOTAL_TRIALS:
        raise ValueError(
            f"the plan's session expects {expectation.total} trials; at most "
            f"{MAX_TOTAL_TRIALS} are run in a draft check"
        )
    return expectation


@dataclass(frozen=True)
class Row:
    """One condition, expected and recorded."""

    value: str
    expected_trials: int
    completed: int
    expected_response: str | None
    responses: tuple[tuple[str, int], ...]

    def recorded(self) -> str:
        return ", ".join(f"{key} x{count}" for key, count in self.responses) or "none"

    def as_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "expectedTrials": self.expected_trials,
            "completed": self.completed,
            "expectedResponse": self.expected_response,
            "responses": dict(self.responses),
        }


@dataclass(frozen=True)
class Result:
    """Fresh records of one session against the expectation."""

    expectation: Expectation
    rows: tuple[Row, ...]
    completed: int
    not_completed: int
    source: str  # where the records were read from
    finished: bool  # the process ended by itself, without an error
    mismatches: tuple[str, ...]
    # Stopped at the time limit while still running trials, with every trial recorded so far
    # as expected: the session is longer than the check can run, which is not a fault of the
    # code and not a pass.
    too_long: bool = False
    seconds: float = 0.0  # how long the session ran
    limit: float = 0.0  # how long it was allowed to run
    # Things a person should see that are not failures.
    notes: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.finished and not self.mismatches

    @property
    def status(self) -> str:
        return "completed" if self.ok else "too_long" if self.too_long else "mismatch"

    @property
    def seconds_per_trial(self) -> float:
        return self.seconds / self.completed if self.completed else 0.0

    def reason(self) -> str:
        """Why a too-long session was not confirmed, in one plain line."""
        e = self.expectation
        return (
            f"the session is longer than the check can run; {self.completed} of {e.total} "
            f"trials recorded and all matched so far ({self.seconds_per_trial:.1f} s per trial, "
            f"about {self.seconds_per_trial * e.total:.0f} s for the whole session, limit "
            f"{self.limit:.0f} s)"
        )

    def line(self) -> str:
        e = self.expectation
        rows = "; ".join(
            f"{e.condition_column}={r.value}: {r.completed} of {r.expected_trials} completed, "
            f"{e.response_column} {r.recorded()}"
            + (f" (expected {r.expected_response})" if r.expected_response is not None else "")
            for r in self.rows
        )
        head = (
            "Completed simulated session"
            if self.ok
            else "Simulated session too long to check"
            if self.too_long
            else "Simulated session NOT complete"
        )
        notes = "".join(f". Note: {n}" for n in self.notes)
        return f"{head}: {self.completed} of {e.total} trials. {rows}{notes}"

    def table(self) -> str:
        e = self.expectation
        out = [
            f"| {e.condition_column} | expected trials | completed | expected "
            f"{e.response_column} | recorded {e.response_column} |",
            "|---|---|---|---|---|",
        ]
        for r in self.rows:
            wanted = r.expected_response if r.expected_response is not None else "(not checked)"
            out.append(
                f"| {r.value} | {r.expected_trials} | {r.completed} | {wanted} | {r.recorded()} |"
            )
        return "\n".join(out)

    def as_dict(self) -> dict[str, Any]:
        timing: dict[str, Any] = {}
        if self.too_long:
            timing = {
                "reason": self.reason(),
                "secondsPerTrial": round(self.seconds_per_trial, 2),
                "projectedSeconds": round(self.seconds_per_trial * self.expectation.total, 1),
                "limitSeconds": round(self.limit, 1),
            }
        return {
            "status": self.status,
            "ok": self.ok,
            "notes": list(self.notes),
            **timing,
            "expected": self.expectation.as_dict(),
            "conditions": [r.as_dict() for r in self.rows],
            "completed": self.completed,
            "notCompleted": self.not_completed,
            "records": self.source,
            "mismatches": list(self.mismatches),
            "table": self.table(),
            "line": self.line(),
            "scope": (
                "execution and recording in a simulated session; not what was shown on the "
                "screen or what a person perceives"
            ),
        }


def _is_completed(row: Mapping[str, Any]) -> bool:
    return str(row.get("completed", "true")).strip().lower() not in _FALSE


def read(work: Path) -> tuple[list[dict[str, Any]], str]:
    """The trial rows of the session whose data folder is ``work`` and where they came
    from: the trials file of a session that ended, else the journal a running session
    appends to (all a session stopped at its time limit leaves). Written by sandboxed code:
    regular files inside ``work`` only (``readback``), size-capped, parsed as data only."""
    rows: list[dict[str, Any]] = []
    for path in readback.find(work, "*_trials.csv"):
        raw = readback.read(work, path, MAX_RECORD_BYTES, whole=True)
        if raw is None:
            continue
        try:
            found = list(csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"), newline="")))
        except csv.Error:
            continue
        rows += [dict(r) for r in found][: MAX_ROWS - len(rows)]
    if rows:
        return rows, "trials file"
    for path in readback.find(work, "*_journal.jsonl"):
        raw = readback.read(work, path, MAX_RECORD_BYTES, whole=True)
        if raw is None:
            continue
        for line in raw.decode("utf-8", "replace").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue  # a line cut off when the session was stopped
            if isinstance(item, dict) and item.get("type") == "trial":
                row = item.get("row")
                if isinstance(row, dict) and len(rows) < MAX_ROWS:
                    rows.append(row)
    return rows, "session journal (no trials file was written)" if rows else "no trial records"


_TRIAL_ENDED = re.compile(
    rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)[,.](\d{3}) INFO alhazen\.session\.runner: "
    rb"trial \d+ attempt \d+: (?![^\n]*not completed)[A-Z]",
    re.MULTILINE,
)


CLOCK_SLACK = 2.0  # seconds a trial's age may lie outside the session's own run


def trial_ages(work: Path, stopped: float, elapsed: float) -> list[float] | None:
    """How many seconds before ``stopped`` (``time.time()`` when the session was stopped)
    each completed trial ended, in order, from the times of the runner's ``trial N attempt
    M`` lines in the session log; None when there is no such time to read. The trial
    records' own times are on the session clock, which nothing ties to the stop; the log's
    are wall-clock times, and the check runs its sessions with ``TZ=UTC``
    (``isolated.Checker._env``), so they are read as UTC. A time that then falls after the
    stop or before the session began (it ran for ``elapsed`` seconds) was not written on
    that clock and cannot be trusted: no time was read."""
    ages: list[float] = []
    for path in readback.find(work, "session.log"):
        text = readback.read(work, path, MAX_RECORD_BYTES, whole=True)
        if text is None:
            return None
        for stamp, millis in _TRIAL_ENDED.findall(text):
            try:
                at = datetime.strptime(stamp.decode(), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
            written = at.replace(tzinfo=timezone.utc).timestamp() + int(millis) / 1000
            age = stopped - written
            if not -CLOCK_SLACK <= age <= elapsed + CLOCK_SLACK:
                return None
            ages.append(max(age, 0.0))
    return ages or None


def _stall(ages: Sequence[float] | None, completed: int, total: int, seconds: float, limit: float):
    """Why a session stopped at its limit with nothing wrong in its records was not simply
    too long, or None when it was: still running trials, and too many of them to fit."""
    if not ages or len(ages) != completed:
        return (
            "no time of the completed trials could be read from the session log, so it is "
            "not known whether the session was still running trials when it was stopped"
        )
    spans = [a - b for a, b in zip(ages, ages[1:], strict=False)]
    typical = statistics.median(spans) if spans else 0.0
    if ages[-1] > max(STALL_TRIALS * typical, STALL_SECONDS):
        took = f" (trials took about {typical:.1f} s each)" if spans else ""
        return f"no trial finished in the last {ages[-1]:.0f} s before the time limit{took}"
    projected = seconds / completed * total
    if projected <= limit:
        return (
            f"at {seconds / completed:.1f} s per trial the {total} trials should have taken "
            f"about {projected:.0f} s, within the limit of {limit:.0f} s, but the session "
            "did not end"
        )
    return None


def compare(
    expectation: Expectation,
    rows: Sequence[Mapping[str, Any]],
    source: str,
    *,
    finished: bool,
    timed_out: bool = False,
    seconds: float = 0.0,
    limit: float = 0.0,
    ages: Sequence[float] | None = None,
) -> Result:
    """``rows`` against ``expectation``. Only completed trials count; every difference is
    named, and a session that did not end by itself is incomplete whatever it recorded.
    One stopped at its time limit (after ``seconds`` of ``limit``) with nothing wrong in
    what it had recorded, while it was still running trials, is ``too_long`` rather than
    mismatched: trials still to come are not a fault, while a wrong response, an unexpected
    or over-full condition, an attempt that was not completed, or no completed trial at all
    is. So is a stall: ``ages`` (``trial_ages``) says when each completed trial ended, and
    a session whose last one ended long before the stop, or whose trials would have fitted
    in the limit, or whose trial times are not known, was not merely long."""
    e = expectation
    done = [r for r in rows if _is_completed(r)]
    counts: dict[str, int] = {}
    answers: dict[str, dict[str, int]] = {}
    for r in done:
        value = canon(r.get(e.condition_column, "")) if e.condition_column in r else "(missing)"
        counts[value] = counts.get(value, 0) + 1
        raw = r.get(e.response_column)
        key = canon(raw) if raw not in (None, "") else "(none)"
        per = answers.setdefault(value, {})
        per[key] = per.get(key, 0) + 1
    mismatches: list[str] = []
    fault = not done or len(done) != len(rows)
    if timed_out:
        mismatches.append(
            f"the session was stopped at its time limit after {len(done)} of {e.total} "
            "completed trials: incomplete"
        )
    elif not finished:
        mismatches.append(
            f"the session ended with an error after {len(done)} of {e.total} completed trials"
        )
    if done and all(e.condition_column not in r for r in done):
        mismatches.append(f"the trial records have no {e.condition_column} column")
        fault = True
    # A task nobody answers in (fixation only, passive viewing) records no response: the
    # column is required only when the plan states what at least one condition answers.
    answered = any(c.response is not None for c in e.conditions)
    if answered and done and all(e.response_column not in r for r in done):
        mismatches.append(f"the trial records have no {e.response_column} column")
        fault = True
    notes: list[str] = []
    if not answered and done and all(e.response_column not in r for r in done):
        notes.append(
            f"the trial records have no {e.response_column} column: the plan names it but "
            "states no expected response, so responses were not recorded and not checked"
        )
    table: list[Row] = []
    for c in e.conditions:
        got = counts.get(c.value, 0)
        seen = tuple(sorted(answers.get(c.value, {}).items()))
        table.append(Row(c.value, c.trials, got, c.response, seen))
        if got != c.trials:
            fault = fault or got > c.trials
            mismatches.append(
                f"{e.condition_column}={c.value}: {got} completed trials, expected {c.trials}"
            )
        wrong = sum(n for key, n in seen if key != c.response) if c.response is not None else 0
        if wrong:
            fault = True
            mismatches.append(
                f"{e.condition_column}={c.value}: {wrong} of {got} completed trials recorded "
                f"{e.response_column} other than {c.response} ({table[-1].recorded()})"
            )
    known = {c.value for c in e.conditions}
    for value in sorted(set(counts) - known):
        fault = True
        if value == "(missing)":
            continue
        table.append(Row(value, 0, counts[value], None, tuple(sorted(answers[value].items()))))
        mismatches.append(
            f"{e.condition_column}={value}: {counts[value]} completed trials of a condition "
            "that was not expected"
        )
    if timed_out and not fault:
        stalled = _stall(ages, len(done), e.total, seconds, limit)
        if stalled:
            fault = True
            mismatches.insert(1, stalled)
    too_long = timed_out and not fault
    return Result(
        e,
        tuple(table),
        len(done),
        len(rows) - len(done),
        source,
        finished,
        () if too_long else tuple(mismatches),
        too_long,
        seconds,
        limit,
        tuple(notes),
    )


def evidence(
    work: Path, rows: Sequence[Mapping[str, Any]], expectation: Expectation
) -> dict[str, str]:
    """Bounded excerpts of what the session left, kept after its directory is removed: the
    only things a repair may ask to see."""
    e = expectation
    columns = ["trial_index", "attempt", e.condition_column, e.response_column, "outcome"]
    columns += ["completed"]
    lines = [",".join(columns)] + [",".join(str(r.get(c, "")) for c in columns) for r in rows[:150]]
    out = {"trials": "\n".join(lines)[:EVIDENCE_CHARS], "log": "", "events": ""}
    for name, pattern, tail in (("log", "session.log", True), ("events", "*_events.csv", False)):
        for path in readback.find(work, pattern):
            raw = readback.read(work, path, MAX_RECORD_BYTES)
            if raw is None:
                continue
            text = raw.decode("utf-8", "replace").replace(str(work), "<check>")
            out[name] = text[-EVIDENCE_CHARS:] if tail else text[:EVIDENCE_CHARS]
            break
    return out


__all__ = [
    "EVIDENCE",
    "Expectation",
    "Expected",
    "Result",
    "Row",
    "canon",
    "compare",
    "evidence",
    "parse",
    "read",
]
