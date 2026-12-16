"""``alhazen exposure``: what a subject has been shown, from the ledger."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alhazen.data.exposure import ExposureError, read_exposure, record_run_exposure


def register_exposure(
    sub: argparse._SubParsersAction[argparse.ArgumentParser], rig_help: str
) -> None:
    exposure = sub.add_parser(
        "exposure",
        help="print how often a subject has been shown each stimulus item",
        description="Print a subject's exposure ledger: for each item, how many times it "
        "reached the screen, for how long in total, on which dates and over how many "
        "sessions. The ledger is only read. With --record, add one run's presentation "
        "table to the ledger instead (a recovered run; a run already recorded changes "
        "nothing). See docs/data.md, 'The exposure ledger'.",
    )
    exposure.add_argument("subject", nargs="?", help="the subject id, as in participants.tsv")
    exposure.add_argument("--set", dest="image_set", default=None, help="only this image set")
    where = exposure.add_mutually_exclusive_group()
    where.add_argument("--data-root", default=None, help="the data root that holds the ledger")
    where.add_argument("--rig", default=None, help=rig_help + ": its data root is used")
    exposure.add_argument(
        "--record",
        metavar="RUN",
        default=None,
        help="record this run directory in the ledger (real data only) and exit",
    )


def exposure_table(rows: list[dict[str, Any]]) -> str:
    """The ledger's rows for one subject as an aligned text table."""
    header = ("set", "item", "n", "seconds", "first", "last", "sessions", "checksum")
    cells = [
        (
            row["image_set"] or "-",
            row["item"],
            str(row["n_presentations"]),
            f"{row['total_s']:.3f}",
            row["first_date"],
            row["last_date"],
            str(row["n_sessions"]),
            row["checksum"][:12] or "-",
        )
        for row in rows
    ]
    widths = [max(len(line[i]) for line in (header, *cells)) for i in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in (header, *cells)
    )


def run_exposure(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    rig_data_root: Callable[[str], Path],
) -> int:
    """``rig_data_root`` turns ``--rig`` into that rig's data root."""
    try:
        root = (
            Path(args.data_root)
            if args.data_root
            else rig_data_root(args.rig)
            if args.rig
            else None
        )
        if args.record:
            done = record_run_exposure(args.record, data_root=root)
            state = "recorded" if done.recorded else "was already recorded; nothing changed"
            print(f"{done.session_id}: {state} ({done.n_presentations} presentations)")
            print(f"ledger: {done.ledger}")
            return 0
        if not args.subject:
            parser.error("exposure needs a subject id (or --record RUN)")
        if root is None:
            parser.error("exposure needs --data-root or --rig to find the ledger")
        rows = read_exposure(root, args.subject, args.image_set)
    except (ExposureError, OSError, sqlite3.Error) as e:
        print(f"EXPOSURE: {e}", file=sys.stderr)
        return 1
    scope = f" in set {args.image_set}" if args.image_set else ""
    if not rows:
        print(f"no recorded presentations for subject {args.subject}{scope} under {root}")
        return 0
    print(exposure_table(rows))
    total = sum(row["n_presentations"] for row in rows)
    print(f"{len(rows)} item(s), {total} presentation(s) for subject {args.subject}{scope}")
    return 0
