"""``alhazen rig-test``: run the rig testing tasks and write one report.

    alhazen rig-test --rig lab --all                       # bench: the autopilot as the eye
    alhazen rig-test --rig lab --test rt1 --test rt3 --recording D:/sglx/rt_g0
    alhazen rig-test --rig lab --test rt6 --tester         # a person at the screen
    alhazen rig-test --rig lab --test rt1 --analyze RUN_DIR --recording REC_DIR

Each test is an alhazen task (alhazen.rigtests.tasks) started the way ``alhazen
run`` starts any task, in test mode, so its data goes to the rig's rehearsal
root and never among subjects. On the bench the eye tracker is stood in for by
the autopilot; every other device is the rig's own. Afterwards each run is
read back (alhazen.rigtests.analysis) and one report is written beside the
rig's measurements: ``<data_root>/rig-tests/rig-<name>_<time>.json`` and a
``.txt`` to read. docs/rig-tests.md says what each test claims.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

TITLES = {
    "rt1": "Display and timing",
    "rt2": "Eye tracker",
    "rt3": "Reward",
    "rt4": "Event lines",
    "rt5": "Recording",
    "rt6": "Dress rehearsal",
}
GAZE_TESTS = ("rt2", "rt6")


def register_rig_test(sub: Any, rig_help: str) -> None:
    p = sub.add_parser("rig-test", help="run the rig testing tasks (RT1-RT6) and write a report")
    p.add_argument("--rig", required=True, help=rig_help)
    p.add_argument(
        "--test",
        action="append",
        default=[],
        choices=list(TITLES),
        help="a test to run (repeatable): " + ", ".join(f"{k} {v}" for k, v in TITLES.items()),
    )
    p.add_argument("--all", action="store_true", help="run all six, in order")
    who = p.add_mutually_exclusive_group()
    who.add_argument(
        "--bench",
        action="store_true",
        default=True,
        help="no subject: the autopilot stands in for the eye (the default)",
    )
    who.add_argument(
        "--tester",
        action="store_true",
        help="a person at the screen: the rig's own eye tracker, calibrated first",
    )
    p.add_argument(
        "--recording",
        default=None,
        metavar="DIR",
        help="the SpikeGLX run folder recorded during the test (one test at a time); "
        "without it the run's recording pointer is used when it names a folder",
    )
    p.add_argument(
        "--diode-channel",
        type=int,
        default=None,
        metavar="N",
        help="the NI analog channel the photodiode is on, when known (RT1 finds it)",
    )
    p.add_argument(
        "--sync-bit",
        action="append",
        default=[],
        metavar="EVENT=BIT",
        help="the NI digital bit an event's line is wired to, over the run's own map",
    )
    p.add_argument(
        "--reward-train",
        default=None,
        metavar="N,WIDTH_MS,GAP_MS",
        help="the train RT3 and RT6 pay, e.g. 2,100,300 (default 2,100,300)",
    )
    p.add_argument("--sub", default="rigtest", help="the subject id runs are filed under")
    p.add_argument(
        "--out",
        default=None,
        metavar="DIR",
        help="where the report goes (default <data_root>/rig-tests)",
    )
    p.add_argument(
        "--analyze",
        default=None,
        metavar="RUN_DIR",
        help="read an existing run of one --test instead of running it",
    )
    p.add_argument(
        "--simulate-all",
        action="store_true",
        help="stand in for every device and open no window (CI; proves the "
        "tests run, nothing about the rig)",
    )


def parse_train(text: str | None) -> Any:
    from alhazen.config.models import RewardPulses

    if not text:
        return None
    parts = [int(x) for x in text.split(",")]
    if len(parts) != 3:
        raise ValueError("--reward-train takes N,WIDTH_MS,GAP_MS, e.g. 2,100,300")
    return RewardPulses(n_pulses=parts[0], pulse_ms=parts[1], inter_pulse_ms=parts[2])


def _params_file(test: str, train: Any, out: Path) -> Path | None:
    """A params file carrying the reward train, for the tests that pay."""
    if train is None or test not in ("rt3", "rt6"):
        return None
    import yaml

    out.mkdir(parents=True, exist_ok=True)
    path = out / f"params-{test}.yaml"
    path.write_text(
        yaml.safe_dump({"train": train.model_dump(exclude_none=True)}), encoding="utf-8"
    )
    return path


def _newest_run(roots: list[Path], task_name: str, since: float) -> Path | None:
    found = []
    for root in roots:
        if not root.is_dir():
            continue
        for d in root.glob(f"**/run-*_task-{task_name}"):
            marker = d / "session.json"
            if marker.exists() and marker.stat().st_mtime >= since - 1.0:
                found.append((marker.stat().st_mtime, d))
    return max(found)[1] if found else None


def run_one(
    test: str, rig_path: Path, rig: Any, args: argparse.Namespace, out: Path
) -> tuple[int, Path | None]:
    """Start one test as ``alhazen run`` would, and find the run it wrote."""
    from alhazen.cli.modes import run_experiment
    from alhazen.data.paths import rehearsal_root
    from alhazen.rigtests.tasks import TASKS, for_rig

    task_class = for_rig(TASKS[test], rig)
    argv = [
        "--task",
        task_class.name,
        "--rig",
        str(rig_path),
        "--sub",
        args.sub,
        "--ses",
        "1",
        "--no-live-monitor-browser",
    ]
    if args.simulate_all:
        argv += ["--mode", "simulate", "--headless", "--no-live-monitor"]
    else:
        argv += ["--mode", "test"]
        has_tracker = getattr(getattr(rig, "devices", None), "eyetracker", None) is not None
        if has_tracker and (not args.tester or test not in GAZE_TESTS):
            argv += ["--simulate", "tracker", "--gaze", "autopilot"]
    params = _params_file(test, parse_train(args.reward_train), out / "params")
    if params is not None:
        argv += ["--params", str(params)]
    started = time.time()
    print(f"\n== {test.upper()} {TITLES[test]}: alhazen run " + " ".join(argv))
    code = run_experiment(task_class=task_class, default_rig=rig_path, argv=argv)
    data_root = Path(rig.data_root)
    run_dir = _newest_run([rehearsal_root(data_root), data_root], task_class.name, started)
    return code, run_dir


def rig_test(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from alhazen.cli.main import _experiment_root
    from alhazen.config.loader import load_rig
    from alhazen.config.rigs import resolve_rig
    from alhazen.errors import ConfigError
    from alhazen.rigtests.analysis import analyze
    from alhazen.rigtests.report import RigTestReport, TestResult, utc_now
    from alhazen.version import get_version

    tests = list(TITLES) if args.all else list(dict.fromkeys(args.test))
    if not tests:
        parser.error("name a test with --test rtN (repeatable), or --all")
    if args.analyze and len(tests) != 1:
        parser.error("--analyze reads one run: give exactly one --test")
    if args.recording and len(tests) != 1:
        parser.error("--recording is one SpikeGLX run: give exactly one --test with it")
    bits: dict[str, int] = {}
    for item in args.sync_bit:
        name, _, bit = item.partition("=")
        if not name or not bit.strip().isdigit():
            parser.error(f"--sync-bit takes EVENT=BIT, got {item!r}")
        bits[name.strip()] = int(bit)
    try:
        parse_train(args.reward_train)
        ref = resolve_rig(args.rig, _experiment_root())
        rig = load_rig(ref.path)
    except (ConfigError, ValueError) as e:
        print(f"INVALID: {e}", file=sys.stderr)
        return 1
    rig_name = Path(ref.path).stem.removeprefix("rig-")
    out = Path(args.out) if args.out else Path(rig.data_root) / "rig-tests"
    report = RigTestReport(
        rig=str(ref.path), rig_name=rig_name, alhazen=get_version(), started_utc=utc_now()
    )
    bench = not args.tester
    for test in tests:
        from alhazen.rigtests.tasks import TASKS

        code: int | None
        run_dir: Path | None
        if args.analyze:
            code, run_dir = None, Path(args.analyze)
        else:
            try:
                code, run_dir = run_one(test, Path(ref.path), rig, args, out)
            except KeyboardInterrupt:
                print("stopped", file=sys.stderr)
                break
        result = TestResult(
            test=test,
            task=TASKS[test].name,
            title=TITLES[test],
            run_dir=str(run_dir) if run_dir else None,
            exit_code=code,
            bench=bench,
            recording=args.recording,
        )
        if run_dir is None:
            from alhazen.rigtests.report import ERROR, Check

            result.checks.append(
                Check(
                    "session",
                    "Session",
                    ERROR,
                    f"the run did not start (exit {code}); see the lines above",
                )
            )
        else:
            result.checks = analyze(test, run_dir, args.recording, args.diode_channel, bits)
        report.results.append(result)
        print(f"{test.upper()}: {result.state}")
    report.finished_utc = utc_now()
    path = report.save(out)
    print()
    print(report.render())
    print(f"\nwritten: {path}")
    return 0 if report.ok else 1
