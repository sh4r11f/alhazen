"""``alhazen tune``: the facts for comparing two implementations of one experiment.

``alhazen tune evidence PROJECT --out DIR`` runs the experiment in ``PROJECT`` inside the
process sandbox and writes ``DIR/evidence.json`` with the pictures beside it.
``alhazen tune compare REFERENCE_DIR CANDIDATE_DIR`` prints the measured rows for two such
folders. Neither calls a model or scores anything (``alhazen.agent.tuning``).

``alhazen tune review GOLDEN CANDIDATE --out DIR`` asks a model to fill the rubric for the
experiment in ``CANDIDATE`` against the golden entry in ``GOLDEN``, and
``alhazen tune validate GOLDEN --out DIR`` reviews the entry's reference against itself and
its planted faults and exits 1 when the reviewer misses one. Both take the provider's key
from its environment variable, as ``alhazen build`` does.

The agent is imported inside ``run``, so starting ``alhazen`` for any other command does not
load it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from alhazen.cli.build_cli import KEY_VARIABLES
from alhazen.cli.build_cli import _key as provider_key


def add_parser(sub: Any) -> None:
    parser = sub.add_parser(
        "tune",
        help="record what an experiment does, and compare two such records",
        description=(
            "Facts for comparing a reference experiment with a candidate: software "
            "behaviour on simulated time, never a real panel."
        ),
    )
    parts = parser.add_subparsers(dest="tune", required=True)
    evidence = parts.add_parser(
        "evidence", help="run an experiment's sessions in the sandbox and record what they did"
    )
    evidence.add_argument("project", metavar="PROJECT", help="the experiment's folder")
    evidence.add_argument("--out", required=True, metavar="DIR", help="where evidence.json goes")
    evidence.add_argument(
        "--seed", type=int, nargs="+", default=[1], metavar="N", help="session seeds (default 1)"
    )
    evidence.add_argument(
        "--trials", type=int, default=None, metavar="N", help="rendered trials per session"
    )
    comparison = parts.add_parser("compare", help="the measured rows for two evidence folders")
    comparison.add_argument("reference", metavar="REFERENCE_DIR")
    comparison.add_argument("candidate", metavar="CANDIDATE_DIR")
    comparison.add_argument("--json", action="store_true", help="print the rows as JSON")
    reviewing = parts.add_parser(
        "review", help="a model fills the rubric for a candidate against a golden entry"
    )
    reviewing.add_argument("golden", metavar="GOLDEN", help="the golden entry's folder")
    reviewing.add_argument("candidate", metavar="CANDIDATE", help="the candidate's folder")
    validating = parts.add_parser(
        "validate",
        help="review a golden entry's reference against itself and its planted faults",
    )
    validating.add_argument("golden", metavar="GOLDEN", help="the golden entry's folder")
    for part in (reviewing, validating):
        part.add_argument("--out", required=True, metavar="DIR", help="evidence and reviews")
        part.add_argument("--repeat", type=int, default=1, metavar="N", help="reviews of each")
        part.add_argument("--provider", required=True, choices=sorted(KEY_VARIABLES))
        part.add_argument("--model", required=True, help="the provider's model id")
        part.add_argument(
            "--base-url", metavar="URL", help="provider gateway (default: ALHAZEN_AGENT_BASE_URL)"
        )


def run(args: argparse.Namespace) -> int:
    if args.tune in ("review", "validate"):
        return _review(args)
    return _evidence(args) if args.tune == "evidence" else _compare(args)


def _hidden(project: Path, out: Path) -> list[Path]:
    """The folders the code that runs is never shown: the output folder and the project's
    own. An experiment is usually measured from its own environment, so the folder of the
    project that holds this interpreter or alhazen is left out, or no sandbox could start."""
    import alhazen

    needed = [os.path.realpath(p) for p in (sys.prefix, sys.base_prefix, alhazen.__file__)]

    def holds_the_runtime(folder: Path) -> bool:
        real = os.path.realpath(folder)
        return any(n == real or n.startswith(real.rstrip(os.sep) + os.sep) for n in needed)

    if not holds_the_runtime(project):
        return [project, out]
    inside = [p for p in sorted(project.iterdir()) if p.is_dir() and not p.is_symlink()]
    return [p for p in [*inside, out] if not holds_the_runtime(p)]


def _evidence(args: argparse.Namespace) -> int:
    from alhazen.agent.tuning.evidence import Limits, collect
    from alhazen.platform_client.bundles import blobs_from_dir
    from alhazen.platform_client.errors import PlatformError

    out = Path(args.out)
    try:
        files = {path: body for path, body, _ in blobs_from_dir(Path(args.project), untracked=True)}
    except PlatformError as error:
        print(f"CANNOT READ THE PROJECT: {error}", file=sys.stderr)
        return 2
    limits = Limits() if args.trials is None else Limits(rendered_trials=args.trials)
    out.mkdir(parents=True, exist_ok=True)
    evidence = collect(
        files, seeds=args.seed, limits=limits, images=out, protect=_hidden(Path(args.project), out)
    )
    path = evidence.write(out)
    for session in evidence.sessions:
        runs = ", ".join(
            f"{clock} clock {run['outcome']} ({len(run['trials'])} trials)"
            for clock, run in session["runs"].items()
        )
        rendered = session["rendered"]
        name = f"{session['task']} ({session['parameters'] or 'its own parameters'})"
        print(
            f"{_plain(name)}, seed {session['seed']}: {_plain(runs)}; "
            f"{len(rendered['trials'])} of {rendered.get('asked', 0)} trials rendered"
        )
    for missing in evidence.not_produced:
        said = _plain(f"{missing['part']}: {missing['why']}")
        print(f"NOT PRODUCED: {said}", file=sys.stderr)
    print(f"evidence written to {path} in {evidence.seconds:.0f} s")
    return 1 if any(m["part"] == "sessions" for m in evidence.not_produced) else 0


def _plain(text: str) -> str:
    """Text the experiment had a hand in, safe to print: its names and what it printed can
    hold characters that move the cursor or recolour the terminal."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _compare(args: argparse.Namespace) -> int:
    from alhazen.agent.tuning.compare import compare
    from alhazen.agent.tuning.evidence import load

    try:
        reference, candidate = load(Path(args.reference)), load(Path(args.candidate))
    except (OSError, ValueError, TypeError) as error:
        print(f"CANNOT READ THE EVIDENCE: {error}", file=sys.stderr)
        return 2
    rows = compare(reference, candidate)
    if args.json:
        print(json.dumps([row.as_dict() for row in rows], indent=1))
        return 0
    for row in rows:
        mark = "not aligned" if not row.aligned else ("differs" if row.differs else "same")
        print(f"[{mark}] {row.measure}")
        print(f"    reference  {json.dumps(row.reference)}  ({row.reference_at or 'none'})")
        print(f"    candidate  {json.dumps(row.candidate)}  ({row.candidate_at or 'none'})")
        if row.aligned:
            print(f"    difference {json.dumps(row.difference)}")
    return 0


def _review(args: argparse.Namespace) -> int:
    from alhazen.agent.providers import RequestSecrets
    from alhazen.agent.tuning import golden as golden_module
    from alhazen.agent.tuning import rubric
    from alhazen.agent.tuning.review import ReviewInvalid
    from alhazen.agent.tuning.validation import Reviewer, Settings, review_candidate, validate
    from alhazen.platform_client.bundles import blobs_from_dir
    from alhazen.platform_client.errors import PlatformError

    def fail(reason: str, status: int = 2) -> int:
        print(f"alhazen tune {args.tune}: {reason}", file=sys.stderr)
        return status

    if args.repeat < 1:
        return fail("--repeat must be at least 1")
    base_url = (
        args.base_url if args.base_url is not None else os.environ.get("ALHAZEN_AGENT_BASE_URL")
    )
    key, variable = provider_key(args.provider, os.environ)
    if not key:
        return fail(f"no API key: set {variable} in the environment")
    secrets = RequestSecrets(base_url, key=key)
    out, entry = Path(args.out), Path(args.golden)
    try:
        golden = golden_module.load(entry)
    except golden_module.GoldenError as error:
        print(f"alhazen tune {args.tune}: the golden entry cannot be used:", file=sys.stderr)
        for problem in error.problems:
            print(f"  - {_plain(problem)}", file=sys.stderr)
        return 2
    reviewer = Reviewer(args.provider, args.model, key, base_url=base_url)
    out.mkdir(parents=True, exist_ok=True)
    # The code that runs sees neither the entry nor what is written about it.
    hidden = [entry, out]
    try:
        if args.tune == "validate":
            found = validate(
                golden, out, reviewer, repeat=args.repeat, settings=Settings(protect=tuple(hidden))
            )
            _print_validation(found.as_dict())
            print(f"validation written to {out / 'validation.json'}")
            return 0 if found.ok else 1
        project = Path(args.candidate)
        files = {path: body for path, body, _ in blobs_from_dir(project, untracked=True)}
        if out.resolve().is_relative_to(project.resolve()):
            # An output folder inside the candidate's is not part of the candidate.
            inside = out.resolve().relative_to(project.resolve()).as_posix() + "/"
            files = {path: body for path, body in files.items() if not path.startswith(inside)}
        hidden += [p for p in _hidden(project, out) if p not in hidden]
        reviews = review_candidate(
            golden,
            files,
            out,
            reviewer,
            repeat=args.repeat,
            settings=Settings(protect=tuple(hidden)),
        )
    except ReviewInvalid as error:
        return fail(secrets.text(_plain(str(error))), 1)
    except (PlatformError, ValueError) as error:
        return fail(secrets.text(_plain(str(error))))
    _print_request(reviews[0].record, reviews[0].left_out)
    for number, review in enumerate(reviews, start=1):
        total = review.score.total
        said = "incomplete, no total" if total is None else f"total {total:g} of 100"
        print(f"review {number}: {said}")
        for item in rubric.ITEMS:
            level = review.levels[item.id]
            why = f" ({review.not_assessed[item.id]})" if level is None else ""
            print(f"    {item.title}: {level or 'not assessed'}{_plain(why)}")
            for finding in review.findings.get(item.id, []):
                print(f"        - {_plain(finding['text'])}")
    print(f"reviews written to {out / 'candidate'}")
    return 0


def _print_request(record: dict[str, Any], left_out: Sequence[str]) -> None:
    """How large the request was, part by part, and how much was left out of it."""
    chars = record["request_chars"]
    parts = sorted(record["request_sections"].items(), key=lambda part: -part[1])
    print(
        f"request: {chars} characters, about {chars // 4} tokens, {record['images']} images; "
        + ", ".join(f"{name} {size}" for name, size in parts)
    )
    print(f"    left out of it: {len(left_out)} things, listed in review-1.json")


def _print_validation(found: dict[str, Any]) -> None:
    own = found["reference"]
    print(
        f"reference against itself: {'as expected' if own['as_expected'] else 'NOT as expected'}; "
        f"expected total {own['expected_total']:g} of 100, totals {own['totals']}"
    )
    for item_id, level in own["expected"].items():
        print(f"    {item_id}: expected {level}, got {own['spread']['levels'][item_id]}")
    for fault in found["faults"]:
        moved = ", ".join(sorted(fault["other_items_moved"])) or "none"
        print(
            f"fault {fault['name']}: {fault['item']} "
            f"{fault['outcome'] if fault['lowered'] else fault['outcome'].upper()} "
            f"(reference {fault['reference_levels']}, fault {fault['item_levels']}); "
            f"other items moved: {moved}; totals {fault['spread']['totals']}"
        )
    for name, part in [
        ("reference", own["spread"]),
        *((f["name"], f["spread"]) for f in found["faults"]),
    ]:
        if part["disagree"]:
            print(
                f"spread, {name}: {part['reviews']} reviews disagree on "
                f"{', '.join(part['disagree'])}; total range {part['total_range']}"
            )
    for failure in found["failures"]:
        print(f"FAILED: {_plain(failure)}", file=sys.stderr)
