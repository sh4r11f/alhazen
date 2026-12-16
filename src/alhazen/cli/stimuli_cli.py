"""``alhazen stimuli prepare|check``: make an image set, and hold one to its
targets (alhazen.stimuli.imageprep, alhazen.stimuli.imageset).

``prepare`` reads local files only (a directory of images, or a list file
naming them with their sources and licences), prepares each one and writes
the set. ``check`` measures a set's files again, prints the table and the
spread across items, and fails when an item is outside the set's tolerance.
With ``--rig`` it also says whether the set's statistics are luminance on
that rig: they are only where the rig has a stored gamma that a session
applies.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from alhazen.errors import ConfigError


def add_parser(sub: Any) -> None:
    parser = sub.add_parser("stimuli", help="prepare an image set, or check one")
    actions = parser.add_subparsers(dest="stimuli_action", required=True)

    prepare = actions.add_parser(
        "prepare",
        help="prepare local pictures into an image set (mean and RMS contrast under control)",
    )
    prepare.add_argument(
        "sources", help="a directory of images, or a YAML list file naming them (local files)"
    )
    prepare.add_argument("--out", required=True, help="the set's folder (must not exist yet)")
    prepare.add_argument("--name", default=None, help="the set's name (default: the folder's)")
    prepare.add_argument("--set-version", default="1", help="the set's version label (default 1)")
    prepare.add_argument("--source", default=None, help="where the pictures came from (URL/text)")
    prepare.add_argument("--licence", default=None, help="the pictures' licence")
    prepare.add_argument("--colour", action="store_true", help="keep colour (default: grayscale)")
    prepare.add_argument("--canvas-px", type=int, default=None, help="the square canvas's side")
    prepare.add_argument(
        "--rig",
        default=None,
        help="with --size-dva: a rig file, to make the canvas the size the set is drawn at",
    )
    prepare.add_argument(
        "--size-dva", type=float, default=None, help="with --rig: the size the set is shown at"
    )
    prepare.add_argument(
        "--aperture", choices=("none", "circle"), default="none", help="a circular aperture"
    )
    prepare.add_argument(
        "--aperture-diameter", type=float, default=1.0, help="its diameter, of the canvas side"
    )
    prepare.add_argument(
        "--edge-width", type=float, default=0.1, help="its raised-cosine edge, of the canvas side"
    )
    prepare.add_argument("--mean", type=float, default=0.5, help="target mean, display-linear")
    prepare.add_argument(
        "--rms-contrast", type=float, default=0.2, help="target RMS contrast (SD over mean)"
    )
    prepare.add_argument(
        "--on-clip",
        choices=("reject", "lower-contrast"),
        default="reject",
        help="an item that cannot reach the targets without clipping: reject it (default), "
        "or lower its contrast to the largest that fits and record that",
    )
    prepare.add_argument(
        "--drop-rejected",
        action="store_true",
        help="write the set without the rejected items (recorded in the manifest) "
        "instead of writing nothing",
    )
    prepare.add_argument(
        "--source-encoding",
        choices=("srgb", "linear"),
        default="srgb",
        help="how the source files' values become linear (default: the sRGB curve)",
    )
    prepare.add_argument(
        "--encoding-gamma",
        type=float,
        default=1.0,
        help="the display exponent the files are encoded for; 1 (default) writes linear "
        "values, for a window with the rig's gamma correction applied",
    )

    check = actions.add_parser(
        "check", help="measure a set's files and hold them to the set's targets"
    )
    check.add_argument("set_dir", help="the set's folder")
    check.add_argument("--rig", default=None, help="a rig file: say what the set is on that rig")
    check.add_argument("--mean-tolerance", type=float, default=None, help="default: the set's own")
    check.add_argument(
        "--contrast-tolerance", type=float, default=None, help="default: the set's own"
    )


def run(args: argparse.Namespace) -> int:
    try:
        if args.stimuli_action == "prepare":
            return _prepare(args)
        return _check(args)
    except ConfigError as error:
        print(f"CANNOT {args.stimuli_action.upper()}: {error}", file=sys.stderr)
        return 1


def _canvas_px(args: argparse.Namespace) -> int | None:
    if (args.rig is None) != (args.size_dva is None):
        raise ConfigError("--rig and --size-dva go together: the canvas is that size on that rig")
    if args.rig is None:
        return args.canvas_px
    if args.canvas_px is not None:
        raise ConfigError("give --canvas-px, or --rig with --size-dva, not both")
    from alhazen.config.loader import load_rig
    from alhazen.display.screen import Screen

    screen = Screen.from_monitor(load_rig(args.rig).monitor)
    return max(2, int(round(screen.size2px(args.size_dva))))


def _prepare(args: argparse.Namespace) -> int:
    from alhazen.stimuli.imageprep import collect_sources, prepare_image_set
    from alhazen.stimuli.imageset import PreparationSettings

    out = Path(args.out)
    options: dict[str, Any] = {
        "mode": "colour" if args.colour else "grayscale",
        "aperture": args.aperture,
        "aperture_diameter": args.aperture_diameter,
        "edge_width": args.edge_width,
        "target_mean": args.mean,
        "target_rms_contrast": args.rms_contrast,
        "on_clip": args.on_clip.replace("-", "_"),
        "source_encoding": args.source_encoding,
        "encoding_gamma": args.encoding_gamma,
    }
    canvas = _canvas_px(args)
    if canvas is not None:
        options["canvas_px"] = canvas
    try:
        settings = PreparationSettings(**options)
    except ValueError as error:
        raise ConfigError(f"these preparation settings cannot be used:\n{error}") from error
    sources = collect_sources(args.sources, source=args.source, licence=args.licence)
    result = prepare_image_set(
        sources,
        out,
        name=args.name or out.name,
        version=args.set_version,
        settings=settings,
        drop_rejected=args.drop_rejected,
    )
    for line in result.lines:
        print(line)
    if result.image_set is None:
        print(
            f"NOTHING WRITTEN: {len(result.rejected)} of {len(sources)} item(s) cannot reach a "
            f"mean of {settings.target_mean:g} and an RMS contrast of "
            f"{settings.target_rms_contrast:g} without clipping. Lower --rms-contrast, pass "
            "--on-clip lower-contrast (each such item gets the largest contrast that fits, "
            "recorded), or pass --drop-rejected to write the set without them",
            file=sys.stderr,
        )
        return 1
    written = result.image_set
    print(
        f"{written.name} {written.version}: {len(written.ids)} item(s) of "
        f"{settings.canvas_px} px written to {out}"
    )
    if result.rejected:
        print(f"{len(result.rejected)} item(s) rejected and recorded in the manifest")
    if result.lowered:
        print(f"{len(result.lowered)} item(s) had their contrast lowered, recorded per item")
    print(f"manifest sha256 {written.manifest_sha256}")
    return 0


def rig_statement(rig: str, encoding_gamma: float) -> tuple[bool, list[str]]:
    """What a set encoded for ``encoding_gamma`` is on the rig file ``rig``:
    whether its statistics are luminance there, and the lines saying why."""
    from alhazen.config.gamma import find_gamma, format_fit
    from alhazen.config.loader import load_rig
    from alhazen.stimuli.imageset import luminance_basis

    config = load_rig(rig)
    stored = find_gamma(rig)
    high = config.display.high_bit_depth
    lines = []
    applied = stored is not None and high is None
    if stored is None:
        lines.append(f"rig {Path(rig).name}: no stored gamma (no gamma file beside the rig file)")
    elif high is not None:
        lines.append(
            f"rig {Path(rig).name}: gamma file {stored.path.name} is NOT applied, because the "
            f"rig asks for the {high.mode} video mode, which needs the identity ramp"
        )
    else:
        lines.append(
            f"rig {Path(rig).name}: stored gamma {format_fit(stored.fit)} "
            f"({stored.path.name}), applied by a session"
        )
    record = {"applied": applied}
    basis = luminance_basis(record, encoding_gamma)
    lines.append(("LUMINANCE: " if basis["claimed"] else "NOT LUMINANCE: ") + basis["statement"])
    return bool(basis["claimed"]), lines


def _check(args: argparse.Namespace) -> int:
    from alhazen.stimuli.imageprep import check_image_set
    from alhazen.stimuli.imageset import load_image_set

    image_set = load_image_set(args.set_dir)
    checked = check_image_set(
        image_set,
        mean_tolerance=args.mean_tolerance,
        contrast_tolerance=args.contrast_tolerance,
    )
    settings = checked.settings
    print(
        f"{checked.name} {checked.version}: {len(checked.rows)} item(s), manifest sha256 "
        f"{image_set.manifest_sha256}"
    )
    print(
        f"targets: mean {settings.target_mean:g}, RMS contrast {settings.target_rms_contrast:g} "
        f"inside the aperture, display-linear (file values encoded for exponent "
        f"{settings.encoding_gamma:g})"
    )
    print(checked.table())
    if args.rig is not None:
        _claimed, lines = rig_statement(args.rig, image_set.encoding_gamma)
        for line in lines:
            print(line)
    if not checked.ok:
        for failure in checked.failures:
            print(f"FAIL {failure}", file=sys.stderr)
        print(f"{len(checked.failures)} deviation(s) beyond tolerance", file=sys.stderr)
        return 1
    print("every item is within tolerance of the set's targets")
    return 0
