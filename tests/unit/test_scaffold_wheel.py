"""The scaffold template ships whole in the wheel, hidden files included.

setuptools package-data globs skip dotfiles, so `_scaffold/template/**/*` alone left
`.gitignore.template` out of the wheel: `alhazen new` from an installed alhazen then wrote
a project without a .gitignore. Editable installs read the source tree and never showed it,
and neither does a build in a working copy whose *.egg-info/SOURCES.txt already lists the
file, so this builds from a clean copy of the sources, as an install from git does.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "src" / "alhazen" / "_scaffold" / "template"


@pytest.mark.slow
def test_a_built_wheel_carries_every_template_file(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy2(ROOT / name, source / name)
    shutil.copytree(
        ROOT / "src",
        source / "src",
        ignore=shutil.ignore_patterns("*.egg-info", "__pycache__"),
    )
    built = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(tmp_path / "dist"),
            str(source),
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert built.returncode == 0, built.stderr[-2000:]
    wheel = next((tmp_path / "dist").glob("alhazen_vision-*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        shipped = set(archive.namelist())
    expected = {
        "alhazen/_scaffold/template/" + path.relative_to(TEMPLATE).as_posix()
        for path in TEMPLATE.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    assert any(Path(name).name.startswith(".") for name in expected)
    assert sorted(expected - shipped) == []
