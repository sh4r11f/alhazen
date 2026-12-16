"""The session's recording site on the command line (``--site-*``).

A site is entered at launch and never taken from an earlier session without
the operator saying so: the last site used for the same subject is printed
beside what was typed, and only ``--site-last`` — the operator's
confirmation — applies it. That is the rule a previous eye-tracker
calibration is reused by: offered, never applied silently.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from alhazen.config.site import Site
from alhazen.data.paths import find_runs, rehearsal_root
from alhazen.errors import DataError

SITE_FLAGS = (
    "--site-rf-center",
    "--site-rf-size",
    "--site-area",
    "--site-note",
    "--site-rfmap",
    "--site-rfmap-channel",
    "--site-last",
)


def add_site_arguments(parser: argparse.ArgumentParser) -> None:
    """The recording site of a session that runs trials: optional, recorded
    in session.json and the snapshot, read by the task as ``setup.site``."""
    group = parser.add_argument_group(
        "recording site",
        "the receptive field of today's recording site, for tasks that draw there "
        "(run, test, simulate, training); a session given none records none",
    )
    group.add_argument(
        "--site-rf-center",
        default=None,
        nargs=2,
        type=float,
        metavar=("X", "Y"),
        help="the receptive field's centre in degrees from the screen centre, x right, y up",
    )
    group.add_argument(
        "--site-rf-size",
        type=float,
        default=None,
        metavar="DEG",
        help="the receptive field's diameter in degrees",
    )
    group.add_argument("--site-area", default=None, help="the recorded area, free text")
    group.add_argument("--site-note", default=None, help="a note about the site, free text")
    group.add_argument(
        "--site-rfmap",
        default=None,
        metavar="FILE",
        help="an RF-map result file: the centre is its estimate (instead of "
        "--site-rf-center), and its path and checksum are recorded as the site's source",
    )
    group.add_argument(
        "--site-rfmap-channel",
        type=int,
        default=None,
        metavar="N",
        help="with --site-rfmap: the channel whose map gives the centre (default: all pooled)",
    )
    group.add_argument(
        "--site-last",
        action="store_true",
        help="confirm and use the last site recorded for this subject (it is printed, and "
        "never used without this flag)",
    )


@dataclass(frozen=True)
class LastSite:
    """The newest site recorded for a subject, and the run that holds it."""

    site: Site
    run_dir: Path
    session: int
    run: int
    created: str

    def line(self, subject: str) -> str:
        when = f", {self.created}" if self.created else ""
        return (
            f"sub-{subject} ses-{self.session:03d} run-{self.run:02d}{when}: {self.site.describe()}"
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "site": self.site.as_json(),
            "session": self.session,
            "run": self.run,
            "created": self.created,
            "run_dir": str(self.run_dir),
        }


def last_site(data_root: Path | str, subject: str) -> LastSite | None:
    """The newest site a session of ``subject`` recorded under ``data_root``
    or its rehearsal sibling, by the cards' creation time. A card that
    cannot be read, or holds no valid site, is passed over."""
    best: LastSite | None = None
    for root in (Path(data_root), rehearsal_root(data_root)):
        for run in find_runs(root):
            if run.subject != subject:
                continue
            try:
                card = json.loads((run.path / "session.json").read_text(encoding="utf-8"))
                site = Site.from_json(card["site"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            created = str(card.get("created") or "")
            found = LastSite(site, run.path, run.session, run.run, created)
            key = (created, run.session, run.run)
            if best is None or key > (best.created, best.session, best.run):
                best = found
    return best


def site_given(args: argparse.Namespace) -> bool:
    """Whether any --site-* option was typed."""
    return any(
        getattr(args, name, None) not in (None, False)
        for name in (
            "site_rf_center",
            "site_rf_size",
            "site_area",
            "site_note",
            "site_rfmap",
            "site_rfmap_channel",
            "site_last",
        )
    )


def settle_site(
    args: argparse.Namespace, data_root: Path | str, subject: str
) -> tuple[Site | None, str | None]:
    """The session's site from the --site-* options, and a line to print.

    None when none was given: the line then shows the subject's last site,
    when there is one, and says it was not applied. ``--site-last`` applies
    that site and the line says which it was. A ValueError, in words for the
    console, for options that do not make a site.
    """
    previous = last_site(data_root, subject)
    if not site_given(args):
        if previous is None:
            return None, None
        return None, (
            f"last site: {previous.line(subject)}. Not applied: this session records no "
            f"site. Pass --site-last to use it, or --site-rf-center and --site-rf-size"
        )
    center = getattr(args, "site_rf_center", None)
    size = getattr(args, "site_rf_size", None)
    rfmap = getattr(args, "site_rfmap", None)
    channel = getattr(args, "site_rfmap_channel", None)
    area = getattr(args, "site_area", None) or ""
    note = getattr(args, "site_note", None) or ""
    if getattr(args, "site_last", False):
        others = (center, size, rfmap, channel, getattr(args, "site_area", None))
        if any(value is not None for value in others) or getattr(args, "site_note", None):
            raise ValueError(
                "--site-last uses this subject's last site as it was recorded; give it "
                "alone, or type the site with the other --site-* options instead"
            )
        if previous is None:
            raise ValueError(
                f"--site-last: no earlier session of sub-{subject} under {data_root} "
                f"recorded a site. Give --site-rf-center and --site-rf-size"
            )
        return previous.site, f"site (confirmed from {previous.line(subject)})"
    if size is None:
        raise ValueError("a site needs --site-rf-size, the receptive field's diameter in degrees")
    if channel is not None and rfmap is None:
        raise ValueError("--site-rfmap-channel needs --site-rfmap")
    if rfmap is not None and center is not None:
        raise ValueError(
            "give the centre one way: --site-rf-center, or --site-rfmap (its estimate)"
        )
    if rfmap is not None:
        from alhazen.neural.rf_site import site_from_rfmap

        try:
            site = site_from_rfmap(rfmap, rf_size_dva=size, channel=channel, area=area, note=note)
        except DataError as e:
            raise ValueError(f"--site-rfmap: {e}") from e
    else:
        if center is None:
            raise ValueError(
                "a site needs --site-rf-center X Y (or --site-rfmap FILE) with --site-rf-size"
            )
        try:
            site = Site(
                rf_center_dva=(float(center[0]), float(center[1])),
                rf_size_dva=size,
                area=area,
                note=note,
            )
        except ValidationError as e:
            raise ValueError("; ".join(error["msg"] for error in e.errors())) from e
    line = f"site: {site.describe()}"
    if previous is not None:
        line += f"\nlast site was {previous.line(subject)}"
    return site, line
