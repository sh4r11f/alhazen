"""Measured differences between two ``Evidence`` records: a reference and a candidate.

Pure functions; nothing is executed and nothing is scored. Two implementations of one
experiment may call their columns, conditions, phases and outcomes anything, so only what
does not depend on a name is compared:

- whether each session finished, and how many sessions, trials and completed trials;
- the design: how many trials each different condition got (the counts, sorted, never the
  labels) and how many completed trials each block held, a block ending at alhazen's own
  block-break event;
- timing: each rendered trial as its pictures' durations; the time from a key press to the
  next picture; and, in both clock conditions, the time between trials;
- keys: how often each key was pressed, how often a press was followed by an event within
  a frame, and how the trials it was pressed in ended (alhazen's ``completed`` and
  ``success``).

Sessions are paired by what they contain (``pair_sessions``), never by their names or
their order alone. Rendered trials are paired by their
pictures: first those whose durations agree exactly, then, among trials with the same
number and kind of pictures, in order of duration. Whatever has no partner is a row with
``aligned`` False. A picture that ends with a key press (one read during its last two frames)
lasts as long as the subject took, so it is marked and its duration is not compared.

Every ``Row`` says what was measured, the value in each experiment, the difference
(candidate minus reference for numbers) and where in each record the value comes from.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from alhazen.agent.tuning.evidence import Evidence, ending

CLOCKS = ("still", "moving")
MOVING_RUN = 3  # this many pictures of one frame each, in a row, are one moving stretch


@dataclass(frozen=True)
class Row:
    measure: str
    reference: Any
    candidate: Any
    difference: Any
    reference_at: str
    candidate_at: str
    aligned: bool = True

    @property
    def differs(self) -> bool:
        """Whether the two values differ, or could not be put side by side."""
        return not self.aligned or _nonzero(self.difference)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _nonzero(difference: Any) -> bool:
    if isinstance(difference, Mapping):
        return any(_nonzero(v) for v in difference.values())
    if isinstance(difference, list | tuple):
        return any(_nonzero(v) for v in difference)
    if isinstance(difference, str):
        return difference not in ("same", "key")
    return bool(difference)


def difference(reference: Any, candidate: Any) -> Any:
    """Candidate minus reference for numbers, item by item for lists of one length and
    key by key for mappings; otherwise "same" or "different"."""
    if _is_number(reference) and _is_number(candidate):
        return round(candidate - reference, 3)
    if isinstance(reference, Mapping) and isinstance(candidate, Mapping):
        return {
            key: difference(reference.get(key, 0), candidate.get(key, 0))
            for key in sorted({*reference, *candidate}, key=str)
        }
    if (
        isinstance(reference, list)
        and isinstance(candidate, list)
        and len(reference) == len(candidate)
    ):
        return [difference(a, b) for a, b in zip(reference, candidate, strict=True)]
    return "same" if reference == candidate else "different"


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def differences(rows: Sequence[Row]) -> list[Row]:
    """The rows whose values differ or that could not be aligned."""
    return [row for row in rows if row.differs]


def compare(
    reference: Evidence | Mapping[str, Any], candidate: Evidence | Mapping[str, Any]
) -> list[Row]:
    """Every measured row for the two records, equal or not."""
    ref = reference.as_dict() if isinstance(reference, Evidence) else reference
    cand = candidate.as_dict() if isinstance(candidate, Evidence) else candidate
    ours, theirs = list(ref.get("sessions") or []), list(cand.get("sessions") or [])
    rows = [_row("sessions", len(ours), len(theirs), "sessions", "sessions")]
    rows += _not_produced(ref, cand)
    pairs, left, right = pair_sessions(ours, theirs)
    rows.append(
        Row(
            "session pairing (reference session, candidate session)",
            [_label(i, ours[i]) for i, _ in pairs],
            [_label(j, theirs[j]) for _, j in pairs],
            None,
            "sessions",
            "sessions",
            aligned=not left and not right,
        )
    )
    for i, j in pairs:
        rows += _session(i, ours[i], theirs[j], f"sessions/{i}", f"sessions/{j}")
    for side, alone, sessions in ((0, left, ours), (1, right, theirs)):
        for index in alone:
            label, at = _label(index, sessions[index]), f"sessions/{index}"
            rows.append(
                Row(
                    f"{'candidate' if side else 'reference'} session {index + 1}, not paired",
                    None if side else label,
                    label if side else None,
                    None,
                    "" if side else at,
                    at if side else "",
                    aligned=False,
                )
            )
    return rows


def _label(index: int, session: Mapping[str, Any]) -> str:
    """A session as a person would name it. Shown, never compared."""
    return (
        f"{index + 1}: {session.get('task')} "
        f"({session.get('parameters') or 'its own parameters'}), seed {session.get('seed')}"
    )


def session_distance(ref: Mapping[str, Any], cand: Mapping[str, Any]) -> tuple[int, ...]:
    """How unlike two sessions are, most important first: whether one finished on the
    still clock and the other did not; the difference in the number of different
    conditions; the trials that would have to move for the completed trials per condition
    (sorted, shorter list padded with zeros) to be equal; the same for the completed
    trials per block; the rendered trials left without a partner of exactly equal picture
    durations."""
    finished = [_run(s, "still").get("outcome") == "finished" for s in (ref, cand)]
    ours, theirs = condition_counts(ref), condition_counts(cand)
    a, b = [segments(t) for t in _rendered(ref)], [segments(t) for t in _rendered(cand)]
    exact = _pair_pass(a, b, list(range(len(a))), list(range(len(b))), exact=True)
    return (
        int(finished[0] != finished[1]),
        abs(len(ours) - len(theirs)),
        _apart(ours, theirs),
        _apart(block_counts(ref), block_counts(cand)),
        len(a) + len(b) - 2 * len(exact),
    )


def _apart(ours: Sequence[int], theirs: Sequence[int]) -> int:
    size = max(len(ours), len(theirs))
    one, other = [*ours, *[0] * size][:size], [*theirs, *[0] * size][:size]
    return sum(abs(x - y) for x, y in zip(one, other, strict=True))


def pair_sessions(
    ours: Sequence[Mapping[str, Any]], theirs: Sequence[Mapping[str, Any]]
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Pairs of (reference session, candidate session) by position in each record, and the
    positions left without a partner on each side.

    Only sessions run with the same seed can be paired. Every such pair has a distance
    (``session_distance``), followed by how far apart the two are in their records'
    order. The pair with the smallest distance is taken, then the smallest among the
    sessions that remain, until one side has none left for that seed. So two records of
    the same sessions in a different order pair each session with itself, sessions that
    cannot be told apart by what they did pair in order, and a record with more sessions
    leaves the least alike without a partner."""
    candidates = sorted(
        (*session_distance(a, b), abs(i - j), i, j)
        for i, a in enumerate(ours)
        for j, b in enumerate(theirs)
        if a.get("seed") == b.get("seed")
    )
    pairs: list[tuple[int, int]] = []
    left, right = set(range(len(ours))), set(range(len(theirs)))
    for *_, i, j in candidates:
        if i in left and j in right:
            pairs.append((i, j))
            left.remove(i)
            right.remove(j)
    return sorted(pairs), sorted(left), sorted(right)


def _not_produced(ref: Mapping[str, Any], cand: Mapping[str, Any]) -> list[Row]:
    """A part either record lacks was not measured, so it is not aligned: two records
    with nothing in them are not two experiments that agree."""
    whys: dict[str, tuple[list[str], list[str]]] = {}
    for side, record in enumerate((ref, cand)):
        for missing in record.get("not_produced") or []:
            if isinstance(missing, Mapping):
                part = str(missing.get("part"))
                whys.setdefault(part, ([], []))[side].append(str(missing.get("why")))
    return [
        Row(
            f"not produced: {part}",
            ours or None,
            theirs or None,
            None,
            "not_produced" if ours else "",
            "not_produced" if theirs else "",
            aligned=False,
        )
        for part, (ours, theirs) in sorted(whys.items())
    ]


def _row(measure: str, reference: Any, candidate: Any, ref_at: str, cand_at: str) -> Row:
    return Row(measure, reference, candidate, difference(reference, candidate), ref_at, cand_at)


def _session(
    index: int, ref: Mapping[str, Any], cand: Mapping[str, Any], at: str, cand_at: str
) -> list[Row]:
    """One pair's rows, named by the reference's session; ``where`` is a place below a
    session, the same in both records."""
    name = f"session {index + 1}"
    rows: list[Row] = []

    def both(measure: str, function: Any, where: str) -> None:
        rows.append(
            _row(
                f"{name}: {measure}",
                function(ref),
                function(cand),
                f"{at}/{where}",
                f"{cand_at}/{where}",
            )
        )

    for clock in CLOCKS:
        where = f"runs/{clock}"
        both(f"outcome ({clock} clock)", lambda s, c=clock: _run(s, c).get("outcome"), where)
        both(
            f"trials built ({clock} clock)",
            lambda s, c=clock: len(_trials(s, c)),
            where + "/trials",
        )
        both(
            f"trials recorded ({clock} clock)",
            lambda s, c=clock: len(_rows(s, c)),
            where + "/trials",
        )
        both(
            f"trials completed ({clock} clock)",
            lambda s, c=clock: len(_completed(s, c)),
            where + "/trials",
        )
    still = "runs/still"
    both("design: different conditions", lambda s: len(condition_counts(s)), still + "/trials")
    both("design: completed trials per condition", condition_counts, still + "/trials")
    both("design: share of trials per condition", condition_shares, still + "/trials")
    both("design: blocks", lambda s: len(block_counts(s)), still + "/events")
    both("design: completed trials per block", block_counts, still + "/events")
    for clock in CLOCKS:
        where = f"runs/{clock}/events"
        for measure, values in intervals(_run(ref, clock)).items():
            theirs = intervals(_run(cand, clock))[measure]
            rows.append(
                _row(
                    f"{name}: {measure}, ms ({clock} clock)",
                    summary(values),
                    summary(theirs),
                    f"{at}/{where}",
                    f"{cand_at}/{where}",
                )
            )
    rows += _pictures(name, ref, cand, at, cand_at)
    both(
        "key press to the next picture, frames",
        lambda s: summary(press_to_picture(s)),
        "rendered/trials",
    )
    pressed, pressed_too = key_table(ref), key_table(cand)
    for key in sorted({*pressed, *pressed_too}):
        for field in ("presses", "followed by an event within a frame", "trials ended as"):
            empty: Any = {} if field == "trials ended as" else 0
            rows.append(
                _row(
                    f"{name}: key {key!r}: {field}",
                    pressed.get(key, {}).get(field, empty),
                    pressed_too.get(key, {}).get(field, empty),
                    f"{at}/{still}/keys",
                    f"{cand_at}/{still}/keys",
                )
            )
    return rows


# ------------------------------------------------------------------ one session's facts
def _run(session: Mapping[str, Any], clock: str) -> Mapping[str, Any]:
    run = (session.get("runs") or {}).get(clock)
    return run if isinstance(run, Mapping) else {}


def _trials(session: Mapping[str, Any], clock: str) -> list[Mapping[str, Any]]:
    return list(_run(session, clock).get("trials") or [])


def _rows(session: Mapping[str, Any], clock: str) -> list[Mapping[str, Any]]:
    return [t for t in _trials(session, clock) if t.get("recorded")]


def _completed(session: Mapping[str, Any], clock: str) -> list[Mapping[str, Any]]:
    return [t for t in _rows(session, clock) if (t.get("alhazen") or {}).get("completed") is True]


def condition_counts(session: Mapping[str, Any]) -> list[int]:
    """How many completed trials each different condition got, largest first."""
    counts = Counter(
        json.dumps(t.get("condition"), sort_keys=True) for t in _completed(session, "still")
    )
    return sorted(counts.values(), reverse=True)


def condition_shares(session: Mapping[str, Any]) -> list[float]:
    counts = condition_counts(session)
    return [round(count / sum(counts), 4) for count in counts]


def block_counts(session: Mapping[str, Any]) -> list[int]:
    """Completed trials in each block, in order: a block ends at a block break."""
    breaks = [
        e["t"]
        for e in _run(session, "still").get("events") or []
        if e.get("name") == "PAUSED" and (e.get("payload") or {}).get("reason") == "block_break"
    ]
    counts = [0] * (len(breaks) + 1)
    for trial in _completed(session, "still"):
        written = trial.get("t_written")
        if written is not None:
            counts[sum(1 for t in breaks if t < written)] += 1
    return counts


def intervals(run: Mapping[str, Any]) -> dict[str, list[float]]:
    """The times between trials of one run, in ms, from alhazen's own TRIAL_START and
    TRIAL_END and the key presses between them. A gap with a pause in it is left out."""
    out: dict[str, list[float]] = {
        "trial end to the next trial start": [],
        "key press to the next trial start": [],
        "key press to the key press of the next trial": [],
    }
    keys = sorted(k["t"] for k in run.get("keys") or [])
    started: float | None = None
    ended: float | None = None
    press: float | None = None  # the last press of the trial that ended last
    for event in run.get("events") or []:
        name, t = event.get("name"), event.get("t")
        if name == "PAUSED":
            ended = press = None
        elif name == "TRIAL_START":
            if ended is not None:
                out["trial end to the next trial start"].append((t - ended) * 1000)
                if press is not None:
                    out["key press to the next trial start"].append((t - press) * 1000)
            started = t
        elif name == "TRIAL_END" and started is not None:
            inside = [k for k in keys if started <= k <= t]
            if press is not None and inside and ended is not None:
                out["key press to the key press of the next trial"].append(
                    (inside[-1] - press) * 1000
                )
            press = inside[-1] if inside else None
            ended, started = t, None
    return out


def summary(values: Sequence[float]) -> dict[str, float | int]:
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "min": round(min(values), 3),
        "median": round(statistics.median(values), 3),
        "max": round(max(values), 3),
    }


def key_table(session: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """For each key of the still-clock run: presses, presses an event followed within one
    frame, and how the trials they were pressed in ended."""
    run = _run(session, "still")
    frame = float(session.get("frame_s") or 1 / 60)
    stamps = sorted(e["t"] for e in run.get("events") or [])
    endings = {t.get("n"): t.get("alhazen") or {} for t in _rows(session, "still")}
    table: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "presses": 0,
            "followed by an event within a frame": 0,
            "trials ended as": Counter(),
        }
    )
    for press in run.get("keys") or []:
        entry = table[str(press.get("key"))]
        entry["presses"] += 1
        t = press["t"]
        if any(t - 1e-9 <= stamp <= t + frame + 1e-6 for stamp in stamps):
            entry["followed by an event within a frame"] += 1
        entry["trials ended as"][ending(endings.get(press.get("n")))] += 1
    return {
        key: {**entry, "trials ended as": dict(sorted(entry["trials ended as"].items()))}
        for key, entry in table.items()
    }


# ------------------------------------------------------------------ rendered trials
def segments(trial: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A rendered trial as stretches: ``fixed`` (one picture), ``key`` (one picture that
    ended with a key press) or ``moving`` (a run of pictures of one frame each)."""
    out: list[dict[str, Any]] = []
    run: list[Mapping[str, Any]] = []

    def close() -> None:
        if len(run) >= MOVING_RUN:
            out.append(
                {
                    "kind": "moving",
                    "frames": sum(p["frames"] for p in run),
                    "ms": round(sum(p["ms"] for p in run), 3),
                }
            )
        else:
            out.extend(_segment(p) for p in run)
        run.clear()

    for picture in trial.get("pictures") or []:
        if picture.get("frames") == 1 and not _ends_with_key(picture):
            run.append(picture)
        else:
            close()
            out.append(_segment(picture))
    close()
    return out


def _ends_with_key(picture: Mapping[str, Any]) -> bool:
    """A press ends a picture when it was read during one of its last two frames: the
    engine reads the keys, shows the frame it had already drawn, and the next one differs."""
    last = picture["first_frame"] + picture["frames"] - 1
    return any(key.get("frame", -1) >= last - 1 for key in picture.get("keys") or [])


def _segment(picture: Mapping[str, Any]) -> dict[str, Any]:
    kind = "key" if _ends_with_key(picture) else "fixed"
    return {"kind": kind, "frames": picture["frames"], "ms": picture["ms"]}


def _shown(stretches: Sequence[Mapping[str, Any]], unit: str) -> list[Any]:
    return [s[unit] if s["kind"] == "fixed" else {s["kind"]: s[unit]} for s in stretches]


def _stretch_difference(
    ours: Sequence[Mapping[str, Any]], theirs: Sequence[Mapping[str, Any]], unit: str
) -> list[Any]:
    return [
        "key" if a["kind"] == "key" else round(b[unit] - a[unit], 3)
        for a, b in zip(ours, theirs, strict=True)
    ]


def _signature(stretches: Sequence[Mapping[str, Any]], exact: bool) -> tuple[Any, ...]:
    return tuple(
        (s["kind"], s["frames"] if exact and s["kind"] != "key" else None) for s in stretches
    )


def pair_trials(
    ours: Sequence[Sequence[Mapping[str, Any]]], theirs: Sequence[Sequence[Mapping[str, Any]]]
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Pairs of (reference trial, candidate trial) by position in each list, and the
    positions left without a partner on each side: see the module's text."""
    left, right = list(range(len(ours))), list(range(len(theirs)))
    pairs = _pair_pass(ours, theirs, left, right, exact=True)
    pairs += _pair_pass(ours, theirs, left, right, exact=False)
    return sorted(pairs), sorted(left), sorted(right)


def _pair_pass(
    ours: Sequence[Sequence[Mapping[str, Any]]],
    theirs: Sequence[Sequence[Mapping[str, Any]]],
    left: list[int],
    right: list[int],
    *,
    exact: bool,
) -> list[tuple[int, int]]:
    """One pass of ``pair_trials`` over the positions still in ``left`` and ``right``,
    which lose the ones it pairs."""
    pairs: list[tuple[int, int]] = []
    waiting: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for j in right:
        waiting[_signature(theirs[j], exact)].append(j)
    if not exact:
        left.sort(key=lambda i: [s["frames"] for s in ours[i]])
        for group in waiting.values():
            group.sort(key=lambda j: [s["frames"] for s in theirs[j]])
    for i in list(left):
        found = waiting.get(_signature(ours[i], exact))
        if found:
            j = found.pop(0)
            pairs.append((i, j))
            left.remove(i)
            right.remove(j)
    return pairs


def _rendered(session: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return list((session.get("rendered") or {}).get("trials") or [])


def _pictures(
    name: str, ref: Mapping[str, Any], cand: Mapping[str, Any], at: str, cand_at: str
) -> list[Row]:
    ours, theirs = _rendered(ref), _rendered(cand)
    where, there = f"{at}/rendered/trials", f"{cand_at}/rendered/trials"
    rows = [_row(f"{name}: rendered trials", len(ours), len(theirs), where, there)]
    missing = [int((s.get("rendered") or {}).get("missing") or 0) for s in (ref, cand)]
    if any(missing) and (ours or theirs):
        # Part of what was asked for: equal counts of what was rendered say nothing of
        # the trials that were not. (Nothing rendered at all is "not produced: pictures".)
        rows.append(
            Row(
                f"{name}: trials asked for and not rendered",
                missing[0],
                missing[1],
                None,
                f"{at}/rendered",
                f"{cand_at}/rendered",
                aligned=False,
            )
        )
    a, b = [segments(t) for t in ours], [segments(t) for t in theirs]
    pairs, left, right = pair_trials(a, b)
    for i, j in pairs:
        for unit in ("frames", "ms"):
            rows.append(
                Row(
                    f"{name}: rendered trial, picture durations in {unit}",
                    _shown(a[i], unit),
                    _shown(b[j], unit),
                    _stretch_difference(a[i], b[j], unit),
                    f"{where}/{i}/pictures",
                    f"{there}/{j}/pictures",
                )
            )
    for i in left:
        rows.append(
            Row(
                f"{name}: rendered trial, picture durations in frames",
                _shown(a[i], "frames"),
                None,
                None,
                f"{where}/{i}/pictures",
                "",
                aligned=False,
            )
        )
    for j in right:
        rows.append(
            Row(
                f"{name}: rendered trial, picture durations in frames",
                None,
                _shown(b[j], "frames"),
                None,
                "",
                f"{there}/{j}/pictures",
                aligned=False,
            )
        )
    return rows


def press_to_picture(session: Mapping[str, Any]) -> list[float]:
    """Frames from each key press in a rendered trial to the next picture of that trial."""
    out: list[float] = []
    for trial in _rendered(session):
        pictures = trial.get("pictures") or []
        for index, picture in enumerate(pictures[:-1]):
            following = pictures[index + 1]["first_frame"]
            out += [following - key["frame"] for key in picture.get("keys") or []]
    return out


__all__ = [
    "Row",
    "block_counts",
    "compare",
    "condition_counts",
    "difference",
    "differences",
    "intervals",
    "key_table",
    "pair_sessions",
    "pair_trials",
    "press_to_picture",
    "segments",
    "session_distance",
    "summary",
]
