"""CLI subcommand: ``alhazen verify-recording``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from alhazen.analysis.verify_recording import (
    DEFAULT_MIN_WIDTH_SAMPLES,
    VerificationLimits,
    load_limits,
    verify_recording,
    verify_sync_bench,
)
from alhazen.errors import AlhazenError


def register_verify_recording(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser(
        "verify-recording",
        help="verify a session (or sync bench) against a SpikeGLX recording",
    )
    p.add_argument(
        "run_dir",
        help="path to an alhazen session run directory (or sync_bench_expected.json with --bench)",
    )
    p.add_argument(
        "spikeglx_run_dir",
        help="path to the SpikeGLX run directory holding *.nidq.bin (and optional *_imec*/)",
    )
    p.add_argument(
        "--bench",
        action="store_true",
        help="verify a sync_bench_expected.json file instead of a session run directory",
    )
    p.add_argument(
        "--limits",
        default=None,
        metavar="FILE",
        help="YAML or JSON file specifying explicit acceptance limits",
    )
    p.add_argument("--max-residual-rms-ms", type=float, default=None)
    p.add_argument("--max-residual-max-ms", type=float, default=None)
    p.add_argument("--max-drift-ppm", type=float, default=None)
    p.add_argument("--max-latency-p95-ms", type=float, default=None)
    p.add_argument("--max-latency-max-ms", type=float, default=None)
    p.add_argument("--max-stream-residual-rms-ms", type=float, default=None)
    p.add_argument("--max-stream-residual-max-ms", type=float, default=None)
    p.add_argument("--max-stream-drift-ppm", type=float, default=None)
    p.add_argument(
        "--min-width",
        type=int,
        default=DEFAULT_MIN_WIDTH_SAMPLES,
        help="minimum NI pulse width in samples (default: %(default)s)",
    )
    p.add_argument(
        "--tolerance-ms",
        type=float,
        default=100.0,
        help="matching tolerance in milliseconds (default: %(default)s)",
    )
    p.add_argument(
        "--sync-bit",
        action="append",
        default=[],
        metavar="EVENT=BIT",
        help="override recorded NI bit for an event (repeatable)",
    )
    p.add_argument(
        "--out-dir",
        default=None,
        metavar="DIR",
        help="directory where report.json and report.md are written (default: run_dir)",
    )
    p.add_argument(
        "--no-verify-manifest",
        action="store_true",
        help="skip manifest hash verification when loading run_dir",
    )


def _resolve_limits(args: argparse.Namespace) -> VerificationLimits | None:
    base = load_limits(args.limits).to_dict() if args.limits else {}
    flag_map = {
        "max_residual_rms_ms": args.max_residual_rms_ms,
        "max_residual_max_ms": args.max_residual_max_ms,
        "max_drift_ppm": args.max_drift_ppm,
        "max_latency_p95_ms": args.max_latency_p95_ms,
        "max_latency_max_ms": args.max_latency_max_ms,
        "max_stream_residual_rms_ms": args.max_stream_residual_rms_ms,
        "max_stream_residual_max_ms": args.max_stream_residual_max_ms,
        "max_stream_drift_ppm": args.max_stream_drift_ppm,
    }
    for key, val in flag_map.items():
        if val is not None:
            base[key] = val
    if not any(v is not None for v in base.values()):
        return None
    return VerificationLimits(**base)


def run_verify_recording(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    sync_bits: dict[str, int] = {}
    for item in args.sync_bit:
        name, _, bit = item.partition("=")
        if not name or not bit.strip().isdigit():
            parser.error(f"--sync-bit takes EVENT=BIT, got {item!r}")
        sync_bits[name.strip()] = int(bit)

    try:
        limits = _resolve_limits(args)
        if args.bench:
            bench_report = verify_sync_bench(
                args.run_dir,
                args.spikeglx_run_dir,
                min_width_samples=args.min_width,
                limits=limits,
            )
            out_dir = Path(args.out_dir) if args.out_dir else Path(args.run_dir).parent
            json_path, md_path = bench_report.save(out_dir)
            print(bench_report.render_markdown())
            print(f"written: {json_path}")
            print(f"written: {md_path}")
            return 0 if bench_report.ok else 1

        report = verify_recording(
            args.run_dir,
            args.spikeglx_run_dir,
            sync_bits=sync_bits or None,
            min_width_samples=args.min_width,
            tolerance_s=args.tolerance_ms / 1000.0,
            limits=limits,
            verify_manifest=not args.no_verify_manifest,
        )
    except AlhazenError as err:
        print(f"CANNOT VERIFY RECORDING: {err}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir) if args.out_dir else Path(args.run_dir)
    json_path, md_path = report.save(out_dir)
    print(report.render_markdown())
    print(f"written: {json_path}")
    print(f"written: {md_path}")
    return 0 if report.ok else 1
