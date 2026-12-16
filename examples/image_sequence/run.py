"""Run the image-sequence example in any mode.

    python examples/image_sequence/run.py --task image-sequence --mode simulate --headless
    python examples/image_sequence/run.py --task image-sequence --mode movie --out movies
    python examples/image_sequence/run.py --task image-sequence --mode demo --rig rig-psychopy.yaml

``simulate`` runs the whole session with an automated subject and writes a
run folder; ``movie`` writes the trial's frames to a file (the ``movie``
extra); ``demo`` pages through the pictures on a real window.
"""

from __future__ import annotations

import sys
from pathlib import Path

from task import ImageSequenceTask

from alhazen.cli.modes import run_experiment

HERE = Path(__file__).parent

if __name__ == "__main__":
    raise SystemExit(
        run_experiment(
            task_class=ImageSequenceTask,
            default_rig=HERE / "rig-sim.yaml",
            argv=sys.argv[1:],
        )
    )
