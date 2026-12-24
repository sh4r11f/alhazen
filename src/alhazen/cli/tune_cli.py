"""``alhazen tune``: the facts for comparing two implementations of one experiment.

``alhazen tune evidence PROJECT --out DIR`` runs the experiment in ``PROJECT`` inside the
process sandbox and writes ``DIR/evidence.json`` with the pictures beside it.
``alhazen tune compare REFERENCE_DIR CANDIDATE_DIR`` prints the measured rows for two such
folders. No model is called and nothing is scored (``alhazen.agent.tuning``).

The agent is imported inside ``run``, so starting ``alhazen`` for any other command does not
load it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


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


def run(args: argparse.Namespace) -> int:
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
