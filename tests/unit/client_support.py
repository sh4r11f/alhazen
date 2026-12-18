"""Helpers for the tests of what a rig shares with an Experiment Platform: a neutral
experiment and its zip.
"""

from __future__ import annotations

import io
import zipfile

EXPERIMENT = {
    "pyproject.toml": b'[project]\nname = "dots"\nversion = "1.2.0"\n',
    "run.py": b'PARAMETERS = {\n    "main": "configs/task.yaml",\n}\n',
    "configs/task.yaml": b"n_trials: 40\ncoherence: 0.25\n",
    "README.md": b"# Dots\n\nA neutral test experiment: random dots, one choice.\n",
}


def experiment(**changes: bytes) -> dict[str, bytes]:
    files = dict(EXPERIMENT)
    files.update(changes)
    return files


def zip_of(files: dict[str, bytes], top: str = "dots") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path, data in files.items():
            archive.writestr(f"{top}/{path}" if top else path, data)
    return out.getvalue()
