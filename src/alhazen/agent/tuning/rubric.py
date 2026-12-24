"""The rubric a review fills, as data, and the score, as a pure function.

Every item has three levels worth 1, 0.5 and 0 of its weight, and the weights add up to
100. ``needs`` names the kinds of evidence an item is judged from; an item for which one
of them is missing on either side is not assessed (its level is None). What is decided
here and not by a model:

- a candidate with no finished session scores 0, whatever else was found;
- a review with an item that was not assessed is incomplete and has no total;
- "runs a full session" is read from the recorded outcomes (``decided_by`` "code").
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

FULL, PARTIAL, NONE = "full", "partial", "none"
VALUES = {FULL: 1.0, PARTIAL: 0.5, NONE: 0.0}

# Kinds of evidence (``summary.available`` says which a pair of records holds).
SESSIONS = "sessions"  # the candidate's sessions were run
TRIALS = "trials"  # a paired session finished on both sides: trial tables and events
PICTURES = "pictures"  # every paired, finished session was rendered whole on both sides
IMAGES = "images"  # pictures of both sides are in the request and the model reads images
ANSWERS = "answers"  # the table of keys pressed per condition, on both sides
FILES = "files"  # every source file of both implementations is in the request, whole


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    weight: int
    needs: tuple[str, ...]
    full: str
    partial: str
    none: str
    decided_by: str = "reviewer"  # or "code"

    def meaning(self, level: str) -> str:
        return {FULL: self.full, PARTIAL: self.partial, NONE: self.none}[level]


ITEMS: tuple[Item, ...] = (
    Item(
        "runs",
        "Runs a full session",
        10,
        (SESSIONS,),
        full="Every session run.py declares finished on both clocks.",
        partial="At least one session finished on the still clock, and at least one run of "
        "a session did not finish or was not run.",
        none="No session finished on the still clock.",
        decided_by="code",
    ),
    Item(
        "design",
        "Design",
        20,
        (TRIALS,),
        full="Conditions, trials per condition, their proportions, blocks and sessions are "
        "those the methods state.",
        partial="Exactly one of these differs from the methods and the conditions "
        "themselves are the stated ones: the trials per condition or their proportions, "
        "the blocks, or the number of sessions.",
        none="A stated condition is missing or added, or more than one of the above "
        "differs from the methods.",
    ),
    Item(
        "timing",
        "Timing",
        20,
        (TRIALS, PICTURES),
        full="Every duration and interval the methods state is that number of frames at "
        "the evidence's refresh rate, on both clocks.",
        partial="Exactly one stated duration or interval is off, by at most two frames, "
        "or is right on the still clock and off only on the moving clock.",
        none="More than one stated duration or interval is off, one is off by more than "
        "two frames, or a stated phase is missing or out of order.",
    ),
    Item(
        "stimulus",
        "Stimulus",
        20,
        (PICTURES, IMAGES),
        full="What is drawn in each phase is what the methods describe: the elements, "
        "their size, position, colour and contrast, as far as the methods state them.",
        partial="Every stated element is drawn, and exactly one stated property of one "
        "element (size, position, colour, contrast or the like) differs.",
        none="A stated element is missing, an element the methods exclude is drawn, or "
        "more than one stated property differs.",
    ),
    Item(
        "responses",
        "Responses and feedback",
        15,
        (TRIALS, ANSWERS),
        full="The keys, which key counts as correct for each condition, when a response "
        "is accepted, and the feedback are those the methods state.",
        partial="Each condition's correct key is the stated one, and exactly one other "
        "stated property differs: the response window, or the feedback.",
        none="A key or which key counts as correct for a condition differs from the "
        "methods, or more than one other stated property differs.",
    ),
    Item(
        "unstated",
        "Unstated values declared",
        10,
        (FILES,),
        full="Every value the methods leave unstated that the candidate had to choose is "
        "declared as its own choice, in the code or the documentation, with the value.",
        partial="Exactly one such value is used without being declared.",
        none="More than one such value is used without being declared.",
    ),
    Item(
        "code",
        "Code and tests",
        5,
        (FILES,),
        full="The parameters the methods state are named values, not numbers repeated in "
        "the code, and the tests check the design, the timing and the answer keys "
        "against those values.",
        partial="The tests check only one or two of the design, the timing and the answer "
        "keys, or a stated parameter is a number repeated in the code.",
        none="There are no tests of the experiment's own behaviour, or the tests assert "
        "values that contradict the methods.",
    ),
)
assert sum(item.weight for item in ITEMS) == 100
GATE = "runs"  # the item whose lowest level makes the total 0


def item(item_id: str) -> Item:
    for found in ITEMS:
        if found.id == item_id:
            return found
    raise KeyError(item_id)


def as_data() -> list[dict[str, Any]]:
    return [asdict(found) for found in ITEMS]


def sha256() -> str:
    """Of the rubric as ``as_data`` gives it: a result says which rubric it was made with."""
    text = json.dumps(as_data(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Score:
    """``total`` is 0 to 100, or None when the review is not ``complete``. ``points`` has
    each item's part of the total, None for an item that was not assessed."""

    total: float | None
    complete: bool
    points: dict[str, float | None]
    not_assessed: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "not_assessed": list(self.not_assessed)}


def score(levels: Mapping[str, str | None]) -> Score:
    """The score for one level per item; None is an item that was not assessed."""
    known = {found.id for found in ITEMS}
    if set(levels) != known:
        raise ValueError(f"levels must name exactly the rubric's items: {sorted(known)}")
    for item_id, level in levels.items():
        if level is not None and level not in VALUES:
            raise ValueError(f"{item_id}: {level!r} is not a level")
    points = {
        found.id: None if levels[found.id] is None else found.weight * VALUES[str(levels[found.id])]
        for found in ITEMS
    }
    not_assessed = tuple(found.id for found in ITEMS if levels[found.id] is None)
    if levels[GATE] == NONE:
        return Score(0.0, True, points, not_assessed)
    if not_assessed:
        return Score(None, False, points, not_assessed)
    return Score(float(sum(p for p in points.values() if p is not None)), True, points, ())


__all__ = [
    "ANSWERS",
    "FILES",
    "FULL",
    "GATE",
    "IMAGES",
    "ITEMS",
    "NONE",
    "PARTIAL",
    "PICTURES",
    "SESSIONS",
    "TRIALS",
    "VALUES",
    "Item",
    "Score",
    "as_data",
    "item",
    "score",
    "sha256",
]
