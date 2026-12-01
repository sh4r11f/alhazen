"""Run the interleaved-staircase detection example.

    python examples/staircase_detection/run.py     # answer with the left/right arrow keys

This one needs a subject: a staircase only moves on trials that produced a
measurement, so a session nobody answers never advances and never ends —
which is the framework behaving correctly, not a bug to work around. The
experimenter quits with ctrl+c. The headless equivalent is the test suite,
where scripted key presses stand in for the subject.

    python examples/staircase_detection/run.py --auto   # a visible automated demo

``--auto`` answers for the subject, so what it records is not data: it is
written under the rehearsal root, ``<data_root>-rehearsal``, beside the data
root and never inside it.

The staircases' final state is written to the run's ``*_paradigm.csv``.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from task import DetectionParams, DetectionTask

from alhazen import build_session
from alhazen.config.experiment import find_experiment
from alhazen.config.loader import load_model, load_rig
from alhazen.data.paths import rehearsal_root
from alhazen.devices.automated import AutomatedResponse
from alhazen.modes.session import next_run

HERE = Path(__file__).parent


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rig", default="rig-psychopy.yaml", help="rig YAML (in this directory)")
    parser.add_argument("--data-root", default=None, help="override the rig config's data_root")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--auto", action="store_true", help="run a visible automated demo")
    args = parser.parse_args()

    rig_path = HERE / args.rig
    rig = load_rig(rig_path)
    rig = rig.model_copy(update={"data_root": session_data_root(rig.data_root, args)})
    params = load_model(HERE / "task.yaml", DetectionParams)

    runner = build_session(
        rig=rig,
        subject="demo",
        session=1,
        run=_next_run(rig.data_root),
        task=DetectionTask(params),
        response=AutomatedResponse() if args.auto else None,
        seed=args.seed,
        iti=params.iti,
        windowed=True,
        sources={"rig": str(rig_path), "task": str(HERE / "task.yaml")},
        simulated_frame_period_s=0.0,
        instructions=(HERE / "instructions.md").read_text(),
        auto_start=args.auto,
    )
    runner.run()
    print(f"session complete — data under {rig.data_root.resolve()}")


def session_data_root(rig_data_root: Path, args: argparse.Namespace) -> Path:
    """Where this run is written: the rig's data root, or ``--data-root``,
    and for ``--auto`` the rehearsal root beside whichever it is. An
    automated run has no subject, so it must not sit among real sessions."""
    root = Path(args.data_root) if args.data_root is not None else Path(rig_data_root)
    return rehearsal_root(root) if args.auto else root


def _next_run(data_root: Path) -> int:
    """First unused run number, so repeated invocations never trip the
    overwrite refusal. Counted inside the experiment's version folder
    (``data/v<version>/sub-demo/ses-001/``), which is where build_session
    files the run: the version is the one the pyproject.toml above the task
    declares — for an example shipped with alhazen, alhazen's own."""
    version = find_experiment(DetectionTask).version
    return next_run(data_root, "demo", 1, experiment_version=version)


if __name__ == "__main__":
    main()
