"""Reviews run from a golden entry, and the proof that the reviewer works.

``review_candidate`` reviews a candidate's files against a golden entry, ``repeat`` times.
``validate`` reviews the reference against itself and against each planted fault of the
entry, and reports whether the reviewer does what a score needs: for the reference, the
level the entry declares for each item (full marks, except where a known deviation was
audited to cost some); for each fault, a level on its item below the one the reference
actually got; which other items moved; and how much repeated reviews of the same thing
differ. The expected levels come from the entry alone, never from a reviewer.

Both write into a folder and can be run again on it after a stop: evidence already
collected for the same files is read back, and every model call that was answered is kept
under ``calls/`` and not made again. To ask again, remove ``calls/``.

    out/reference/          the reference's evidence.json and pictures
    out/candidate/          the candidate's (``review_candidate``)
    out/fault-<name>/       each planted fault's (``validate``)
    out/<what>/review-<n>.json
    out/calls/<sha256>.json
    out/validation.json
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from alhazen.agent import providers
from alhazen.agent.isolated import Checker
from alhazen.agent.providers import Message, Reply
from alhazen.agent.tuning import evidence as evidence_module
from alhazen.agent.tuning import review as review_module
from alhazen.agent.tuning import rubric
from alhazen.agent.tuning.evidence import Evidence, Limits, collect
from alhazen.agent.tuning.golden import Golden, apply_fault, files_sha256
from alhazen.agent.tuning.review import Budget, Review, ReviewInvalid


@dataclass(frozen=True)
class Reviewer:
    """Which model reviews, with ``base_url`` and ``headers`` as ``alhazen.agent.build``
    takes them. ``key`` is the caller's own and is never written."""

    provider: str
    model: str
    key: str = field(repr=False)
    base_url: str | None = None
    headers: providers.Headers | None = None
    opener: providers.Opener | None = None


@dataclass(frozen=True)
class Settings:
    """How the evidence is collected and how large a request may be."""

    seeds: tuple[int, ...] = (1,)
    limits: Limits = field(default_factory=Limits)
    budget: Budget = field(default_factory=Budget)
    checker: Checker | None = None
    protect: tuple[str | os.PathLike[str], ...] = ()


# ------------------------------------------------------------------ kept between runs
def kept_calls(folder: Path, reviewer: Reviewer, repeat: int) -> review_module.Ask:
    """``review.asker`` for ``reviewer``, with every answer kept in ``folder``: the same
    conversation asked again for the same ``repeat`` is read back and not sent."""
    ask = review_module.asker(
        reviewer.provider,
        reviewer.model,
        reviewer.key,
        base_url=reviewer.base_url,
        headers=reviewer.headers,
        opener=reviewer.opener,
    )

    def kept(system: str, messages: Sequence[Message], max_tokens: int) -> Reply:
        said = [
            [m.role, m.text, [hashlib.sha256(i.image).hexdigest() for i in m.images]]
            for m in messages
        ]
        what = json.dumps(
            [
                reviewer.provider,
                reviewer.model,
                reviewer.base_url,
                system,
                said,
                max_tokens,
                repeat,
            ],
            sort_keys=True,
        )
        path = folder / (hashlib.sha256(what.encode("utf-8")).hexdigest() + ".json")
        if path.is_file():
            return Reply(**json.loads(path.read_text(encoding="utf-8")))
        reply = ask(system, messages, max_tokens)
        folder.mkdir(parents=True, exist_ok=True)
        _write(path, asdict(reply))
        return reply

    return kept


def _write(path: Path, data: Any) -> None:
    """Whole or not at all: a stop while writing leaves no half file to read back."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    os.replace(partial, path)


def kept_evidence(files: Mapping[str, bytes], folder: Path, settings: Settings) -> Evidence:
    """The evidence for ``files`` in ``folder``: read back when it was collected whole from
    the same files with the same seeds and limits, else collected and written there."""
    source = {
        "files": files_sha256(files),
        "seeds": list(settings.seeds),
        "limits": asdict(settings.limits),
        "version": evidence_module.VERSION,
    }
    mark = folder / "source.json"
    try:
        if json.loads(mark.read_text(encoding="utf-8")) == source:
            return evidence_module.load(folder)
    except (OSError, ValueError, TypeError):
        pass
    mark.unlink(missing_ok=True)  # what is written next is not the old files' record
    found = collect(
        files,
        seeds=settings.seeds,
        limits=settings.limits,
        images=folder,
        checker=settings.checker,
        protect=settings.protect,
    )
    found.write(folder)
    # A record with a part missing (no sandbox, no window) is made again next time: the
    # host may have what it lacked.
    if found.isolation and not found.not_produced:
        _write(mark, source)
    return found


# ------------------------------------------------------------------ reviews
def _reviews(
    golden: Golden,
    candidate_files: Mapping[str, bytes],
    reference: Evidence,
    candidate: Evidence,
    out: Path,
    name: str,
    reviewer: Reviewer,
    repeat: int,
    settings: Settings,
    candidate_images: Path,
) -> list[Review | ReviewInvalid]:
    request = review_module.build_request(
        golden,
        candidate_files,
        reference.as_dict(),
        candidate.as_dict(),
        reference_images=out / "reference",
        candidate_images=candidate_images,
        reads_images=providers.supports_images(reviewer.provider, reviewer.model),
        budget=settings.budget,
    )
    results: list[Review | ReviewInvalid] = []
    for number in range(1, repeat + 1):
        path = out / name / f"review-{number}.json"
        try:
            result: Review | ReviewInvalid = review_module.review(
                request,
                kept_calls(out / "calls", reviewer, number),
                provider=reviewer.provider,
                model=reviewer.model,
            )
        except ReviewInvalid as invalid:
            result = invalid
            _write(path, {"invalid": invalid.problems})
        else:
            assert isinstance(result, Review)
            _write(path, result.as_dict())
        results.append(result)
    return results


def review_candidate(
    golden: Golden,
    candidate_files: Mapping[str, bytes],
    out: str | os.PathLike[str],
    reviewer: Reviewer,
    *,
    repeat: int = 1,
    settings: Settings | None = None,
) -> list[Review]:
    """Review ``candidate_files`` ({relative path: bytes}) against ``golden``, ``repeat``
    times, and return the reviews. Raises ``ReviewInvalid`` for an answer that could not
    be used after one more request."""
    settings, folder = settings or Settings(), Path(out)
    reference = kept_evidence(golden.files, folder / "reference", settings)
    candidate = kept_evidence(candidate_files, folder / "candidate", settings)
    results = _reviews(
        golden, candidate_files, reference, candidate, folder, "candidate",
        reviewer, repeat, settings, folder / "candidate",
    )  # fmt: skip
    for result in results:
        if isinstance(result, ReviewInvalid):
            raise result
    return [r for r in results if isinstance(r, Review)]


# ------------------------------------------------------------------ validation
@dataclass(frozen=True)
class Validation:
    """What ``validate`` found. ``ok``: the reference got its expected level on every item
    in every review and every fault lowered its item in every review. ``failures`` says
    what did not hold."""

    ok: bool
    failures: tuple[str, ...]
    reference: dict[str, Any]
    faults: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "failures": list(self.failures),
            "reference": self.reference,
            "faults": list(self.faults),
        }


def spread(results: Sequence[Review | ReviewInvalid]) -> dict[str, Any]:
    """Repeated reviews of one thing, side by side: each item's levels in order ("not
    assessed" and "invalid" among them), how often each was given, the totals, and the
    largest total minus the smallest."""
    levels = {
        item.id: [
            "invalid"
            if isinstance(result, ReviewInvalid)
            else (result.levels[item.id] or "not assessed")
            for result in results
        ]
        for item in rubric.ITEMS
    }
    totals = [None if isinstance(r, ReviewInvalid) else r.score.total for r in results]
    known = [t for t in totals if t is not None]
    return {
        "reviews": len(results),
        "levels": levels,
        "counts": {item_id: dict(Counter(given)) for item_id, given in levels.items()},
        "disagree": sorted(item_id for item_id, given in levels.items() if len(set(given)) > 1),
        "totals": totals,
        "total_range": round(max(known) - min(known), 2) if known else None,
    }


def judge(
    reference: Sequence[Review | ReviewInvalid],
    faults: Mapping[str, tuple[str, Sequence[Review | ReviewInvalid]]],
    expected: Mapping[str, str] | None = None,
) -> Validation:
    """The validation of a reviewer from its reviews: of the reference against itself,
    and of each fault ({name: (the item that must drop, its reviews)}). ``expected`` is
    the level the reference must get on each item (``Golden.expected_levels``; full marks
    without it). Pure.

    A fault is compared with the levels the reference actually got on its item, not with
    the expected ones. A fault whose item the reference got at the lowest level, or did
    not get a level for, is an invalid control: nothing can be lower, so it fails."""
    wanted = {item.id: rubric.FULL for item in rubric.ITEMS} | dict(expected or {})
    failures: list[str] = []
    own = spread(reference)
    unexpected = {
        item_id: given
        for item_id, given in own["levels"].items()
        if not given or any(level != wanted[item_id] for level in given)
    }
    if unexpected:
        failures.append(
            "the reference against itself did not get its expected levels in every review: "
            + "; ".join(
                f"{item_id} expected {wanted[item_id]}, got {given}"
                for item_id, given in unexpected.items()
            )
        )
    found = []
    for name, (item, results) in faults.items():
        theirs = spread(results)
        baseline = min((_value(level) for level in own["levels"][item]), default=-1.0)
        if baseline <= 0:
            outcome = "invalid control"
            failures.append(
                f"fault {name!r} is an invalid control: the reference got {item!r} at "
                f"{own['levels'][item]}, and no level is lower"
            )
        elif results and all(0 <= _value(level) < baseline for level in theirs["levels"][item]):
            outcome = "lowered"
        else:
            outcome = "not lowered"
            failures.append(
                f"fault {name!r} did not lower {item!r} in every review: reference "
                f"{own['levels'][item]}, fault {theirs['levels'][item]}"
            )
        moved = {
            other: {"reference": own["counts"][other], "fault": theirs["counts"][other]}
            for other in theirs["levels"]
            if other != item and set(theirs["levels"][other]) != set(own["levels"][other])
        }
        found.append(
            {
                "name": name,
                "item": item,
                "outcome": outcome,
                "lowered": outcome == "lowered",
                "reference_levels": own["levels"][item],
                "item_levels": theirs["levels"][item],
                "other_items_moved": moved,
                "spread": theirs,
            }
        )
    return Validation(
        ok=not failures,
        failures=tuple(failures),
        reference={
            "as_expected": not unexpected,
            "expected": wanted,
            "expected_total": rubric.score(wanted).total,
            "totals": own["totals"],
            "spread": own,
        },
        faults=tuple(found),
    )


def _value(level: str) -> float:
    """A level's worth; below every level for one that was not given."""
    return rubric.VALUES.get(level, -1.0)


def validate(
    golden: Golden,
    out: str | os.PathLike[str],
    reviewer: Reviewer,
    *,
    repeat: int = 1,
    settings: Settings | None = None,
) -> Validation:
    """Review ``golden``'s reference against itself and against each of its planted
    faults, ``repeat`` times each, and write ``validation.json`` in ``out``."""
    settings, folder = settings or Settings(), Path(out)
    reference = kept_evidence(golden.files, folder / "reference", settings)
    own = _reviews(
        golden, golden.files, reference, reference, folder, "reference",
        reviewer, repeat, settings, folder / "reference",
    )  # fmt: skip
    faults: dict[str, tuple[str, Sequence[Review | ReviewInvalid]]] = {}
    for fault in golden.faults:
        name = f"fault-{fault.name}"
        files = apply_fault(golden.files, fault)
        candidate = kept_evidence(files, folder / name, settings)
        faults[fault.name] = (
            fault.item,
            _reviews(
                golden,
                files,
                reference,
                candidate,
                folder,
                name,
                reviewer,
                repeat,
                settings,
                folder / name,
            ),  # fmt: skip
        )
    result = judge(own, faults, golden.expected_levels())
    _write(folder / "validation.json", result.as_dict())
    return result


__all__ = [
    "Reviewer",
    "Settings",
    "Validation",
    "judge",
    "kept_calls",
    "kept_evidence",
    "review_candidate",
    "spread",
    "validate",
]
