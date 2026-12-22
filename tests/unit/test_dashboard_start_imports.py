"""What `alhazen dashboard` imports before it listens.

On Windows every module is a file read (and, the first time, compiled and
scanned), so a dashboard that imported pandas, pyarrow and paramiko on the
way to binding its port was most of a second slower warm and several seconds
slower cold. None of them is needed to serve the pages.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

import alhazen

HEAVY = ("pandas", "pyarrow", "scipy", "matplotlib", "psychopy", "paramiko", "cryptography")

LOADED = """
import json, sys
from alhazen.cli.main import main
import alhazen.cli.dashboard
try:
    main(["dashboard", "--help"])
except SystemExit:
    pass
print(json.dumps(sorted({name.partition(".")[0] for name in sys.modules})))
"""


def test_the_dashboard_starts_without_the_heavy_libraries():
    done = subprocess.run(
        [sys.executable, "-c", LOADED], capture_output=True, text=True, check=True
    )
    loaded = set(json.loads(done.stdout.splitlines()[-1]))

    assert loaded.isdisjoint(HEAVY), sorted(loaded.intersection(HEAVY))


@pytest.mark.parametrize("name", sorted(alhazen._HOMES))
def test_every_public_name_is_still_there(name):
    assert getattr(alhazen, name) is not None
    assert name in dir(alhazen)


def test_the_public_names_are_the_declared_ones():
    assert set(alhazen._HOMES) <= set(alhazen.__all__)


def test_a_name_that_is_not_public_is_an_attribute_error():
    with pytest.raises(AttributeError, match="no attribute 'nothing_here'"):
        alhazen.nothing_here  # noqa: B018


@pytest.mark.parametrize("name", sorted(alhazen._SUBPACKAGES))
def test_a_subpackage_is_still_reachable_after_a_bare_import(name):
    """``import alhazen; alhazen.task.phases`` worked when the package
    imported everything it exports; a fresh interpreter still finds it."""
    done = subprocess.run(
        [sys.executable, "-c", f"import alhazen; alhazen.{name}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert done.returncode == 0, done.stderr
