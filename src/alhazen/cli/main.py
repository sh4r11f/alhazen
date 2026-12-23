"""The alhazen CLI: the commands an experimenter actually types.

    alhazen new <name>        scaffold an experiment package
    alhazen run --task ...    run one session of an installed task
    alhazen validate --rig    is this config file well-formed?
    alhazen check-rig --rig   is this rig actually wired? (before the subject)
    alhazen rigs              which rigs --rig can name here, and whose each is
    alhazen sim-sorter        stand in for the real-time spike sorter (no rig)
    alhazen calibrate ...     verify the monitor's geometry and gamma
    alhazen monitor ...       tell PsychoPy about this rig's monitor
    alhazen report --run      what happened, and does the data check out?

Other installed packages can add commands through the ``alhazen.commands`` entry
point group (``alhazen platform ...`` comes from alhazen-platform this way).

Each command does one thing an experimenter needs, and each does it through
the same code a session would: ``check-rig`` constructs the real device
backends, ``run`` builds a real session, ``report`` reads a real run
directory. A tool whose "OK" comes from a parallel implementation is a tool
whose OK means nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from alhazen.cli.console_break import interrupt_on_console_break
from alhazen.cli.site import add_site_arguments, settle_site
from alhazen.config.calibration_presets import load_preset
from alhazen.config.experiment import experiment_title
from alhazen.config.loader import load_rig
from alhazen.config.models import (
    CALIBRATION_APPEARANCES,
    CALIBRATION_MOTIONS,
    RigConfig,
    normalize_initials,
    with_calibration_target,
    with_live_streams,
)
from alhazen.config.rigs import (
    collecting_rigs,
    list_rigs,
    local_rig_file,
    resolve_rig,
    rig_extends,
)
from alhazen.devices.stand_ins import device_identities, stand_in_refusal
from alhazen.errors import AlhazenError, ConfigError, DataError, DisplayError, SessionError
from alhazen.modes import Mode, flag_refusal, real_data_refusal
from alhazen.modes.simulation import ALL, GAZE_SOURCES, SIMULATABLE, SimulateChoice
from alhazen.session.checks import check_rig, format_result
from alhazen.session.identity import STOPPED_BY_ENV, Experimenter, SubjectDemographics
from alhazen.task.site import require_site
from alhazen.testing.sorter import FAULTS
from alhazen.version import get_version

# What --rig takes, worded once for every subcommand that has one, so that no
# --help says "path" while the flag also takes a name.
RIG_HELP = (
    "the rig: a name, such as lab (the experiment's configs/rig-lab.yaml, else "
    "alhazen's shared one; alhazen/lab is always the shared one), or the path to a "
    "rig YAML file. `alhazen rigs` lists the names"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="alhazen", description="Vision science experiments.")
    parser.add_argument("--version", action="version", version=f"alhazen {get_version()}")
    sub = parser.add_subparsers(dest="command")

    validate = sub.add_parser("validate", help="validate a config file")
    validate.add_argument("--rig", required=True, help=RIG_HELP)

    rigs = sub.add_parser("rigs", help="list the rigs --rig can name, and whose each one is")
    rigs.add_argument(
        "--project",
        default=None,
        metavar="PATH",
        help="the experiment's folder, holding configs/ (default: the current folder)",
    )

    preview = sub.add_parser(
        "preview",
        help="draw every stimulus the experiment declares ([tool.alhazen] stimuli) as PNGs",
    )
    preview.add_argument(
        "--project",
        default=None,
        metavar="PATH",
        help="the experiment's folder, holding its pyproject.toml (default: the current folder)",
    )
    preview.add_argument(
        "--rig", required=True, help=RIG_HELP + ". The images are drawn at its pixel scale"
    )
    preview.add_argument(
        "--out",
        required=True,
        metavar="FOLDER",
        help="where to write one PNG per stimulus and their index, README.md",
    )

    new = sub.add_parser("new", help="scaffold a new experiment package")
    new.add_argument("name", help="package name, e.g. saccade_bias")
    new.add_argument("--into", default=".", help="where to create it (default: here)")
    new.add_argument("--force", action="store_true", help="write into a non-empty directory")

    run = sub.add_parser("run", help="run one session of an installed task")
    run.add_argument("--task", default=None, help="the task's registered name")
    run.add_argument("--list", action="store_true", help="list installed tasks and exit")
    add_mode_arguments(run)
    dashboard = sub.add_parser("dashboard", help="open the experiment launcher in a browser")
    dashboard.add_argument(
        "--project", action="append", default=[], help="experiment folder to add"
    )
    dashboard.add_argument("--port", type=int, default=0, help="loopback port (default: automatic)")
    dashboard.add_argument("--state-dir", default=None, help="registry, logs and media directory")
    dashboard.add_argument(
        "--no-browser", action="store_true", help="print the URL without opening it"
    )
    dashboard.add_argument(
        "--no-link",
        action="store_true",
        help="do not join a Mana Terminal window on this computer, so Mana cannot open this "
        "dashboard (also: ALHAZEN_DASHBOARD_LINK=0)",
    )
    dashboard.add_argument(
        "--link-view-only",
        action="store_true",
        help="let a page paired through Mana Terminal show this dashboard but change "
        'nothing (also: ALHAZEN_DASHBOARD_LINK=view-only, or {"view_only": true} in '
        "link.json in the state directory)",
    )
    dashboard.add_argument(
        "--rig-config",
        default=None,
        metavar="NAME",
        help="open the Run page with this machine's rig config NAME chosen",
    )
    # Commands from other installed packages (the `alhazen.commands` entry point
    # group), such as `alhazen platform ...` from the separate alhazen-platform package.
    _add_plugin_parsers(sub)
    # `alhazen library ...`: where the dashboard reads its owner's library
    # (alhazen.cli.workspace_library).
    from alhazen.cli.workspace_library import add_parser as add_library_parser

    add_library_parser(sub)
    # `alhazen machine agent|start-at-login`: the agent that does the platform's jobs for
    # this machine (alhazen.cli.machine_agent).
    from alhazen.cli.machine_agent import add_parser as add_machine_parser

    add_machine_parser(sub)
    # `alhazen rig init|show`: this machine's rig for the dashboard
    # (alhazen.cli.machine_rig_cli).
    from alhazen.cli.machine_rig_cli import add_parser as add_rig_parser

    add_rig_parser(sub)
    # `alhazen stimuli prepare|check`: image sets (alhazen.cli.stimuli_cli).
    from alhazen.cli.stimuli_cli import add_parser as add_stimuli_parser

    add_stimuli_parser(sub)
    # `alhazen build`: an experiment drafted from a description (alhazen.cli.build_cli).
    from alhazen.cli.build_cli import add_parser as add_build_parser

    add_build_parser(sub)
    calibrate = sub.add_parser("calibrate", help="check a monitor's geometry and gamma")
    calibrate_sub = calibrate.add_subparsers(dest="calibration")
    ruler = calibrate_sub.add_parser(
        "ruler", help="what a known angular size should measure on the panel"
    )
    ruler.add_argument("--rig", required=True, help=RIG_HELP)
    ruler.add_argument("--dva", type=float, default=10.0, help="the bar's size in degrees")
    ruler.add_argument(
        "--windowed", action="store_true", help="bordered window rather than fullscreen"
    )
    gamma = calibrate_sub.add_parser("gamma", help="fit a gamma curve from photometer measurements")
    gamma.add_argument("--rig", required=True, help=RIG_HELP)
    gamma.add_argument(
        "--measurements", required=True, help="CSV with 'level' and 'luminance' columns"
    )

    monitor = sub.add_parser("monitor", help="register this rig's monitor with PsychoPy")
    monitor_sub = monitor.add_subparsers(dest="monitor_command")
    monitor_register = monitor_sub.add_parser(
        "register", help="write the rig's monitor into PsychoPy's monitor database"
    )
    monitor_register.add_argument("--rig", required=True, help=RIG_HELP)
    monitor_show = monitor_sub.add_parser(
        "show", help="compare a rig's monitor with what PsychoPy has stored"
    )
    monitor_show.add_argument("--rig", required=True, help=RIG_HELP)
    monitor_sub.add_parser("list", help="every monitor PsychoPy knows on this machine")

    figures = sub.add_parser(
        "figures", help="draw a finished run's publication figures from its saved live monitor"
    )
    figures.add_argument("--run", required=True, help="path to a run directory")
    figures.add_argument(
        "--format",
        nargs="+",
        choices=("pdf", "svg", "png"),
        default=["pdf", "svg", "png"],
        help="file types to write (default: all three)",
    )
    figures.add_argument(
        "--out", default=None, help="directory to write into (default: the run's figures/)"
    )

    recover = sub.add_parser(
        "recover",
        help="rebuild the tables of a run whose session crashed, from its journal",
    )
    recover.add_argument("--run", required=True, help="path to a run directory")
    recover.add_argument(
        "--force",
        action="store_true",
        help="rebuild even though session.json does not say the run is still 'running'",
    )

    export = sub.add_parser(
        "export",
        help="write a pseudonymized copy of a data root, to review and then share",
        description="Write a pseudonymized copy of a data root: export ids in place of "
        "subject ids, age ranges in place of ages, no initials, experimenter, paths or "
        "dates. Not every identifier can be found: read the copy before sharing it. "
        "The data root is only read. See docs/data.md, 'Sharing data'.",
    )
    export.add_argument("--data-root", required=True, help="the data root to export")
    export.add_argument("--out", required=True, help="the folder to write (must not exist)")
    export.add_argument(
        "--layout",
        choices=("alhazen", "bids"),
        default="alhazen",
        help="alhazen: the data root's own layout (default). bids: a minimal BIDS dataset "
        "(trials and events as beh/ TSV) over the same folders under sourcedata/alhazen/",
    )
    export.add_argument(
        "--key",
        default=None,
        help="where the subject-to-export-id key is written and, when it exists, read "
        "(default: <out>-key.tsv beside the export; never inside it or the data root). "
        "Owner-only; an existing file that is not a private key is refused",
    )
    export.add_argument(
        "--age-bin", type=int, default=5, help="width of the age ranges, in years (default 5)"
    )
    export.add_argument(
        "--subject", action="append", default=None, help="export only this subject (repeatable)"
    )
    export.add_argument(
        "--drop-column", action="append", default=[], help="drop this table column (repeatable)"
    )
    export.add_argument(
        "--keep-subject-ids", action="store_true", help="keep the subject ids (animal ids, say)"
    )
    export.add_argument("--keep-dates", action="store_true", help="keep wall-clock dates and times")
    export.add_argument(
        "--accept-unverified-permissions",
        action="store_true",
        help="export where owner-only cannot be checked (Windows): you have made the folders "
        "of OUT and of the key private yourself",
    )
    export.add_argument(
        "--include-journal",
        action="store_true",
        help="also export the journal (every frame's gaze input), cleaned like the tables",
    )
    export.add_argument(
        "--include-recordings",
        action="store_true",
        help="also copy the eye tracker's native recording, as it is: it is not read or cleaned",
    )

    report = sub.add_parser("report", help="summarise a finished run, and align it to a recording")
    report.add_argument("--run", required=True, help="path to a run directory")
    report.add_argument(
        "--neural",
        default=None,
        help="path to the matching recording run (e.g. a SpikeGLX *_g0 directory)",
    )
    report.add_argument(
        "--analog-channel",
        type=int,
        default=0,
        help="which analog channel carries the photodiode (default: %(default)s)",
    )
    report.add_argument(
        "--max-residual-ms",
        type=float,
        default=None,
        help="refuse an alignment whose rms residual is above this (default: no limit)",
    )
    report.add_argument(
        "--max-residual-peak-ms",
        type=float,
        default=None,
        help="refuse an alignment whose largest residual is above this (default: no limit)",
    )
    report.add_argument(
        "--max-drift-ppm",
        type=float,
        default=None,
        help="refuse an alignment whose clock drift is above this (default: no limit)",
    )
    report.add_argument(
        "--sync-bit",
        action="append",
        default=[],
        metavar="EVENT=BIT",
        help="the recording's digital-word bit an event's sync output is wired to, "
        "over the run's own sync.recorded_bits (repeatable)",
    )
    report.add_argument(
        "--probes",
        action="store_true",
        help="also map each probe stream to the NI stream by the shared sync wave",
    )
    report.add_argument(
        "--catgt",
        default=None,
        metavar="DIR",
        help="take each stream's sync edges from CatGT's output in DIR (implies --probes)",
    )
    report.add_argument(
        "--catgt-edges",
        action="append",
        default=[],
        metavar="STREAM=FILE",
        help="the CatGT file holding a stream's sync-wave edges, where CatGT's output "
        "does not say which it is, e.g. nidq=run_g0_tcat.nidq.xd_8_0_500.txt (repeatable)",
    )
    report.add_argument(
        "--tprime",
        action="append",
        default=[],
        metavar="STREAM=IN,OUT",
        help="a probe's TPrime conversion: a file of times in the probe's clock and "
        "TPrime's output for it, e.g. imec0=sync_in.txt,sync_out.txt (repeatable)",
    )
    report.add_argument(
        "--tprime-tostream",
        default=None,
        metavar="FILE",
        help="the NI sync-edge file TPrime was given as -tostream; with --neural it is "
        "checked against the raw NI binary, and only then is a TPrime map chained "
        "with the session fit",
    )

    from alhazen.cli.verify_recording import register_verify_recording

    register_verify_recording(sub)

    from alhazen.cli.exposure import register_exposure

    register_exposure(sub, RIG_HELP)

    from alhazen.cli.rig_test import register_rig_test

    register_rig_test(sub, RIG_HELP)

    check = sub.add_parser("check-rig", help="smoke-test a rig's devices before a session")
    check.add_argument("--rig", required=True, help=RIG_HELP)
    check.add_argument(
        "--pulse",
        action="store_true",
        help="also fire one real reward pulse and one pulse per mapped sync line",
    )
    check.add_argument(
        "--record",
        default=None,
        metavar="PATH",
        help="write what each device did to PATH (JSON), with a readable summary "
        "beside it as PATH.txt; written whether the check passes or fails",
    )

    sorter = sub.add_parser(
        "sim-sorter",
        help="publish a simulated sorted-spike stream, to rehearse check-rig with no rig",
    )
    sorter.add_argument(
        "--address",
        default="tcp://127.0.0.1:5556",
        help="ZeroMQ endpoint to publish on (default: %(default)s)",
    )
    sorter.add_argument(
        "--units", type=int, default=4, help="how many units to publish (default: %(default)s)"
    )
    sorter.add_argument(
        "--firing-hz",
        type=float,
        default=20.0,
        help="mean firing rate per unit (default: %(default)s)",
    )
    sorter.add_argument(
        "--sample-rate-hz",
        type=float,
        default=30000.0,
        help="the acquisition sample rate this stream claims (default: %(default)s)",
    )
    sorter.add_argument(
        "--heartbeat-ms",
        type=float,
        default=200.0,
        help="how often to publish coverage (default: %(default)s)",
    )
    sorter.add_argument(
        "--seed", type=int, default=0, help="spike-train seed (default: %(default)s)"
    )
    sorter.add_argument(
        "--seconds",
        type=float,
        default=None,
        help="stop after this long (default: run until interrupted)",
    )
    sorter.add_argument(
        "--fault",
        default="none",
        choices=list(FAULTS),
        help="publish a specific non-conformance instead, to rehearse the failure "
        "(default: %(default)s)",
    )

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    # The command line as this parser received it, for a session's run
    # folder to record (session.json's `command`). The program is written as
    # `alhazen`, the command a person types, whether this was started through
    # the console script or `python -m alhazen.cli.main`.
    args.invocation = ["alhazen", *(sys.argv[1:] if argv is None else argv)]
    # argparse has already refused any name not in the table (its `choices`
    # are the subparsers above), so the lookup cannot miss.
    if args.command in _PLUGINS:
        return _plugin(args)
    return _COMMANDS[args.command](args, parser)


# One handler per subcommand. Each takes the parsed arguments and the
# top-level parser (the ones with sub-subcommands print their own --help
# through it) and returns the exit code.
Handler = Callable[[argparse.Namespace, argparse.ArgumentParser], int]


def _dashboard(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from alhazen.cli.dashboard import serve

    try:
        return serve(args)
    except (OSError, ValueError) as exc:
        print(f"CANNOT OPEN DASHBOARD: {exc}", file=sys.stderr)
        return 1


def _experiment_root(task_class: Any = None) -> Callable[[], Path]:
    """Where a rig name is looked for among the experiment's own rigs — found
    only when a name needs it (``alhazen.config.rigs.ExperimentRoot``).

    With a task (``alhazen run --task``, an experiment's ``run.py``) it is the
    experiment the task's code belongs to, the folder holding its
    pyproject.toml (``alhazen.config.experiment``), wherever the command is
    typed: ``--rig lab`` from a terminal in another folder still finds that
    experiment's lab. With no task — validate, check-rig, calibrate, monitor,
    rigs, and measure mode from ``alhazen run`` — it is the current folder,
    which is where a relative ``--rig`` path is read from too. A task installed
    from a wheel has no folder of its own, and the current folder stands in.

    Lazy because finding the experiment reads its pyproject.toml, and a
    ``--rig`` given as a path must keep working for a task that has none.
    """

    def root() -> Path:
        if task_class is not None:
            from alhazen.config.experiment import find_experiment

            found = find_experiment(task_class).root
            if found is not None:
                return found
        return Path.cwd()

    return root


def _validate(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Is this rig file well-formed? Loads it exactly as a session would."""
    try:
        ref = resolve_rig(args.rig, _experiment_root())
        rig = load_rig(ref.path)
        # Loaded already, so this second read cannot fail on the file itself;
        # it is what lets the line say the file is not the whole rig.
        base = rig_extends(ref.path)
    except ConfigError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1
    extends = f", extends alhazen/{base}" if base else ""
    print(
        f"OK: {ref.describe()}{extends} — {rig.display.backend} display, "
        f"{rig.monitor.width_px}x{rig.monitor.height_px}@{rig.monitor.refresh_rate_hz:g}Hz, "
        f"data_root={rig.data_root}"
    )
    return 0


def _preview(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Draw every stimulus the experiment declares into ``--out``
    (``alhazen.stimuli.preview``). No task and no parameter file: the
    stimuli are the experiment's, whichever task or configuration runs them.

    Prints each file written, the index last. A declaration that cannot be
    used, a rig that cannot be read or an output folder that would be left
    misleading exits 1 with the reason, and nothing written.
    """
    from alhazen.stimuli.preview import write_preview

    root = Path(args.project).expanduser() if args.project else Path.cwd()
    if not (root / "pyproject.toml").is_file():
        # Said here, where the flag can be named: without it the reason would
        # read "declares no stimuli", which sends the reader to the wrong file.
        print(
            f"CANNOT PREVIEW: {root} holds no pyproject.toml. Run this in the experiment's "
            "folder, or name that folder with --project",
            file=sys.stderr,
        )
        return 1
    try:
        written = write_preview(root, args.rig, Path(args.out))
    except ConfigError as e:
        print(f"CANNOT PREVIEW: {e}", file=sys.stderr)
        return 1
    for path in written:
        print(path)
    return 0


def _rigs(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Every rig ``--rig`` can name from an experiment's folder, and whose each is.

    One table: the experiment's own rigs first, then alhazen's shared ones,
    with the file each is read from and what a reader would otherwise have
    to open it to learn — that it extends a shared rig, or that a shared rig
    is hidden from ``--rig <name>`` by the experiment's own of that name.

    Exits 1 when a rig here would be refused by name — a file that cannot be
    read, or two of the experiment's files sharing a name — so a script that
    checks a checkout can stop on it; the table is printed either way.
    """
    root = Path(args.project).expanduser() if args.project else Path.cwd()
    if not root.is_dir():
        print(f"CANNOT LIST RIGS: {root} is not a folder", file=sys.stderr)
        return 1
    try:
        rigs = list_rigs(root)
    except ConfigError as e:
        print(f"CANNOT LIST RIGS: {e}", file=sys.stderr)
        return 1
    counts: dict[str, int] = {}
    for ref in rigs:
        if ref.source == "experiment":
            counts[ref.name] = counts.get(ref.name, 0) + 1

    # Each rig by its qualified name, the spelling that says whose it is —
    # <experiment>/<name> or alhazen/<name> — and which --rig takes as well
    # as the bare name (alhazen.config.rigs.resolve_rig). The experiment's
    # part is its slug, read from its pyproject.toml without importing it.
    title = experiment_title(root)
    if title.error:
        # The slug fell back to the folder's name; say why, or a reader who
        # typed the [project] name would not know why it is refused.
        print(f"note: {title.error}", file=sys.stderr)
    rows: list[tuple[str, str, str, str]] = []
    problems = 0
    for ref in rigs:
        notes = []
        if ref.source == "experiment":
            # Relative to the experiment, as it would be typed from there.
            shown = ref.path.relative_to(root).as_posix()
            try:
                base = rig_extends(ref.path)
            except ConfigError as e:
                problems += 1
                notes.append(f"UNREADABLE: {str(e).splitlines()[0]}")
            else:
                if base:
                    notes.append(f"extends alhazen/{base}")
            if counts[ref.name] > 1:
                problems += 1
                notes.append(f"DUPLICATE NAME: --rig {ref.name} is refused until one is renamed")
        else:
            shown = ref.path.name
            if ref.shadowed:
                notes.append(
                    f"shadowed by the experiment's {ref.name} (reach this one with "
                    f"--rig alhazen/{ref.name})"
                )
        rows.append((ref.qualified(title.slug), ref.source, shown, "; ".join(notes)))

    print(
        f"rigs for {root.resolve()} (experiment {title.slug}) — give --rig a NAME, with or "
        "without its owner, or the path to a rig file\n"
    )
    header = ("NAME", "SOURCE", "FILE", "NOTE")
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(3)]
    for row in [header, *rows]:
        cells = [cell.ljust(width) for cell, width in zip(row[:3], widths, strict=True)]
        print(("  " + "  ".join([*cells, row[3]])).rstrip())
    if not any(ref.source == "experiment" for ref in rigs):
        print(f"\n  (no rig-<name>.yaml under {root / 'configs'}: only alhazen's shared rigs)")
    shared = next((ref.path.parent for ref in rigs if ref.source == "alhazen"), None)
    if shared is not None:
        print(f"\nalhazen's shared rigs (alhazen {get_version()}) are in {shared}")
    return 1 if problems else 0


def _new(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Scaffold an experiment package, and say what to type next."""
    from alhazen._scaffold import scaffold, task_name

    try:
        root = scaffold(args.name, Path(args.into), force=args.force)
    except ConfigError as e:
        print(f"CANNOT SCAFFOLD: {e}", file=sys.stderr)
        return 1
    # Every session names its task, so the commands printed do too — the
    # same name the package's entry point registers.
    task = task_name(args.name)
    print(f"created {root}")
    print("\nnext:")
    print(f"  cd {root}")
    print('  pip install -e ".[dev]"')
    print("  pytest")
    print(f"  python run.py --task {task} --mode simulate --rig configs/rig-lab.yaml --headless")
    print("\nthen, on a machine with a screen:")
    print(f"  python run.py --task {task} --mode demo --rig configs/rig-mac.yaml")
    return 0


def _report(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Summarise a finished run, and align it to a recording when given one."""
    from alhazen.analysis.report import build_report
    from alhazen.analysis.sync import AcceptanceLimits

    sync_bits: dict[str, int] = {}
    for item in args.sync_bit:
        name, _, bit = item.partition("=")
        if not name or not bit.strip().isdigit():
            parser.error(f"--sync-bit takes EVENT=BIT, got {item!r}")
        sync_bits[name.strip()] = int(bit)
    tprime: dict[str, tuple[Path | str, Path | str]] = {}
    for item in args.tprime:
        name, _, files = item.partition("=")
        in_path, _, out_path = files.partition(",")
        if not name or not in_path or not out_path:
            parser.error(f"--tprime takes STREAM=IN,OUT, got {item!r}")
        tprime[name.strip()] = (in_path.strip(), out_path.strip())
    catgt_files: dict[str, Path | str] = {}
    for item in args.catgt_edges:
        name, _, file = item.partition("=")
        if not name or not file:
            parser.error(f"--catgt-edges takes STREAM=FILE, got {item!r}")
        catgt_files[name.strip()] = file.strip()
    if args.tprime_tostream and not args.tprime:
        parser.error("--tprime-tostream needs --tprime")
    wanted = (args.max_residual_ms, args.max_residual_peak_ms, args.max_drift_ppm)
    try:
        limits = (
            None
            if all(value is None for value in wanted)
            else AcceptanceLimits(
                max_residual_rms_ms=args.max_residual_ms,
                max_residual_max_ms=args.max_residual_peak_ms,
                max_drift_ppm=args.max_drift_ppm,
            )
        )
        session_report = build_report(
            args.run,
            args.neural,
            analog_channel=args.analog_channel,
            limits=limits,
            sync_bits=sync_bits or None,
            probes=args.probes,
            catgt_dir=args.catgt,
            catgt_files=catgt_files or None,
            tprime=tprime or None,
            tprime_tostream=args.tprime_tostream,
        )
    except AlhazenError as e:
        # A run that cannot be read at all is not a report with problems,
        # it is a path that is wrong.
        print(f"CANNOT READ RUN: {e}", file=sys.stderr)
        return 1
    print(session_report.render())
    written = session_report.save()
    print(f"written: {written}")
    # Non-zero when the manifest failed or an alignment was refused, so
    # this is usable in a pipeline that must not carry on past bad data.
    return 0 if session_report.ok else 1


def _export(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Write a pseudonymized copy of a data root (analysis/export.py)."""
    from alhazen.analysis.export import REVIEW_NOTE, ExportOptions, export_deidentified
    from alhazen.errors import DataError

    try:
        report = export_deidentified(
            args.data_root,
            args.out,
            key_path=args.key,
            options=ExportOptions(
                layout=args.layout,
                age_bin_years=args.age_bin,
                keep_subject_ids=args.keep_subject_ids,
                keep_dates=args.keep_dates,
                include_journal=args.include_journal,
                include_recordings=args.include_recordings,
                drop_columns=tuple(args.drop_column),
                subjects=tuple(args.subject) if args.subject else None,
                accept_unverified_permissions=args.accept_unverified_permissions,
            ),
        )
    except (DataError, OSError, ValueError) as e:
        print(f"CANNOT EXPORT: {e}", file=sys.stderr)
        return 1
    print(
        f"exported {report.runs} run(s) of {report.subjects} subject(s) to {report.out} "
        f"({report.layout} layout, {report.files} files)"
    )
    if report.key_path is not None:
        private = "owner-only" if report.permissions_verified else "permissions not checked"
        print(f"key ({private}; keep it private, never with the export): {report.key_path}")
    if not report.permissions_verified:
        print(
            "warning: who can read the export and the key was not checked on this system",
            file=sys.stderr,
        )
    left_out = ", ".join(f"{name} x{n}" for name, n in sorted(report.omitted.items()))
    print(f"left out: {left_out or 'nothing'}")
    for warning in report.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print("not checked: free text in task columns and event payloads (export.json)")
    print(f"{report.out} is {REVIEW_NOTE}")
    return 0


def _recover(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Rebuild a crashed run's trials, events, frames and reward totals."""
    from alhazen.errors import DataError
    from alhazen.session.recover import recover_run

    try:
        found = recover_run(args.run, force=args.force)
    except (DataError, OSError, ValueError) as e:
        print(f"CANNOT RECOVER RUN: {e}", file=sys.stderr)
        return 1
    print(
        f"recovered {found.run_dir}: {found.n_trials} trial rows, {found.n_events} events, "
        f"{found.n_frames} frame intervals"
    )
    if found.reward is not None:
        print(
            f"reward: {found.reward['deliveries']} deliveries, {found.reward['pulses']} pulses, "
            f"{found.reward['failed']} failed"
        )
    if found.n_presentations is not None:
        print(f"presentations: {found.n_presentations} rows; exposure ledger: {found.exposure}")
        if found.presentation_faults:
            print(
                f"presentations FLAGGED: {len(found.presentation_faults)} fault(s); the table "
                "was written as *_presentations_flagged.csv and is not counted (docs/data.md)"
            )
            for fault in found.presentation_faults[:10]:
                print(f"  {fault}")
    for problem in found.problems:
        print(f"note: {problem}")
    return 0


def _figures(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Draw a finished run's figures from the live monitor state it saved."""
    import json

    from alhazen.live_monitor.runtime import SAVED_STATE
    from alhazen.plotting.figures import section_figures

    figures_dir = Path(args.run) / "figures"
    saved = figures_dir / SAVED_STATE
    try:
        state = json.loads(saved.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"CANNOT READ RUN: {saved}: {e}", file=sys.stderr)
        return 1
    written = section_figures(state, args.out or figures_dir, tuple(args.format))
    for path in written:
        print(f"written: {path}")
    manifest = Path(args.run) / "manifest.yaml"
    if args.out is None and manifest.is_file():
        # Figures drawn into the run are part of its record: unlisted, or
        # redrawn by another matplotlib, they would fail the run's next check.
        from alhazen.data.manifest import add_to_manifest

        add_to_manifest(Path(args.run), manifest, written)
    return 0


def _check_rig(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Smoke-test a rig's devices, through the backends a session builds."""
    try:
        ref = resolve_rig(args.rig, _experiment_root())
        rig = load_rig(ref.path)
        results = check_rig(rig, pulse=args.pulse)
    except ConfigError as e:
        # A config no session could run (a bad file, a test-only backend)
        # is not a rig fault and has no per-check line to report under.
        print(f"INVALID: {e}", file=sys.stderr)
        return 1
    for result in results:
        print(format_result(result))
    # The display is the one component this can never check: verifying it
    # means opening a window, which is a session. Said out loud rather
    # than omitted, so nobody reads a clean run as "everything works".
    print("     display: untested (needs a real session)")
    if args.record:
        from alhazen.session.checkout import build_record

        # The file the rig was read from, not the name typed: a record is held
        # up against next month's, and "lab" may by then be another file.
        record, summary = build_record(ref.path, results, pulse=args.pulse).write(args.record)
        # After the lines, not instead of them, and unconditionally: the
        # failing checkout is the one whose evidence is worth keeping, so
        # the record is never skipped on a FAIL.
        print(f"record:  {record}")
        print(f"summary: {summary}")
    # Unchanged by the record: a checkout passes on the checks alone.
    return 0 if all(r.ok for r in results) else 1


def add_mode_arguments(parser: argparse.ArgumentParser) -> None:
    """The options every mode-aware entry point takes.

    Shared with ``alhazen.cli.modes.run_experiment`` so an experiment's own
    run.py offers exactly the flags this command does. Two entry points
    that drifted apart would mean a flag that works one way at the rig and
    another way in a script.
    """
    parser.add_argument(
        "--mode",
        default="run",
        choices=[m.value for m in Mode],
        help="; ".join(f"{m.value}: {m.summary}" for m in Mode) + " (default: run)",
    )
    parser.add_argument("--rig", default=None, help=RIG_HELP)
    parser.add_argument("--params", default=None, help="path to the task's params YAML")
    # How the operator chose the params, for the session's messages: the
    # experiment workspace runs a copy of the chosen file (its run folder's
    # params.yaml) and names the original here (alhazen.task.params_source).
    parser.add_argument(
        "--params-source",
        default=None,
        help="the params file as it was chosen, for messages (default: --params as given)",
    )
    parser.add_argument("--sub", default=None, help="subject id (prompted if omitted)")
    parser.add_argument("--ses", type=int, default=None, help="session number (prompted)")
    parser.add_argument(
        "--run", type=int, default=None, help="run number (default: the next free one)"
    )
    parser.add_argument(
        "--initials",
        default=None,
        help="the subject's initials, 1-5 letters: recorded, never put in a file name "
        "(run and test: prompted if omitted)",
    )
    # Who runs the session: recorded in session.json and session.log, never
    # in a path. Optional everywhere; the experiment workspace sends the
    # experimenter chosen on its Run page, with the record's id.
    parser.add_argument(
        "--experimenter",
        default=None,
        help="the experimenter's name, recorded in session.json (optional)",
    )
    parser.add_argument(
        "--experimenter-id",
        default=None,
        help="the experimenter's record id (with --experimenter), recorded beside the name",
    )
    # Where the rig came from, when the experiment workspace launched the
    # session on its machine rig: a JSON file it wrote into its run folder,
    # recorded in session.json as rig.origin. Not for typing by hand.
    parser.add_argument(
        "--rig-origin",
        default=None,
        help="a JSON file saying where the rig came from (the experiment workspace writes "
        "it), recorded in session.json as rig.origin",
    )
    # The subject's age and sex: recorded in session.json and session.log
    # (and in participants.tsv with a new subject), never in a path. Optional
    # everywhere; the experiment workspace sends a registered subject's.
    parser.add_argument(
        "--age",
        default=None,
        help="the subject's age in years (0-120, at most one decimal), recorded in "
        "session.json (optional)",
    )
    parser.add_argument(
        "--sex",
        default=None,
        help="the subject's sex: female, male, other or prefer_not_to_say, recorded in "
        "session.json (optional)",
    )
    # The recording site (--site-*; alhazen.cli.site), optional everywhere.
    add_site_arguments(parser)
    parser.add_argument("--seed", type=int, default=None, help="session seed")
    parser.add_argument("--windowed", action="store_true", help="bordered window, for dev")
    # The two flags that override the machine rather than the experiment.
    # Any rig takes them; only one mode each honours them (alhazen.modes.flag_refusal).
    parser.add_argument(
        "--headless",
        action="store_true",
        help="simulate mode: no window and no browser — for CI and ssh",
    )
    parser.add_argument(
        "--mouse",
        action="store_true",
        help="test mode: the mouse cursor as gaze, even on a rig with an eye tracker",
    )
    # Which of the rig's devices this launch stands in for, connected or not,
    # and who supplies gaze when the tracker is one of them. Nothing is
    # simulated that is not named here (alhazen.modes.simulation).
    parser.add_argument(
        "--simulate",
        default=None,
        metavar="DEVICES",
        help=f"run, test and training: stand in for these devices, comma-separated — "
        f"{', '.join(SIMULATABLE)}, or {ALL}. The session is then a rehearsal: its data is "
        f"kept out of the rig's own",
    )
    parser.add_argument(
        "--gaze",
        default=None,
        choices=list(GAZE_SOURCES),
        help="with --simulate tracker (or all): who supplies gaze — autopilot (the task plays "
        "itself, nobody in the chair) or mouse (you play it, the cursor as your eye). "
        "Required then; there is no default",
    )
    parser.add_argument(
        "--calibration-preset",
        metavar="NAME",
        help="run, test and training: named target from configs/calibration.yaml "
        "(or Alhazen's built-in presets if the file is absent)",
    )
    # The calibration target for this run, over the rig's own setting
    # (eyetracker.calibration_target; docs/eye-tracker.md). Run and test only:
    # the modes that calibrate the rig's tracker (alhazen.modes.flag_refusal).
    parser.add_argument(
        "--calibration-target",
        default=None,
        choices=list(CALIBRATION_APPEARANCES),
        help="run and test: what calibration targets look like — the standard target, "
        "the pictures named by --calibration-images in turn, or random pictures "
        "(default: the rig's setting)",
    )
    parser.add_argument(
        "--calibration-images",
        default=None,
        metavar="NAMES",
        help="run and test: comma-separated calibration picture names (e.g. monkey_1,food_3) — "
        "the pictures to show, or the set a random picture is drawn from",
    )
    parser.add_argument(
        "--calibration-motion",
        default=None,
        choices=list(CALIBRATION_MOTIONS),
        help="run and test: still targets, targets that pulsate (swell and shrink "
        "smoothly), or a ring around the target that shrinks onto it (ring_shrink) or "
        "swells out and comes back with a knock until the target is fixated (ring_knock) "
        "(default: the rig's setting)",
    )
    live_monitor_group = parser.add_mutually_exclusive_group()
    live_monitor_group.add_argument(
        "--live-monitor", action="store_true", default=None, help="enable the live monitor"
    )
    live_monitor_group.add_argument(
        "--no-live-monitor",
        action="store_false",
        dest="live_monitor",
        help="disable the live monitor",
    )
    parser.set_defaults(live_monitor=None)
    parser.add_argument(
        "--no-live-monitor-browser",
        action="store_true",
        help="serve the live monitor without opening a browser window",
    )
    # The live monitor's two switchable streams, as the session starts
    # (LiveMonitorConfig.gaze_traces/.camera); the operator can still switch
    # either on the page. None leaves the rig's setting.
    parser.add_argument(
        "--gaze-traces",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="start the live monitor with the Trial view's gaze traces on or off "
        "(default: the rig's live_monitor.gaze_traces)",
    )
    parser.add_argument(
        "--eye-camera",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="start the live monitor with the eye camera image on or off "
        "(default: the rig's live_monitor.camera)",
    )
    parser.add_argument("--curriculum", default=None, help="path to a curriculum YAML")
    # training (alhazen.training.ladder): which stage of which ladder. The
    # stage's own params file and overrides are the session's params, so
    # --params is refused beside --stage.
    parser.add_argument(
        "--ladder",
        default=None,
        help="training, test and simulate: the training ladder — a label or name run.py's "
        "LADDERS registers, or a ladder file (default: the one ladder run.py registers)",
    )
    parser.add_argument(
        "--stage",
        default=None,
        help="training: the ladder stage to run (required); test and simulate: rehearse it",
    )
    # test / simulate
    parser.add_argument(
        "--trials-per-condition",
        type=int,
        default=1,
        help="test and simulate modes: repetitions of each condition (default: %(default)s)",
    )
    # demo
    parser.add_argument(
        "--screenshots",
        default=None,
        help="demo mode: directory for screenshots (default: the working directory)",
    )
    # movie
    parser.add_argument(
        "--out",
        default="movies",
        help="movie mode: directory for the files (default: %(default)s)",
    )
    parser.add_argument(
        "--clip",
        action="append",
        default=[],
        metavar="NAME",
        help="movie mode: record only the clip with this name; repeatable (default: all)",
    )
    parser.add_argument(
        "--sheet",
        nargs="?",
        const="",
        default=None,
        metavar="PATH",
        help="movie mode: one tiled movie of every clip, each labelled, instead of a "
        "file per clip (default path: <out>/all-clips.mp4)",
    )
    parser.add_argument(
        "--columns",
        type=int,
        default=None,
        help="movie mode: how many sheet columns (default: near-square)",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=1.0,
        help="movie mode: shrink each frame by this factor — 0.5 quarters the file "
        "of a full-resolution rig (default: %(default)s)",
    )
    # measure
    parser.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="MEASUREMENT",
        help="measure mode: a measurement to skip; repeatable",
    )
    parser.add_argument(
        "--presses",
        type=int,
        default=None,
        help="measure mode: how many keypresses to time (default: the mode's own)",
    )
    # The selectable measurements (alhazen.modes.measure_jobs). Without
    # --measure, measure mode runs its original fixed list exactly as before.
    parser.add_argument(
        "--measure",
        action="append",
        default=[],
        metavar="KEY",
        help="measure mode: run this measurement (e.g. monitor.refresh); repeatable. They run "
        "in their own fixed order. --list-measurements shows them",
    )
    parser.add_argument(
        "--list-measurements",
        action="store_true",
        help="measure mode: list the measurements this installation offers, as JSON, and exit",
    )
    parser.add_argument(
        "--measure-input",
        action="append",
        default=[],
        metavar="KEY.NAME=VALUE",
        help="measure mode: a value an operator would otherwise type at the rig, e.g. "
        "monitor.geometry.distance_cm=57.2 or monitor.luminance.readings=meter.csv; repeatable",
    )
    parser.add_argument(
        "--measure-status",
        default=None,
        metavar="PATH",
        help="measure mode: keep the progress of the selected measurements in this JSON file",
    )
    # The experiment dashboard's "Answer on the dashboard" (modes/measure_answers.py):
    # prompts go into the status file and their answers come back in this file,
    # instead of being typed on the rig's window.
    parser.add_argument(
        "--measure-answers",
        default=None,
        metavar="PATH",
        help="measure mode: ask the operator in the Workspace. Prompts go into "
        "--measure-status and answers are read from this JSON file",
    )
    # Where the experiment workspace's Rigs page keeps a rig config's
    # measurements (cli/rig_measurements.py): a run measuring a config with no
    # experiment open has no experiment data folder to write under.
    parser.add_argument(
        "--measure-out",
        default=None,
        metavar="DIR",
        help="measure mode: write the report into this folder instead of <data_root>/measurements",
    )
    # Asked by the experiment workspace before a launch (alhazen.cli.duration):
    # the same command line, answered with an estimate instead of a session.
    parser.add_argument(
        "--estimate-duration",
        action="store_true",
        help="print, as JSON, how long this session would take, and exit: opens no window "
        "or device, asks for no subject, writes nothing",
    )


# What a process exits with when it ends on an interrupt (128 + SIGINT).
STOPPED_EXIT = 130


def _run_session(
    args: argparse.Namespace,
    task_class: Any = None,
    params_hook: Callable[[Any, argparse.Namespace], Any] | None = None,
) -> int:
    """Dispatch one of the six modes; a stop ends it with one line.

    A stop (the dashboard's Stop run, Ctrl+C) reaches every mode as
    KeyboardInterrupt. The session's own teardown has run by the time it
    arrives here, so all that is left is to say so: a traceback through
    PsychoPy's flip read as a crash, and was not one.
    """
    try:
        return _dispatch_session(args, task_class=task_class, params_hook=params_hook)
    except KeyboardInterrupt:
        return _say_stopped()


def _say_stopped() -> int:
    """The one line a stopped launch ends its console with, and its exit code."""
    who = os.environ.get(STOPPED_BY_ENV) or "the keyboard"
    print(f"Stopped from {who}", file=sys.stderr, flush=True)
    return STOPPED_EXIT


def _stoppable(handler: Callable[..., int]) -> Callable[..., int]:
    """A command that ends on a stop with that one line, not a traceback."""

    def run(*args: Any, **kwargs: Any) -> int:
        try:
            return handler(*args, **kwargs)
        except KeyboardInterrupt:
            return _say_stopped()

    return run


def _dispatch_session(
    args: argparse.Namespace,
    task_class: Any = None,
    params_hook: Callable[[Any, argparse.Namespace], Any] | None = None,
) -> int:
    """Dispatch one of the six modes.

    All six arrive through the same command because they are six ways of
    starting the same experiment, and an experimenter who has to remember a
    different command per mode will use one of them and forget the rest. What
    they share is the task and the rig; what differs is what happens next.

    The params come from the task itself unless the invocation says
    otherwise (``_load_params``, ``_apply_params_hook``), so ``alhazen run
    --task`` and an experiment's ``run.py`` start the same session.
    ``params_hook`` is ``run.py``'s own (``run_experiment``'s
    ``params_hook=``), and replaces the task's; ``alhazen run`` passes None,
    which leaves the task's in charge.
    """
    # Armed before anything else, so a stop that arrives while the rig or the
    # task is still loading already ends the session through teardown rather
    # than on the spot. The workspace's Stop run is a console break on Windows,
    # which Python would otherwise let kill the process with no `finally` run
    # at all (alhazen.cli.console_break); elsewhere this does nothing.
    interrupt_on_console_break()

    from alhazen.cli.tasks import installed_tasks, load_task_class

    mode = Mode(args.mode)

    # A training stage decides the task and its params (--stage; the ladder
    # file), so it is settled before anything reads either — the estimate
    # included. A refusal is a usage error, before anything loads.
    try:
        task_class = _settle_training_stage(args, mode, task_class)
    except ConfigError as e:
        print(f"CANNOT RUN: {e}", file=sys.stderr)
        return 2

    # The workspace's question before a launch: answered from the same
    # arguments, before anything here prompts, opens or writes.
    if getattr(args, "estimate_duration", False):
        from alhazen.cli.duration import estimate_duration

        return estimate_duration(args, task_class)

    # Refused before anything loads: a flag the mode cannot honour is a
    # usage error, and finding that out after the rig opened a window is
    # the wrong moment.
    # What this launch stands in for, checked the same way: a device name
    # --simulate does not know, or a tracker simulated with nobody chosen to
    # supply gaze, is a usage error. A namespace built without the two flags
    # (an older caller's) simulates nothing.
    try:
        args.simulate_choice = SimulateChoice.parse(
            getattr(args, "simulate", None), getattr(args, "gaze", None)
        )
    except ValueError as exc:
        print(f"CANNOT RUN: {exc}", file=sys.stderr)
        return 2
    refusal = flag_refusal(
        mode,
        headless=args.headless,
        mouse=args.mouse,
        calibration=_calibration_flags(args),
        simulate=args.simulate_choice,
    )
    if refusal is not None:
        print(f"CANNOT RUN: {refusal}", file=sys.stderr)
        return 2
    # Initials typed on the command line are held to their rule in every
    # mode, before anything loads: a typo is a usage error however little
    # the mode does with them.
    refused = _normalize_initials_flag(args)
    if refused is not None:
        print(refused, file=sys.stderr)
        return 2
    # The experimenter likewise: --experimenter-id alone, a name of several
    # lines, an id that is not a plain code, are usage errors in every mode.
    try:
        args.experimenter_record = Experimenter.parse(
            getattr(args, "experimenter", None), getattr(args, "experimenter_id", None)
        )
    except ValueError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    # Where the rig came from (--rig-origin), read now: a file that is not a
    # JSON object is a usage error before anything loads.
    try:
        args.rig_origin_record = _read_rig_origin(getattr(args, "rig_origin", None))
    except ValueError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    # The subject's age and sex likewise: held to their rules in every mode.
    try:
        args.demographics = SubjectDemographics.parse(
            getattr(args, "age", None), getattr(args, "sex", None)
        )
    except ValueError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2

    if mode is Mode.MEASURE and getattr(args, "list_measurements", False):
        return _list_measurements()

    if getattr(args, "list", False):
        tasks = installed_tasks()
        if not tasks:
            print("no tasks installed — install an experiment package first")
            return 0
        for name, point in sorted(tasks.items()):
            print(f"{name}\t{point.value}")
        return 0

    # Measure mode asks nothing of the experiment — it is about the machine —
    # so it is the one mode that runs without a task installed.
    needed = ["rig"] if mode is Mode.MEASURE or task_class is not None else ["task", "rig"]
    missing = [name for name in needed if getattr(args, name) is None]
    if missing:
        print(
            f"alhazen run --mode {mode.value} needs --{' and --'.join(missing)}"
            f" (or --list to see what is installed)",
            file=sys.stderr,
        )
        return 2

    # The task is loaded before the rig because a rig NAME is looked up in the
    # experiment the task belongs to (_experiment_root). Measure mode runs
    # without a task, and looks in the current folder.
    try:
        if task_class is None and mode is not Mode.MEASURE:
            task_class = load_task_class(args.task)
        root = _experiment_root(task_class)
        args.rig_ref = resolve_rig(args.rig, root)
        rig = load_rig(args.rig_ref.path)
        # The calibration target this run asked for, laid over the rig's own
        # and validated with it, so the snapshot records what was drawn.
        rig = _apply_calibration_args(args, rig, root)
        # And the live monitor's streams as this launch asked to start them,
        # so the snapshot records how the session began.
        rig = with_live_streams(
            rig,
            gaze_traces=getattr(args, "gaze_traces", None),
            camera=getattr(args, "eye_camera", None),
        )
    except ConfigError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1
    # From here on args.rig names the file the rig was read from, as
    # args.params does below for the params: the snapshot's `sources["rig"]`
    # has always been a path, so a name typed on the command line is recorded
    # beside it (`rig_name`, `rig_source`; _trial_session) and not in its place.
    args.rig = str(args.rig_ref.path)
    # Where this rig's measured gamma is kept (_gamma_beside), for the session.
    args.gamma_beside = _gamma_beside(args.rig_ref, root)

    # Run mode on a development rig (`real_data: false`: the shared laptop
    # every run.py starts on, the mac, the lab rehearsal) is refused as soon
    # as the rig is read — before the params load, before anyone is asked for
    # a subject, before the params hook (which may load and save a subject's
    # state) and before build_session makes a folder, registers the subject or
    # connects a device. A forgotten --rig used to record a session with no
    # tracker into the real data root. Exit 2, like the flag refusal above: a
    # usage error. docs/rigs.md §5.
    # A launch that simulates anything is a rehearsal, which is what a
    # development rig is for: its data never reaches the real data root.
    refusal = (
        None
        if args.simulate_choice
        else real_data_refusal(
            mode,
            rig,
            args.rig_ref,
            instead=lambda: _real_data_instead(
                args, root, windowless=rig.display.backend == "simulated"
            ),
        )
    )
    if refusal is not None:
        print(f"CANNOT RUN: {refusal}", file=sys.stderr)
        return 2
    # Likewise run or training mode on a rig that names a stand-in for any
    # device (a simulated display, the mouse for a tracker, a simulated
    # reward, sync, recorder or spike source) with nothing simulated on
    # purpose: its session would be filed as measured data. The same rule
    # build_mode_session applies, made here for the same reason as the one
    # above — before the params hook. docs/rigs.md §5.
    refusal = stand_in_refusal(
        mode.value,
        device_identities(rig),
        rig_file=args.rig,
        chosen=bool(args.simulate_choice),
    )
    if refusal is not None:
        print(f"CANNOT RUN: {refusal}", file=sys.stderr)
        return 2

    if mode is Mode.MEASURE:
        return _measure_rig(args, rig, root)

    try:
        # From here on args.params names the file the params actually came
        # from — the task's own when nobody named one — so the snapshot's
        # `sources`, the line printed before trial one and the params hook
        # all see the file that ran, not the flag that was typed.
        if getattr(args, "training", None) is not None:
            # The stage's params: its file with its overrides and its reward,
            # already validated through the task's model (resolve_stage).
            params = args.training.params
        else:
            params, args.params = _load_params(task_class, args.params)
    except ConfigError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1

    # Who is in the chair and which session this is, settled BEFORE the
    # params hook runs, because deriving params from exactly those is what a
    # hook is for. It used to run first, so a subject typed at the prompt
    # reached it as None, and a search state carried across sessions was
    # filed under `sub-None` with nothing saying so. The params file is still
    # loaded and checked before anyone is asked anything.
    if mode.runs_trials:
        refused = _settle_subject_and_session(args, mode)
        if refused is not None:
            print(refused, file=sys.stderr)
            return 2

    try:
        params = _apply_params_hook(task_class, params, args, params_hook)
    except ConfigError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1

    if mode is Mode.DEMO:
        return _demo_task(args, rig, task_class(params), params)
    if mode is Mode.MOVIE:
        return _movie_task(args, rig, task_class(params), params)
    return _trial_session(args, rig, task_class(params), params, mode)


def _calibration_flags(args: argparse.Namespace) -> bool:
    """Whether any calibration-target flag was given. A namespace built
    without them (an older caller's) has none."""
    return any(
        getattr(args, name, None) is not None
        for name in (
            "calibration_preset",
            "calibration_target",
            "calibration_images",
            "calibration_motion",
        )
    )


def _apply_calibration_args(
    args: argparse.Namespace, rig: RigConfig, root: Callable[[], Path]
) -> RigConfig:
    preset = getattr(args, "calibration_preset", None)
    target = (
        load_preset(_calibration_preset_root(args, root), preset) if preset is not None else None
    )
    return with_calibration_target(
        rig,
        target=target,
        appearance=args.calibration_target,
        images=_calibration_images(args.calibration_images),
        motion=args.calibration_motion,
    )


def _calibration_preset_root(args: argparse.Namespace, task_root: Callable[[], Path]) -> Path:
    # Workspace runs the selected project's run.py. Its catalog belongs to
    # that project even when the task or training stage imports a class.
    invocation = getattr(args, "invocation", ())
    if invocation and Path(invocation[0]).name == "run.py":
        return Path(invocation[0]).absolute().parent
    training = getattr(args, "training", None)
    if training is not None:
        # The standalone CLI can load a ladder without a project run.py.
        for parent in training.ladder_file.resolve().parents:
            if (parent / "pyproject.toml").is_file() or (parent / "run.py").is_file():
                return parent
        return Path.cwd()
    return task_root()


def _calibration_images(text: str | None) -> list[str] | None:
    """``--calibration-images`` as a list of names; None when not given. An
    empty name (``a,,b``, a trailing comma) is refused rather than dropped."""
    if text is None:
        return None
    names = [name.strip() for name in text.split(",")]
    if not all(names):
        raise ConfigError(
            f"--calibration-images {text!r}: give picture names separated by commas, "
            "with no empty entries"
        )
    return names


def _real_data_instead(
    args: argparse.Namespace, root: Callable[[], Path], *, windowless: bool = False
) -> list[str]:
    """What to type instead of a run-mode command refused on a development
    rig, in the command line's words: the lines ``real_data_refusal`` puts
    between its first sentence and the deliberate exception.

    The rigs offered are the ones here that collect real data
    (``config.rigs.collecting_rigs``), spelled as ``--rig`` takes them: a
    rig file that cannot be read is named as left out, and a folder whose
    rigs cannot be listed at all says why, so the suggestion never quietly
    shrinks. Called only for a refused session.
    """
    lines: list[str] = []
    # Set by run_experiment when run.py's default stood in for --rig: the
    # common case, a forgotten --rig, and the first thing to know about it.
    if getattr(args, "rig_defaulted", False):
        lines.append("No --rig was given, so run.py started on its default rig.")
    try:
        collecting, unreadable = collecting_rigs(root())
    except ConfigError as e:
        lines.append(f"To record a subject, name the machine it sits at with --rig ({e}).")
    else:
        if collecting:
            options = _either([f"--rig {ref.name}" for ref in collecting])
            line = (
                f"To record a subject, name the machine it sits at: {options} "
                "(the rigs here that collect real data)."
            )
        else:
            line = (
                "To record a subject, name the machine it sits at with --rig; no rig here "
                "collects real data (`alhazen rigs` lists them)."
            )
        if unreadable:
            names = ", ".join(str(ref.path) for ref in unreadable)
            line += f" Not considered, because they cannot be read: {names}."
        lines.append(line)
    if windowless:
        # Test mode is a person at a window, and this rig has none.
        lines.append(
            "To try the session on this rig, use --mode simulate --headless (its display is "
            "simulated, so nobody can sit a test session at it); the data goes to the "
            "rehearsal root."
        )
    else:
        lines.append(
            "To try the session on this machine, use --mode test or --mode simulate; "
            "their data goes to the rehearsal root."
        )
    return lines


def _either(options: list[str]) -> str:
    """``a``, ``a or b``, ``a, b or c``: alternatives as a sentence says them."""
    if len(options) <= 2:
        return " or ".join(options)
    return f"{', '.join(options[:-1])} or {options[-1]}"


def _training_task_table(args: argparse.Namespace, task_class: Any) -> dict[str, Any]:
    """run.py's TASKS table as ``run_experiment`` handed it on, else one
    built from what this command can load: the task it was given, or the
    installed task the stage names (``alhazen run``)."""
    table = getattr(args, "tasks_table", None)
    if table:
        return dict(table)
    from alhazen.cli.tasks import installed_tasks, load_task_class
    from alhazen.task.task import default_params_path

    if task_class is not None:
        name = getattr(task_class, "name", task_class.__name__)
        return {name: (task_class, default_params_path(task_class))}

    class _Installed(dict):  # loads a task class the first time a stage names it
        def __contains__(self, name: object) -> bool:
            return isinstance(name, str) and name in installed_tasks()

        def __getitem__(self, name: str) -> Any:
            loaded = load_task_class(name)
            return (loaded, default_params_path(loaded))

        def __iter__(self) -> Any:
            return iter(installed_tasks())

    return _Installed()


def _settle_training_stage(args: argparse.Namespace, mode: Mode, task_class: Any) -> Any:
    """Resolve ``--stage`` (alhazen.training.ladder) into ``args.training``,
    and return the task class the stage runs; ``task_class`` unchanged when
    the command names no stage. Raises ConfigError for a refusal, in the
    words the person at the rig needs."""
    from alhazen.training.ladder import find_ladder, resolve_stage

    stage = getattr(args, "stage", None)
    args.training = None
    if mode is Mode.TRAINING and not stage:
        raise ConfigError(
            "training mode runs one stage of the experiment's training ladder: name it with "
            "--stage (and --ladder when the experiment registers several)"
        )
    if not stage:
        if getattr(args, "ladder", None):
            raise ConfigError("--ladder names a training ladder, but no --stage was given")
        return task_class
    if mode not in (Mode.TRAINING, Mode.TEST, Mode.SIMULATE):
        raise ConfigError(
            f"--stage runs a training stage in training mode, or rehearses it in test or "
            f"simulate mode; {mode.value} mode does not take one"
        )
    if getattr(args, "params_explicit", False):
        raise ConfigError(
            "--params cannot be given with --stage: a training stage names its own params file "
            "and overrides (the ladder file), and another file would run a stage nobody wrote"
        )
    label, path = find_ladder(getattr(args, "ladder", None) or "", getattr(args, "ladders", None))
    resolved = resolve_stage(
        path, stage, _training_task_table(args, task_class), ladder_label=label
    )
    named = getattr(args, "task", None)
    if getattr(args, "task_explicit", False) and named not in (None, resolved.task_name):
        raise ConfigError(
            f"--task {named} disagrees with stage {stage!r}, which runs {resolved.task_name}; "
            f"leave --task out with --stage"
        )
    args.training = resolved
    args.task = resolved.task_name
    args.params = str(resolved.params_file) if resolved.params_file is not None else None
    return resolved.task_class


def _load_params(task_class: Any, named: str | None) -> tuple[Any, str | None]:
    """The params a session starts from, and the file they came from (None:
    the params model's own defaults).

    The first of these that applies:

    1. the file the invocation names — ``--params``, or for an experiment's
       ``run.py`` its ``default_params=``, which ``run_experiment`` installs
       as ``--params``'s default, so either one takes precedence over the
       task's;
    2. the file the task declares (``Task.default_params``). A declared file
       that is not there raises ``ConfigError`` naming it;
    3. the params model's defaults — only for a task that declares no file,
       which is what every task got before it could.

    ``alhazen run`` used to go straight from 1 to 3, so with no ``--params``
    it ran the model's defaults in place of the experiment's own file
    without a word — for one experiment, 432 trials of a 576-trial design.
    """
    from alhazen.config.loader import load_model
    from alhazen.task.task import default_params_path

    path = named
    if path is None:
        declared = default_params_path(task_class)
        path = str(declared) if declared is not None else None
    if path is None:
        return task_class.params_model(), None
    return load_model(path, task_class.params_model), path


def _normalize_initials_flag(args: argparse.Namespace) -> str | None:
    """``args.initials`` as they are recorded (uppercase), or why they cannot
    be — the rule's own words, for the caller to print.

    None (not given) stays None. Read with a default because a namespace
    built by code other than `add_mode_arguments` may not carry the flag.
    """
    given = getattr(args, "initials", None)
    if given is None:
        args.initials = None
        return None
    try:
        args.initials = normalize_initials(given)
    except ValueError as e:
        return f"INVALID: {e}"
    return None


def _settle_subject_and_session(args: argparse.Namespace, mode: Mode) -> str | None:
    """Fill in ``args.sub``, ``args.ses`` and ``args.initials`` for a session
    that runs trials, or return why they cannot be — a usage error for the
    caller to print.

    Simulate mode names its own subject: nobody is there to ask, and it
    needs no initials. ``run`` and ``test`` name a real subject, so they need
    all three — the initials are what catch a mistyped subject number against
    the registry (data/participants.py). A missing flag is prompted for — an
    experimenter at a rig types this with an animal already waiting and
    should not have to remember the flag names — but only where a person can
    answer. With stdin not a terminal (nohup, CI, a batch script) input()
    blocks forever or dies in a raw EOFError, so the missing flags are
    refused instead.

    Idempotent: flags already settled are left as they are, and nothing is
    asked twice.
    """
    refused = _normalize_initials_flag(args)
    if refused is not None:
        return refused
    # The autopilot as the subject (simulate mode, or --gaze autopilot in
    # any mode) is nobody to ask and nobody to register.
    choice = getattr(args, "simulate_choice", None)
    if mode is Mode.SIMULATE or (choice is not None and choice.autopilot):
        if args.sub is None:
            args.sub = "sim"
        if args.ses is None:
            args.ses = 1
        return None
    missing = [
        flag
        for flag, value in (("--sub", args.sub), ("--ses", args.ses), ("--initials", args.initials))
        if value is None
    ]
    if missing and not (sys.stdin and sys.stdin.isatty()):
        return (
            f"{' and '.join(missing)} required: stdin is not a terminal, so "
            f"{mode.value} mode cannot prompt for them"
        )
    if args.sub is None:
        args.sub = input("subject id: ").strip()
    if args.ses is None:
        args.ses = _ask_session_number()
    if args.initials is None:
        args.initials = _ask_initials()
    return None


def _ask_initials() -> str:
    """Prompt until the answer is initials by the rule (config.models
    INITIALS_RULE): 1 to 5 letters, recorded uppercase.

    Asked again on a bad answer, with the same ``INVALID:`` line the flag
    gets, for the same reason as the session number: the person who mistyped
    is right there, with a subject waiting.
    """
    while True:
        answer = input("subject initials: ")
        try:
            return normalize_initials(answer)
        except ValueError as e:
            print(f"INVALID: {e}", file=sys.stderr)


def _ask_session_number() -> int:
    """Prompt until the answer is a session number: a whole number, 1 or more.

    A typo used to end in a raw ValueError traceback, with the rig config
    loaded and an animal waiting. Asked again instead — the person who
    mistyped is right there — and each bad answer is named with the same
    ``INVALID:`` the CLI prints for every other bad input. Sessions start at
    1 because ``SessionInfo`` refuses anything lower; refusing it here saves
    the experimenter from meeting that as a validation error later.
    """
    while True:
        answer = input("session number: ").strip()
        try:
            session = int(answer)
        except ValueError:
            session = 0  # not a number at all; reported by the check below
        if session >= 1:
            return session
        print(
            f"INVALID: session number must be a whole number, 1 or more; got {answer!r}",
            file=sys.stderr,
        )


def _apply_params_hook(
    task_class: Any,
    params: Any,
    args: argparse.Namespace,
    run_py_hook: Callable[[Any, argparse.Namespace], Any] | None,
) -> Any:
    """The params after the experiment's params hook, re-validated; unchanged
    when there is none.

    ``run.py``'s hook (``run_experiment(params_hook=...)``), when given,
    replaces the task's own (``Task.params_hook``) — they are not chained,
    so a ``run.py`` written before tasks could declare one keeps doing
    exactly what it did. A task that declares none is not touched at all.

    What the hook returns is re-validated through the task's own model, so a
    hook that returns something the task cannot express fails here — with
    the config still on screen — rather than mid-session. Same rule a
    training stage's overrides follow. An exception the hook raises is its
    own, and is not caught.
    """
    from alhazen.task.task import declared_params_hook

    if run_py_hook is not None:
        hook, whose = run_py_hook, f"the params hook run.py passes for {task_class.__name__}"
    else:
        declared = declared_params_hook(task_class)
        if declared is None:
            return params
        hook, whose = declared, f"{task_class.__name__}.params_hook()"
    try:
        return task_class.params_model.model_validate(hook(params, args))
    except ValidationError as e:
        raise ConfigError(
            f"{whose} returned something {task_class.params_model.__name__} cannot accept:\n{e}"
        ) from e


def _params_line(args: argparse.Namespace, task: Any, params: Any) -> str:
    """Where this session's params came from, in one line before trial one.

    The snapshot records it (``sources``), but a snapshot is read after the
    session; the experimenter reads this before it, which is when a wrong
    file — or no file at all — can still be stopped.
    """
    if args.params:
        # The file as chosen, when that is not the file loaded: a session the
        # experiment workspace started runs a copy (alhazen.task.params_source).
        source = getattr(args, "params_source", None)
        if source and source != args.params:
            return f"params: {args.params} (chosen as {source})"
        return f"params: {args.params}"
    return (
        f"params: the defaults of {type(params).__name__} — no --params given, and "
        f"{type(task).__name__} declares no default_params()"
    )


def _seed_line(seed: int, *, drawn: bool) -> str:
    """The session's seed in one line before trial one, and how to run with
    it again.

    A session given no --seed draws a fresh one, which the snapshot and
    session.log record; both are read after the session, and the console is
    what the experimenter reads before it — and what the experiment workspace
    reads to show the drawn seed in its history (cli/workspace.py
    ``SEED_LINE``: the line starts ``seed: <digits>``).
    """
    if drawn:
        return f"seed: {seed} (drawn for this run; --seed {seed} repeats it)"
    return f"seed: {seed} (as given with --seed)"


def _list_measurements() -> int:
    """Print the measurements this installation offers, in run order, as
    JSON: alhazen's own and every installed experiment package's."""
    from alhazen.modes.measure_jobs import catalog, installed_jobs

    try:
        jobs = installed_jobs()
    except ValueError as e:
        print(f"CANNOT LIST MEASUREMENTS: {e}", file=sys.stderr)
        return 1
    print(json.dumps(catalog(jobs), indent=2))
    return 0


def _measure_selected(
    args: argparse.Namespace, rig: Any, beside: Path, gamma_beside: Path | None = None
) -> int:
    """Run the measurements named with --measure, in their own order, into
    one report beside the rig config (alhazen.modes.measure_jobs)."""
    from alhazen.core.clock import MonotonicClock
    from alhazen.modes.measure_builtin import rig_devices
    from alhazen.modes.measure_jobs import (
        StatusFile,
        installed_jobs,
        parse_inputs,
        plan,
        run_jobs,
    )

    try:
        jobs = installed_jobs()
        ordered = plan(jobs, args.measure)
        inputs = parse_inputs(args.measure_input)
        needing = [job.key for job in ordered if job.subject == "required"]
        if needing and not args.sub:
            raise ValueError(f"{', '.join(needing)} measure the subject in the chair: give --sub")
    except ValueError as e:
        print(f"CANNOT MEASURE: {e}", file=sys.stderr)
        return 2
    unknown = sorted({name.rsplit(".", 1)[0] for name in inputs} - {job.key for job in ordered})
    if unknown:
        print(
            f"CANNOT MEASURE: --measure-input names {', '.join(unknown)}, which is not selected",
            file=sys.stderr,
        )
        return 2
    answers = getattr(args, "measure_answers", None)
    if answers and not args.measure_status:
        print(
            "CANNOT MEASURE: --measure-answers needs --measure-status, where the prompts go",
            file=sys.stderr,
        )
        return 2
    destination = beside
    # One clock for the run: the tracker stamps its camera frames and its
    # calibration with it, and the live monitor reads those times.
    clock = MonotonicClock()
    devices = rig_devices(rig, windowed=args.windowed, clock=clock)
    status = StatusFile(
        Path(args.measure_status) if args.measure_status else None,
        answers="dashboard" if answers else "rig",
    )
    try:
        live = _measure_live_view(args, rig, ordered, inputs, clock)
    except SessionError as e:
        # The page's server did not start. Said and stopped, before any device
        # opens: a run that went on without the page it was asked for would
        # have the operator calibrating blind and wondering where it is.
        print(
            f"CANNOT MEASURE: {e}. Give --no-live-monitor to measure without the live monitor.",
            file=sys.stderr,
        )
        return 1
    print("measuring, in this order: " + ", ".join(job.key for job in ordered))
    saved: list[Path] = []
    try:
        report = run_jobs(
            rig,
            str(args.rig),
            ordered,
            devices=devices,
            # With a live monitor, every prompt's wait keeps it current (the
            # camera image, the panels), the wait at the end of the run too.
            operator=_measure_operator(devices, answers, status, live),
            inputs=inputs,
            output_dir=destination.with_suffix(""),
            status=status,
            argv=sys.argv,
            on_finish=lambda r: saved.append(r.save(destination)),
            subject=args.sub,
            live=live,
            gamma_beside=gamma_beside,
        )
    finally:
        # The page's server is this process's child: stopped here whatever
        # the run did, so none is left serving a run that is over.
        if live is not None:
            live.close()
    print(report.render())
    print(f"written: {saved[0]}")
    # Non-zero unless every selected measurement produced a result and none
    # failed: an unavailable or cancelled one is not a clean bill of health.
    return 0 if report.ok else 1


def _measure_operator(devices: Any, answers: str | None, status: Any, live: Any) -> Any:
    """Who answers the measurements' prompts: the rig's window and keyboard, or with
    --measure-answers the experiment dashboard (modes/measure_answers.py), which reads
    each prompt from the status file and writes its answer to that file. Either way
    the live monitor, when there is one, is kept current while a prompt waits."""
    from alhazen.modes.measure_builtin import WindowOperator

    idle = live.idle if live is not None else None
    window = WindowOperator(devices, idle=idle)
    if not answers:
        return window
    from alhazen.modes.measure_answers import AnswerFileOperator

    def show(text: str) -> None:
        # Only on a window that is already open: a prompt must not open the rig's
        # display for a measurement that never needed it.
        if devices.is_open("display"):
            devices.get("display").show_message(text)

    return AnswerFileOperator(Path(answers), status.prompt, window=window, show=show, idle=idle)


def _measure_live_view(
    args: argparse.Namespace, rig: Any, ordered: Any, inputs: dict[str, str], clock: Any
) -> Any:
    """The run's live monitor, or None when it has none.

    It has one when a selected measurement uses the eye tracker and can run
    on this rig (the page shows the tracker's camera, its calibration and the
    accuracy check, and nothing else), and the live monitor is on: the rig's
    ``live_monitor.enabled``, or ``--live-monitor`` / ``--no-live-monitor``
    when given. Its address is printed as a session's is, which is also where
    the experiment workspace reads it from to show the page.
    """
    from alhazen.modes.measure_live import open_live_view, wants_live_view

    enabled = rig.live_monitor.enabled if args.live_monitor is None else args.live_monitor
    if not enabled or not wants_live_view(rig, ordered, inputs):
        return None
    live = open_live_view(
        rig,
        subject=args.sub,
        clock=clock,
        open_browser=False if args.no_live_monitor_browser else None,
    )
    print(f"live monitor: {live.url}")
    return live


def _measure_rig(args: argparse.Namespace, rig: Any, root: Callable[[], Path]) -> int:
    """Measure the rig and write the report under its data root."""
    from alhazen.modes.measure import run_measurements

    # Where the report will go, settled BEFORE anything is measured: the
    # rig's data root, which every rig names (_measurement_path).
    beside = _measurement_path(rig, args.rig_ref.name, getattr(args, "measure_out", None))
    if getattr(args, "measure", None):
        if args.skip or args.presses is not None:
            print(
                "CANNOT MEASURE: --skip and --presses belong to the original fixed list; with "
                "--measure, choose the measurements to run (and give input.keys.presses with "
                "--measure-input)",
                file=sys.stderr,
            )
            return 2
        return _measure_selected(args, rig, beside, _gamma_beside(args.rig_ref, root))
    if (
        getattr(args, "measure_input", None)
        or getattr(args, "measure_status", None)
        or getattr(args, "measure_answers", None)
    ):
        print(
            "CANNOT MEASURE: --measure-input, --measure-status and --measure-answers go with "
            "--measure",
            file=sys.stderr,
        )
        return 2
    extra = {} if args.presses is None else {"n_presses": args.presses}
    try:
        report = run_measurements(
            rig, str(args.rig), windowed=args.windowed, skip=tuple(args.skip), **extra
        )
    except ValueError as e:
        # A --skip naming a measurement that does not exist. Rejected rather
        # than ignored: an experimenter who thinks they skipped the tracker
        # and did not will sit through it wondering why.
        print(f"CANNOT MEASURE: {e}", file=sys.stderr)
        return 2
    except DisplayError as e:
        # The rig's window could not open (PsychoPy missing from this
        # interpreter, a framebuffer the wrong size...): nothing was
        # measured, and the message says why and what to do.
        print(f"CANNOT MEASURE: {e}", file=sys.stderr)
        return 1
    print(report.render())
    written = report.save(beside)
    print(f"written: {written}")
    # Non-zero when something disagrees with the config, so this is usable in
    # a pre-session script that must not carry on past a bad rig.
    return 0 if report.ok else 1


def _measurement_path(rig: Any, rig_name: str, out: str | None = None) -> Path:
    """Where one measurement run is written: under the rig's data root,
    ``<data_root>/measurements/rig-<name>_<stamp>.json``, or in ``out``
    (``--measure-out``) when given.

    ``out`` is for a run that measures a rig with no experiment around it: the
    workspace's Rigs page measures one of this machine's rig configs, keeps
    the report with the config (cli/rig_measurements.py), and a relative
    data root would otherwise land inside the config's own folder.

    A measurement is data — a reading taken on a day, of a machine as it was
    that day — and it is kept with the data: beside the calibration ledger
    (``<data_root>/calibrations/``), under the folder every experiment's
    ``.gitignore`` already keeps out of its repository. It used to go beside
    the rig CONFIG, in ``configs/measurements/``, on the argument that it
    describes the machine rather than a subject; the owner's decision
    (2026-10-14) is that measurements are data and are treated as such, and
    the reports showed up in ``git status`` of every experiment as files
    nobody meant to commit. A gamma fit or a reward calibration is different:
    those are read back as part of the rig, and stay beside its file.

    The name is the rig's, ``rig-<name>``, whether its file is the
    experiment's own or one of alhazen's shared ones, so a shared rig's
    reports need no experiment ``configs/`` folder to land in. Stamped with
    the time, and never overwritten: a rig that has drifted is only visible
    by comparing two of these, so the second one must not replace the first.
    """
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    name = f"rig-{rig_name}_{stamp}.json"
    if out:
        return Path(out).expanduser().resolve() / name
    # Absolute, as the path beside the rig file was: the status file the
    # workspace reads names this path, from wherever the workspace runs.
    return Path(rig.data_root).resolve() / "measurements" / name


def _gamma_beside(ref: Any, root: Any) -> Path | None:
    """The file this rig's measured gamma is kept beside, as `alhazen calibrate
    gamma` settles it (config.rigs.local_rig_file); None for a shared rig with
    no experiment configs/ folder here, which can have no gamma kept."""
    try:
        return local_rig_file(ref, root)
    except ConfigError:
        return None


def _demo_task(args: argparse.Namespace, rig: Any, task: Any, params: Any) -> int:
    """Show the task's stimulus, with no trials and no data."""
    from alhazen.modes.demo import run_demo

    try:
        return run_demo(
            task.demo_views,
            rig=rig,
            # Through the rig's measured gamma, as a session shows it.
            gamma_beside=(getattr(args, "rig", None), getattr(args, "gamma_beside", None)),
            params=params,
            controls=task.demo_controls,
            extent=task.demo_stimulus_extent,
            seed=args.seed if args.seed is not None else 0,
            windowed=args.windowed,
            screenshot_dir=args.screenshots,
            background_color=task.background_color(),
        )
    except NotImplementedError as e:
        # The task declares no views. Its own message names the method to
        # implement, which is more useful than anything this layer could say.
        print(f"CANNOT DEMO: {e}", file=sys.stderr)
        return 2
    except DisplayError as e:
        # The window could not open: PsychoPy missing from this interpreter,
        # a framebuffer that is not the size the rig says, a monitor
        # registration that disagrees with it. Each message names the cause
        # and the fix; a traceback in front of it only buried it.
        print(f"CANNOT DEMO: {e}", file=sys.stderr)
        return 1
    except ConfigError as e:
        print(f"CANNOT DEMO: {e}", file=sys.stderr)
        return 1


def _movie_task(args: argparse.Namespace, rig: Any, task: Any, params: Any) -> int:
    """Write the task's clips to files, with no window and no data."""
    from alhazen.modes.movie import DEFAULT_SHEET_NAME, run_movie
    from alhazen.task.task import Task

    # A task that never implemented the hook is told apart by identity, not by
    # catching NotImplementedError around the whole recording: an experiment's
    # own NotImplementedError, raised from a frames generator halfway into a
    # file, is the experiment's bug and must surface with its traceback — not
    # be misreported as "declares no movie clips" and exit 2.
    if type(task).movie_clips is Task.movie_clips:
        try:
            task.movie_clips(None)
        except NotImplementedError as e:
            # The default hook's own message names the method to implement,
            # which is more useful than anything this layer could say.
            print(f"CANNOT RECORD: {e}", file=sys.stderr)
            return 2

    # `--sheet` with no path means "the default file under --out"; argparse
    # stores that as the empty-string const, resolved here where --out is known.
    sheet = None
    if args.sheet is not None:
        sheet = args.sheet if args.sheet else str(Path(args.out) / DEFAULT_SHEET_NAME)

    try:
        return run_movie(
            task.movie_clips,
            rig=rig,
            params=params,
            out=args.out,
            clip_names=tuple(args.clip),
            sheet=sheet,
            columns=args.columns,
            scale=args.scale,
            seed=args.seed if args.seed is not None else 0,
            background_color=task.background_color(),
        )
    except ConfigError as e:
        print(f"CANNOT RECORD: {e}", file=sys.stderr)
        return 1


# The most a --rig-origin file may hold: a record, not a data file.
MAX_RIG_ORIGIN_BYTES = 256 * 1024


def _read_rig_origin(path: str | None) -> dict[str, Any] | None:
    """The JSON object in a --rig-origin file, or None for none given."""
    if path is None:
        return None
    file = Path(path)
    try:
        if file.stat().st_size > MAX_RIG_ORIGIN_BYTES:
            raise ValueError(f"--rig-origin {path} is larger than 256 KiB")
        data = json.loads(file.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"--rig-origin {path} cannot be read: {exc.strerror or exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"--rig-origin {path} is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"--rig-origin {path} must hold a JSON object")
    return data


def _trial_session(args: argparse.Namespace, rig: Any, task: Any, params: Any, mode: Mode) -> int:
    """run, test and simulate: the three modes that put trials on screen."""
    from alhazen.modes.session import build_mode_session

    # Settled already by _run_session, before the params hook ran; asked
    # again here only so this function stays correct on its own. It is
    # idempotent, so nobody is prompted twice.
    refused = _settle_subject_and_session(args, mode)
    if refused is not None:
        print(refused, file=sys.stderr)
        return 2
    subject, session = args.sub, args.ses

    # The recording site (--site-*), settled before anything is built: what
    # was typed, or this subject's last one when --site-last confirms it. The
    # last site is printed either way and never applied without that flag.
    try:
        site, site_line = settle_site(args, rig.data_root, subject)
    except ValueError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    if site_line is not None:
        print(site_line)
    # A task that draws at the site, and none given: refused here, first,
    # in the words that say how to give one (the builder holds the same rule
    # for a session built in code).
    if site is None and getattr(task, "requires_site", False):
        try:
            require_site(None, task.name)
        except ConfigError as e:
            print(f"CANNOT RUN: {e}", file=sys.stderr)
            return 1
    # Passed to the builder only when given, so a session without a site is
    # built exactly as before.
    site_kwargs: dict[str, Any] = {"site": site} if site is not None else {}

    curriculum = None
    if args.curriculum:
        from alhazen.config.loader import load_model
        from alhazen.training import Curriculum

        # Inside the same handling as every other config file: a misspelled
        # --curriculum path, or a curriculum that does not validate, used to
        # print a traceback where the rig and the params print INVALID.
        try:
            curriculum = load_model(args.curriculum, Curriculum)
        except ConfigError as e:
            print(f"INVALID: {e}", file=sys.stderr)
            return 1

    try:
        built = build_mode_session(
            mode,
            rig=rig,
            task=task,
            subject=subject,
            session=session,
            run=args.run,
            seed=args.seed,
            n_per_condition=args.trials_per_condition,
            windowed=args.windowed,
            curriculum=curriculum,
            live_monitor=args.live_monitor,
            open_live_monitor=False if args.no_live_monitor_browser else None,
            headless=args.headless,
            mouse=args.mouse,
            simulate=args.simulate_choice,
            # run.py's own override (run_experiment's `instructions=`), or
            # None — `alhazen run` never sets it — in which case the session
            # builder shows what the task declares (Task.instructions).
            instructions=getattr(args, "instructions", None),
            # `rig` is the file, as it has always been; which rig that file is
            # — its name, and whether it was the experiment's own or one of
            # alhazen's shared rigs — goes beside it (alhazen.config.rigs).
            sources={
                "rig": str(args.rig),
                "rig_name": args.rig_ref.name,
                "rig_source": args.rig_ref.source,
                "task": str(args.params or "<defaults>"),
            },
            # Where this rig's measured gamma is kept when that is not beside
            # the rig's own file (a shared rig: config.rigs.local_rig_file).
            gamma_beside=getattr(args, "gamma_beside", None),
            # Recorded and checked against the registry, never in a path.
            initials=args.initials,
            # Who runs it, when the command line said (--experimenter):
            # recorded in session.json and session.log. Passed only when
            # given, so a session started without one is built as before.
            **(
                {"experimenter": args.experimenter_record}
                if getattr(args, "experimenter_record", None) is not None
                else {}
            ),
            # The subject's age and sex, when the command line gave them
            # (--age, --sex): recorded in session.json and session.log.
            **(
                {"demographics": args.demographics}
                if getattr(args, "demographics", None) is not None
                else {}
            ),
            # How this session was started, for session.json and the
            # snapshot: set by `main` and `run_experiment` from the argv they
            # parsed. A namespace built some other way has none, and the run
            # records null rather than a guess.
            command=getattr(args, "invocation", None),
            # The training-ladder stage (--stage), resolved by _run_session;
            # passed only when there is one.
            **({"training": args.training} if getattr(args, "training", None) is not None else {}),
            # The recording site, for session.json, the snapshot and the
            # task (setup.site); passed only when given.
            **site_kwargs,
            # Where the rig came from (--rig-origin), for session.json;
            # passed only when given.
            **(
                {"rig_origin": args.rig_origin_record}
                if getattr(args, "rig_origin_record", None) is not None
                else {}
            ),
        )
    except (ConfigError, DataError, DisplayError) as e:
        # DataError: what is already on disk refuses the session — a used run
        # folder, an experiment database from before 2.0's schema. Each names
        # the file and what to do; a traceback would bury that. DisplayError:
        # the session's window could not open — PsychoPy missing from this
        # interpreter, a framebuffer that is not the size the rig says — and
        # its message, too, names the cause and the fix.
        print(f"CANNOT RUN: {e}", file=sys.stderr)
        return 1

    # Printed BEFORE the session starts, and it lists every trial count the
    # mode turned down and the directory the data is going to. A mode that
    # quietly redesigns the experiment would put numbers in the snapshot that
    # are not the numbers that ran, and the snapshot is the record.
    print(built.describe())
    print(_params_line(args, task, params))
    # The task's own name, the one its run folder is named after, not
    # args.task: that is the name the command used — an entry point's for
    # `alhazen run`, a task table's key for run.py — which need not be it.
    print(f"running {task.name}: sub-{subject} ses-{session:03d} run-{built.run:02d}")
    # The seed, drawn by the build when none was given. The experiment
    # workspace (`alhazen dashboard`) reads this line from a launched run's
    # console to show the seed a session drew in its history; that contract
    # is tested on both sides.
    print(_seed_line(built.runner.seed, drawn=args.seed is None))
    # The live monitor's address, on the console like everything else the
    # experimenter needs before trial one. The runner also logs it, but only
    # into the run's session.log — and with --no-live-monitor-browser nothing
    # opens it, so this line is the only place a terminal user sees it. The
    # experiment workspace (`alhazen dashboard`) reads the same line from a
    # launched run's console to embed the page; that contract is tested.
    if built.runner.live_monitor_url is not None:
        print(f"live monitor: {built.runner.live_monitor_url}")
    built.runner.run()
    gave_up = built.runner.ended_without_progress
    if gave_up is not None:
        # Not a success: the launcher (and the dashboard) file the run by
        # this exit status. The trials so far are saved, as after a quit.
        print(f"SESSION STOPPED: {gave_up}", file=sys.stderr)
        print(f"data so far under {built.data_root.resolve()}", file=sys.stderr)
        return 1
    print(f"session complete — data under {built.data_root.resolve()}")
    return 0


def _calibrate(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """The monitor checks: geometry by tape measure, gamma by photometer."""
    from alhazen.cli import calibrate as calibration
    from alhazen.config.loader import load_rig

    if args.calibration is None:
        parser.parse_args(["calibrate", "--help"])
        return 2
    try:
        root = _experiment_root()
        ref = resolve_rig(args.rig, root)
        rig = load_rig(ref.path)
        if args.calibration == "ruler":
            # Draws the bar on a real display and blocks until a key is
            # pressed; on a simulated one there is nothing to hold a tape
            # against, so the report is the whole answer.
            print(calibration.draw_ruler(rig, args.dva, windowed=args.windowed))
            return 0
        # Beside the rig's own file — or, for a shared rig, beside where the
        # experiment's file of that name would be: never inside alhazen's
        # installation, which a reinstall would take the fit away with.
        # Settled before the CSV is read, so a refusal costs nothing.
        beside = local_rig_file(ref, root)
        # One exponent from a grey ramp; one per gun from a CSV whose `gun`
        # column has a ramp of each of r, g and b.
        fit = calibration.fit_measurements(args.measurements)
        written = calibration.write_gamma(beside, fit)
    except (ConfigError, DisplayError) as e:
        # DisplayError: the ruler's window could not open (PsychoPy missing
        # from this interpreter, ...), said with its cause and fix.
        print(f"CANNOT CALIBRATE: {e}", file=sys.stderr)
        return 1
    print(
        f"gamma {calibration.format_fit(fit)} from {fit['n_measurements']} measurements "
        f"(residual {fit['residual_rms']:.4f})"
    )
    print(f"written: {written}")
    return 0


def _monitor(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Tell PsychoPy about this rig's monitor, and say whether it still agrees.

    PsychoPy looks monitors up by name in a database of its own (Monitor
    Center's), which is where a window finds a stored calibration and where
    PsychoPy's own tools write one. A rig config that has never been
    registered is invisible to all of that; a registration that no longer
    matches its config is worse, because the two then describe the same panel
    differently. Hence three commands: write one, list them, compare one.
    """
    from alhazen.config.gamma import exponents, gamma_path, load_gamma
    from alhazen.config.loader import load_rig
    from alhazen.display import monitors as registry

    if args.monitor_command is None:
        parser.parse_args(["monitor", "--help"])
        return 2

    try:
        if args.monitor_command == "list":
            names = registry.registered_names()
            print(f"psychopy monitors on this machine ({registry.monitor_folder()}):")
            if not names:
                print("  none registered yet")
            for name in names:
                print(f"  {registry.lookup(name).summary()}")
            return 0

        root = _experiment_root()
        ref = resolve_rig(args.rig, root)
        rig = load_rig(ref.path)
        if args.monitor_command == "register":
            # The gamma alhazen measured belongs on the monitor too: once it
            # is there, PsychoPy applies it to every window opened against
            # this monitor — including ones opened by other scripts on this
            # machine, which know nothing about alhazen's own gamma file.
            # It is kept where `calibrate gamma` wrote it (local_rig_file).
            try:
                beside: Path | None = local_rig_file(ref, root)
            except ConfigError:
                # A shared rig with no experiment configs/ folder here: no
                # gamma can have been kept for it, which is the same answer
                # as a rig never measured, and is said below with the reason.
                beside = None
            fit = load_gamma(beside) if beside is not None else None
            # One exponent, or one per gun when the fit has the three.
            gamma = exponents(fit) if fit else None
            notes = f"{registry.NOTES_PREFIX} {get_version()} from {ref.path.name}"
            written = registry.register(rig.monitor, gamma=gamma, notes=notes)
            print(f"registered {rig.monitor.name!r} with psychopy")
            print(f"  {registry.lookup(rig.monitor.name).summary()}")
            if gamma is None and beside is not None:
                print(
                    f"  no measured gamma yet — {gamma_path(beside)} does not exist "
                    f"(alhazen calibrate gamma --rig {args.rig} --measurements <csv>)"
                )
            elif gamma is None:
                print(
                    "  no measured gamma — for a shared rig one is kept in an experiment's "
                    "configs/ folder, and there is none here; run this from the "
                    "experiment's folder to register the gamma measured there"
                )
            print(f"  written: {written}")
            if rig.display.backend != "psychopy":
                # Registered anyway (a rig config is often written before the
                # panel is switched on), but said out loud: no session run
                # from THIS config will ever open a psychopy window.
                print(
                    f"  note: this rig's display backend is '{rig.display.backend}', "
                    f"so its own sessions will not use the registration"
                )
            return 0

        # show
        registration = registry.lookup(rig.monitor.name)
        print(
            f"rig config: {rig.monitor.width_px}x{rig.monitor.height_px}, "
            f"{rig.monitor.width_cm:g} cm wide, {rig.monitor.distance_cm:g} cm away "
            f"(monitor name: {rig.monitor.name!r})"
        )
        print(f"psychopy:   {registration.summary()}")
        if not registration.registered:
            print(f"\nregister it with: alhazen monitor register --rig {args.rig}")
            return 1
        if registration.calibrated:
            print(f"            calibrated {registration.calibrated}")
        if registration.path:
            print(f"            {registration.path}")
        drift = registry.differences(rig.monitor, registration)
        if drift:
            print("\nMISMATCH — a session on this rig would refuse to open:")
            for difference in drift:
                print(f"  {difference}")
            print(
                "\nOne of them has been edited since the monitor was registered. Fix the "
                f"rig config if the panel has not changed, then:\n"
                f"  alhazen monitor register --rig {args.rig}"
            )
            return 1
        print("\nOK — the rig config and psychopy agree")
        return 0
    except ConfigError as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1
    except DisplayError as e:
        print(f"CANNOT REGISTER: {e}", file=sys.stderr)
        return 1


def _sim_sorter(args: argparse.Namespace) -> int:
    """Stand in for the real-time spike sorter, so check-rig can be rehearsed.

    The sorted-spike sorter is the one thing a rig check depends on that no
    repository here contains: it is a separate program on a separate machine.
    That makes ``FAIL spikes`` the one line an experimenter meets for the
    first time on the morning it matters. This command removes that excuse —
    run it in one terminal, point a rig config's ``sorted_stream`` address at
    it, and run the real ``alhazen check-rig --pulse`` in another.

    ``--fault`` publishes a named non-conformance instead, so the failures can
    be rehearsed too. Both of check-rig's failure messages, and the difference
    between them, are things worth having seen before.
    """
    from alhazen.testing.sorter import SortedSpikePublisher, SorterSim, describe_fault

    cfg = SorterSim(
        address=args.address,
        n_units=args.units,
        sample_rate_hz=args.sample_rate_hz,
        firing_hz=args.firing_hz,
        heartbeat_period_ms=args.heartbeat_ms,
        seed=args.seed,
        fault=args.fault,
    )
    publisher = SortedSpikePublisher(cfg)
    try:
        address = publisher.bind()
    except AlhazenError as e:
        print(f"CANNOT PUBLISH: {e}", file=sys.stderr)
        return 1

    print(f"simulated sorter publishing on {address}")
    print(
        f"  {cfg.n_units} unit(s) {list(cfg.unit_ids)} @ {cfg.sample_rate_hz:g} Hz, "
        f"{cfg.firing_hz:g} Hz each, seed {cfg.seed}"
    )
    print(f"  fault={cfg.fault}: {describe_fault(cfg.fault)}")
    # Said every time, not buried in the docs: these spikes are Poisson noise
    # with no receptive fields and no stimulus coupling. Somebody will
    # eventually point an analysis at this stream, and they should be told
    # here rather than discover it in a result.
    print("  NOT science: Poisson noise, no receptive fields, no stimulus coupling —")
    print("  it simulates the transport, not the brain. Nothing is written to disk.")
    print("\n  point a rig at it:")
    print("    devices: {spikes: {backend: sorted_stream, address: " + address + "}}")
    print("    alhazen check-rig --rig <yaml> --pulse")
    print("\n  Ctrl-C to stop.")
    try:
        publisher.run(duration_s=args.seconds)
    except KeyboardInterrupt:
        # An expected way to end a process whose job is to run until told to
        # stop; a traceback here would read as a fault and is not one.
        print("\nstopped")
    finally:
        publisher.close()
    return 0


def _with_explicit_flags(args: argparse.Namespace) -> argparse.Namespace:
    """Mark which of --task and --params ``alhazen run`` was given, which a
    training stage needs to know (_settle_training_stage): neither has a
    default on that command, so given means not None."""
    args.task_explicit = getattr(args, "task", None) is not None
    args.params_explicit = getattr(args, "params", None) is not None
    return args


# Looked up by name at call time for `run` and `sim-sorter`, whose handlers
# take other arguments; the rest are the functions themselves.
def _library(args: argparse.Namespace) -> int:
    from alhazen.cli.workspace_library import run

    return run(args)


def _machine(args: argparse.Namespace) -> int:
    from alhazen.cli.machine_agent import run

    return run(args)


def _machine_rig(args: argparse.Namespace) -> int:
    from alhazen.cli.machine_rig_cli import run

    return run(args)


def _stimuli(args: argparse.Namespace) -> int:
    from alhazen.cli.stimuli_cli import run

    return run(args)


def _build(args: argparse.Namespace) -> int:
    from alhazen.cli.build_cli import run

    return run(args)


# Packages that add `alhazen <command>` subcommands register an object (usually a module)
# under the `alhazen.commands` entry point group. It provides add_parser(sub), which adds
# the subparser named like the entry point, and run(args) -> int.
PLUGIN_GROUP = "alhazen.commands"
_PLUGINS: dict[str, Any] = {}


def _plugin_commands() -> dict[str, Any]:
    from importlib.metadata import entry_points

    found: dict[str, Any] = {}
    for point in entry_points(group=PLUGIN_GROUP):
        if point.name in _COMMANDS:
            continue  # a plugin never replaces a built-in command
        try:
            found[point.name] = point.load()
        except Exception as error:  # a broken plugin must not break alhazen itself
            print(
                f"warning: alhazen command {point.name!r} could not load: {error}", file=sys.stderr
            )
    return found


def _add_plugin_parsers(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg,unused-ignore]
    _PLUGINS.clear()
    _PLUGINS.update(_plugin_commands())
    for plugin in _PLUGINS.values():
        plugin.add_parser(sub)


def _plugin(args: argparse.Namespace) -> int:
    return int(_PLUGINS[args.command].run(args))


def _verify_recording(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from alhazen.cli.verify_recording import run_verify_recording

    return run_verify_recording(args, parser)


def _exposure(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Print a subject's exposure ledger, or record one run in it."""
    from alhazen.cli.exposure import run_exposure

    def rig_data_root(name: str) -> Path:
        return Path(load_rig(resolve_rig(name, _experiment_root()).path).data_root)

    try:
        return run_exposure(args, parser, rig_data_root)
    except ConfigError as e:
        print(f"EXPOSURE: {e}", file=sys.stderr)
        return 1


def _rig_test(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Run the rig testing tasks and write their report (cli/rig_test.py)."""
    from alhazen.cli.rig_test import rig_test

    return rig_test(args, parser)


_COMMANDS: dict[str, Handler] = {
    "dashboard": _dashboard,
    "library": lambda args, parser: _library(args),
    "validate": _validate,
    "rigs": _rigs,
    "rig": lambda args, parser: _machine_rig(args),
    "machine": lambda args, parser: _machine(args),
    "stimuli": lambda args, parser: _stimuli(args),
    "build": lambda args, parser: _build(args),
    "preview": _stoppable(_preview),
    "new": _new,
    "run": lambda args, parser: _run_session(_with_explicit_flags(args)),
    "calibrate": _calibrate,
    "monitor": _monitor,
    "report": _report,
    "verify-recording": _verify_recording,
    "figures": _figures,
    "recover": _recover,
    "exposure": _exposure,
    "export": _export,
    "check-rig": _stoppable(_check_rig),
    "rig-test": lambda args, parser: _rig_test(args, parser),
    "sim-sorter": lambda args, parser: _sim_sorter(args),
}


if __name__ == "__main__":
    raise SystemExit(main())
