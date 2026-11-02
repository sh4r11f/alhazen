"""What a trial asks of its subject, for the live monitor's Trial view.

A task can say, per trial, what the alternatives were (:class:`Choice`), which
frames the trial is made of (:class:`Frame`), the items of a rapid stream
(:class:`StreamItem`) and a value the subject adjusts or a phase counts
(:class:`Readout`). They go on the :class:`~alhazen.task.plan.TrialPlan` that
``build_trial`` returns, are checked there, and travel with the trial's
picture to the page (task/schematic.py ``trial_view``). None of them changes
what a trial does or records: they describe it to the operator.

After the trial's row is written the session publishes the trial's result
(:func:`trial_result`): the chosen alternative matched against the choices,
whether it was correct, the response time and one line to print. Everything
here runs between trials, never inside the frame loop.

    TrialPlan(
        phases=[...],
        choices=(Choice("left", "Left", correct=True), Choice("right", "Right", correct=False)),
        frames=(Frame("Fixation", "500 ms"), Frame("Cue", "200 ms", event="CUE_ON")),
        result_line=lambda row: f"{row['response_key']} after {row['rt_ms']:.0f} ms",
    )
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

# A choice key that is a typed report rather than one key press, and one that is
# a saccade to a region (the region names which).
TYPED = "typed"
SACCADE = "saccade"
# What a stream item may be marked as.
STREAM_MARKS = ("target", "probe")

# Bounds that keep a trial's description something a page can draw.
_MAX_KEY = 32
_MAX_LABEL = 80
_MAX_NAME = 40
_MAX_STREAM_TEXT = 40
_MAX_CHOICES = 40
_MAX_FRAMES = 24
_MAX_STREAM = 400
_MAX_LINE = 200

# Where a row may say which key was pressed, in the order they are tried: the
# response phase's default first (task/phases/response.py), then names tasks
# have used for the same thing.
RESPONSE_KEY_FIELDS: tuple[str, ...] = (
    "response_key",
    "key",
    "chosen_key",
    "pressed_key",
    "resp_key",
    "response",
    "choice",
)
# Where a row may say which region a saccade chose.
REGION_FIELDS: tuple[str, ...] = (
    "chosen_region",
    "choice_region",
    "saccade_region",
    "landing_region",
    "target_region",
    "choice",
    "chosen",
    "response",
)
# Where a row may hold a typed report.
TYPED_FIELDS: tuple[str, ...] = (
    "typed_response",
    "typed",
    "typed_report",
    "report",
    "response_text",
)
# Where a row may hold the response time in milliseconds.
# Values a row writes when nothing was reported ("none" in a choice column on
# NO_RESPONSE, MISSED). They never name a chosen key or region.
NO_REPORT = frozenset({"none", "null", "nan", "na", "n/a", "no_response", "-"})


def _reported(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip().lower() not in NO_REPORT


RT_FIELDS: tuple[str, ...] = (
    "rt_ms",
    "response_time_ms",
    "saccade_latency_ms",
    "saccade_rt_ms",
)
# Prefixes of ``*_key`` columns that hold a secondary press (the key that
# started the trial, a premature one): read after every other key column.
_SECONDARY_PREFIXES: tuple[str, ...] = ("start", "early")


def _text(value: object, what: str, limit: int, *, empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string, got {type(value).__name__}")
    if not empty and not value.strip():
        raise ValueError(f"{what} must not be empty")
    if len(value) > limit:
        raise ValueError(f"{what} must be at most {limit} characters, got {len(value)}")
    return value


def _optional_text(value: object, what: str, limit: int) -> str | None:
    return None if value is None else _text(value, what, limit)


def _number(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{what} must be finite, got {value!r}")
    return number


@dataclass(frozen=True)
class Choice:
    """One alternative the subject may choose on this trial.

    ``key`` is the key name as the response phase records it (``"space"``,
    ``"left"``, ``"f"``, ``"1"``), ``"typed"`` for a typed report, or
    ``"saccade"`` for a gaze choice, with ``region`` naming the plan region it
    lands in. ``label`` is the alternative in words ("Same", "Target present").
    ``correct`` says whether choosing it is right on this trial; None for a
    judgment or a match with no right answer."""

    key: str
    label: str
    correct: bool | None = None
    region: str | None = None

    def __post_init__(self) -> None:
        _text(self.key, "Choice.key", _MAX_KEY)
        _text(self.label, "Choice.label", _MAX_LABEL)
        if self.correct is not None and not isinstance(self.correct, bool):
            raise ValueError(f"Choice.correct must be True, False or None, got {self.correct!r}")
        _optional_text(self.region, "Choice.region", _MAX_NAME)
        if self.key == SACCADE and self.region is None:
            raise ValueError(
                f"Choice {self.label!r}: a saccade choice names its region (region=...)"
            )

    def payload(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "correct": self.correct,
            "region": self.region,
        }


@dataclass(frozen=True)
class Frame:
    """One frame of the trial's sequence, as the filmstrip shows it.

    ``duration`` is how long it lasts, in words ("500 ms", "until response").
    ``event`` is the task event whose emission starts it; the Trial view lights
    the frame when that event is emitted. A frame with no event is drawn but
    never lit. A schematic shape whose ``phase`` names this frame is drawn in
    its mini picture."""

    name: str
    duration: str | None = None
    event: str | None = None

    def __post_init__(self) -> None:
        _text(self.name, "Frame.name", _MAX_NAME)
        _optional_text(self.duration, "Frame.duration", _MAX_NAME)
        _optional_text(self.event, "Frame.event", 64)

    def payload(self) -> dict[str, Any]:
        return {"name": self.name, "duration": self.duration, "event": self.event}


@dataclass(frozen=True)
class StreamItem:
    """One item of a rapid serial stream (a letter, a digit), marked
    ``"target"`` or ``"probe"`` when it is one."""

    text: str
    mark: str | None = None

    def __post_init__(self) -> None:
        _text(self.text, "StreamItem.text", _MAX_STREAM_TEXT, empty=True)
        if self.mark is not None and self.mark not in STREAM_MARKS:
            raise ValueError(
                f"StreamItem.mark must be one of {STREAM_MARKS} or None, got {self.mark!r}"
            )

    def payload(self) -> dict[str, Any]:
        return {"text": self.text, "mark": self.mark}


@dataclass(frozen=True)
class Readout:
    """A value the trial adjusts or counts, drawn as a scale on the page.

    Phases publish its live value with ``ctx.publish_value(name, value)``
    (at most ten times a second reach the page). ``lo`` and ``hi`` bound the
    scale (``log`` draws it logarithmically and needs ``lo > 0``); ``start`` is
    where this trial's value started. ``record_key`` is the row column holding
    the trial's final value: the session keeps those finals and the page draws
    the earlier ones of the same ``group`` (a staircase, a condition) beside the
    live value. Also usable for a counter (flicker alternations) with no
    ``record_key``."""

    name: str
    label: str
    unit: str = ""
    lo: float = 0.0
    hi: float = 1.0
    log: bool = False
    start: float | None = None
    group: str | None = None
    record_key: str | None = None

    def __post_init__(self) -> None:
        _text(self.name, "Readout.name", _MAX_NAME)
        _text(self.label, "Readout.label", _MAX_LABEL)
        _text(self.unit, "Readout.unit", 16, empty=True)
        lo = _number(self.lo, "Readout.lo")
        hi = _number(self.hi, "Readout.hi")
        if not lo < hi:
            raise ValueError(f"Readout {self.name!r}: lo must be below hi, got {lo} and {hi}")
        if not isinstance(self.log, bool):
            raise ValueError(f"Readout.log must be True or False, got {self.log!r}")
        if self.log and lo <= 0:
            raise ValueError(f"Readout {self.name!r}: a log scale needs lo > 0, got {lo}")
        if self.start is not None:
            start = _number(self.start, "Readout.start")
            if self.log and start <= 0:
                raise ValueError(
                    f"Readout {self.name!r}: a log scale cannot start at {start}; start must be > 0"
                )
        _optional_text(self.group, "Readout.group", _MAX_LABEL)
        _optional_text(self.record_key, "Readout.record_key", 64)

    def payload(self, history: Sequence[float] = ()) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "unit": self.unit,
            "lo": float(self.lo),
            "hi": float(self.hi),
            "log": self.log,
            "start": None if self.start is None else float(self.start),
            "group": self.group,
            "record_key": self.record_key,
            "history": [float(v) for v in history],
        }


def check_choices(choices: object, regions: Mapping[str, Any]) -> tuple[Choice, ...]:
    """``TrialPlan.choices`` as a tuple, or ValueError saying what is wrong."""
    items = _sequence(choices, "TrialPlan.choices", Choice, _MAX_CHOICES)
    seen: set[tuple[str, str | None]] = set()
    for choice in items:
        ident = (choice.key, choice.region)
        if ident in seen:
            raise ValueError(
                f"TrialPlan.choices: {choice.key!r} (region {choice.region!r}) is listed twice"
            )
        seen.add(ident)
        if choice.region is not None and choice.region not in regions:
            raise ValueError(
                f"TrialPlan.choices: {choice.label!r} names region {choice.region!r}, "
                f"which the plan does not have (regions: {sorted(regions) or 'none'})"
            )
    return items


def check_frames(frames: object) -> tuple[Frame, ...]:
    items = _sequence(frames, "TrialPlan.frames", Frame, _MAX_FRAMES)
    names = [frame.name for frame in items]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"TrialPlan.frames: frame names must be unique, repeated: {duplicates}")
    return items


def check_stream(stream: object) -> tuple[StreamItem, ...]:
    return _sequence(stream, "TrialPlan.stream", StreamItem, _MAX_STREAM)


def check_readout(readout: object) -> Readout:
    if not isinstance(readout, Readout):
        raise ValueError(f"TrialPlan.readout must be a Readout, got {type(readout).__name__}")
    return readout


def check_shape_phases(shapes: Sequence[Any], frames: Sequence[Frame]) -> None:
    """Every shape's ``phase`` names frames the plan has. Read with getattr so a
    shape without the attribute is simply whole-trial."""
    known = {frame.name for frame in frames}
    for shape in shapes:
        phase = getattr(shape, "phase", None)
        if phase is None:
            continue
        names = (phase,) if isinstance(phase, str) else tuple(phase)
        unknown = [name for name in names if name not in known]
        if unknown:
            raise ValueError(
                f"TrialPlan.schematic: shape {_shape_name(shape)!r} "
                f"is shown in frame(s) {unknown}, which TrialPlan.frames does not have "
                f"(frames: {sorted(known)})"
            )


def _shape_name(shape: Any) -> str:
    return str(getattr(shape, "name", None) or type(shape).__name__)


def _sequence(value: object, what: str, kind: type, limit: int) -> tuple[Any, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(
            f"{what} must be a sequence of {kind.__name__}, got {type(value).__name__}"
        )
    items = tuple(value)
    for i, item in enumerate(items):
        if not isinstance(item, kind):
            raise ValueError(f"{what}[{i}] must be a {kind.__name__}, got {type(item).__name__}")
    if len(items) > limit:
        raise ValueError(f"{what} holds {len(items)} items; at most {limit}")
    return items


# ---- the trial's result ---------------------------------------------------


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _row_text(row: Mapping[str, Any], fields: Sequence[str]) -> str | None:
    for name in fields:
        value = row.get(name)
        if isinstance(value, str) and value.strip():
            return value
    return None


# Words that mark a column as the trial's ANSWER, not the subject's report:
# probe_correct_key, correct_key, target_answer_key, expected_key.
def _is_answer_column(name: str) -> bool:
    parts = name.lower().split("_")
    return any(word in parts for word in ("correct", "answer", "expected", "solution"))


def _suffix_key_fields(row: Mapping[str, Any]) -> list[str]:
    """Row columns named ``<prefix>_key`` beyond the canonical ones, in a fixed
    order: by name, with ``start_*`` and ``early_*`` keys (a key that starts a
    trial, a premature press) after every other, so they are read only when
    no main response matched."""
    canonical = set(RESPONSE_KEY_FIELDS)
    names = [
        name
        for name in row
        if isinstance(name, str)
        and name.endswith("_key")
        and name not in canonical
        and not _is_answer_column(name)
    ]
    late = tuple(f"{prefix}_" for prefix in _SECONDARY_PREFIXES)
    return sorted(names, key=lambda name: (name.startswith(late), name))


def match_choice(
    row: Mapping[str, Any], choices: Sequence[Choice]
) -> tuple[Choice | None, str | None, str | None, str | None]:
    """The choice a row made: (matched choice or None, raw key, raw region,
    the column it was read from).

    A key choice matches the first of RESPONSE_KEY_FIELDS that holds its key;
    failing that, the first other ``<prefix>_key`` column (by name, ``start_``
    and ``early_`` last) whose value is a declared key. A saccade choice
    matches the first of REGION_FIELDS equal to its region; a typed choice
    matches when the row holds a typed report (TYPED_FIELDS) and no key
    choice matched. The raw key (canonical columns only) or region is kept
    even when no choice matches, so the page can still say what was pressed."""
    keys = [(name, row.get(name)) for name in RESPONSE_KEY_FIELDS]
    raw_key = next((k for _n, k in keys if _reported(k)), None)
    regions_seen = [(name, row.get(name)) for name in REGION_FIELDS]
    raw_region = next((r for _n, r in regions_seen if _reported(r)), None)
    by_key = {c.key: c for c in choices if c.key not in (SACCADE, TYPED)}
    for name, value in keys:
        if isinstance(value, str) and value in by_key:
            return by_key[value], value, None, name
    if by_key:
        for name in _suffix_key_fields(row):
            value = row.get(name)
            if isinstance(value, str) and value in by_key:
                return by_key[value], value, None, name
    saccades = [c for c in choices if c.key == SACCADE]
    for name, value in regions_seen:
        if not isinstance(value, str):
            continue
        for choice in saccades:
            if choice.region == value:
                return choice, SACCADE, value, name
    typed = next((c for c in choices if c.key == TYPED), None)
    if typed is not None:
        typed_field = next(
            (f for f in TYPED_FIELDS if isinstance(row.get(f), str) and row[f].strip()), None
        )
        if typed_field is not None:
            return typed, TYPED, None, typed_field
    return None, raw_key, raw_region if saccades else None, None


def response_time_ms(row: Mapping[str, Any], field: str | None = None) -> float | None:
    """The response time in ms: ``<prefix>_rt_ms`` of the column the choice
    was read from (``target_key`` -> ``target_rt_ms``) when the row has it,
    else the first of RT_FIELDS. ``start_rt_ms`` and the like are never taken
    as the response's own time."""
    candidates: list[str] = []
    if field is not None and field.endswith("_key"):
        candidates.append(field[: -len("_key")] + "_rt_ms")
    candidates.extend(RT_FIELDS)
    for name in candidates:
        value = _finite(row.get(name))
        if value is not None:
            return value
    return None


def _verdict(correct: bool | None, outcome: str | None) -> str:
    if correct is True:
        return "correct"
    if correct is False:
        return "wrong"
    if outcome:
        return outcome.replace("_", " ").lower()
    return "no verdict"


def default_line(
    chosen_label: str | None, correct: bool | None, outcome: str | None, rt_ms: float | None
) -> str:
    """The line printed when the task gives none: ``Left · correct · 412 ms``,
    or ``No response · no response`` when nothing was chosen."""
    parts = [chosen_label if chosen_label else "No response", _verdict(correct, outcome)]
    if rt_ms is not None:
        parts.append(f"{rt_ms:.0f} ms")
    return " · ".join(parts)


# The result_line callbacks already reported as failing (by qualified name),
# so a callback that fails on every trial is said once, not once per trial.
_line_failures_reported: set[str] = set()


def _report_line_failure(callback: Callable[..., Any], problem: str) -> None:
    name = getattr(callback, "__qualname__", None) or repr(callback)
    if name in _line_failures_reported:
        return
    _line_failures_reported.add(name)
    log.warning("result_line %s %s; the default line is shown", name, problem)


def trial_result(
    row: Mapping[str, Any],
    choices: Sequence[Choice] | None = None,
    *,
    result_line: Callable[[dict[str, Any]], str | None] | None = None,
    values: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The result the Trial view prints under a trial's picture (see the wire
    document): outcome, success, completed, chosen_key, chosen_label,
    chosen_region, correct (bool or None), rt_ms, line and values.

    Never raises for the row's content: a malformed row gives None fields, and
    a ``result_line`` that raises or returns something other than a string is
    logged once and replaced by the default line."""
    outcome_value = row.get("outcome")
    outcome = outcome_value if isinstance(outcome_value, str) else None
    success_value = row.get("success")
    success = success_value if isinstance(success_value, bool) else None
    completed = bool(row.get("completed")) if isinstance(row.get("completed"), bool) else False
    choice, raw_key, raw_region, field = match_choice(row, choices or ())
    if choice is not None:
        chosen_key: str | None = choice.key
        chosen_label: str | None = choice.label
        chosen_region = choice.region
        correct = choice.correct
    else:
        chosen_key = raw_key if raw_key is not None else raw_region
        chosen_label = chosen_key
        chosen_region = raw_region
        correct = None
    if correct is None and isinstance(row.get("correct"), bool):
        correct = row["correct"]
    if row.get("completed") is False:
        # An anticipation, abort or fixation break is not a scored answer, even
        # when the key it recorded is a declared choice.
        correct = None
    rt_ms = response_time_ms(row, field)
    line: str | None = None
    if result_line is not None:
        try:
            produced = result_line(dict(row))
        except Exception as e:  # a task's callback must never end the session
            produced = None
            _report_line_failure(result_line, f"raised {type(e).__name__}: {e}")
        if isinstance(produced, str) and produced.strip():
            line = produced
        elif produced is not None:
            _report_line_failure(result_line, f"returned {produced!r}, not a string")
    if line is None:
        line = default_line(chosen_label, correct, outcome, rt_ms)
    clean_values = {
        str(k): v for k, v in ((k, _finite(v)) for k, v in (values or {}).items()) if v is not None
    }
    return {
        "outcome": outcome,
        "success": success,
        "completed": completed,
        "chosen_key": chosen_key,
        "chosen_label": chosen_label,
        "chosen_region": chosen_region,
        "correct": correct,
        "rt_ms": rt_ms,
        "line": line[:_MAX_LINE],
        "values": clean_values,
    }


def choice_labels(choices: Sequence[Choice]) -> dict[str, str]:
    """Raw response name -> label, for the responses panel's display twins:
    a key choice by its key, a saccade choice by its region."""
    labels: dict[str, str] = {}
    for choice in choices:
        if choice.key == SACCADE:
            if choice.region is not None:
                labels[choice.region] = choice.label
        elif choice.key != TYPED:
            labels[choice.key] = choice.label
    return labels
