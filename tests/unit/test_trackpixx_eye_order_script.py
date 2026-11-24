"""scripts/trackpixx_eye_order.py: the line the cover-one-eye rig test reads."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = REPO_ROOT / "scripts" / "trackpixx_eye_order.py"
    spec = importlib.util.spec_from_file_location("trackpixx_eye_order", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load()
NAN = float("nan")


def test_both_eyes_are_named_in_every_array():
    line = script.describe(
        [10.0, 5.0, 12.0, 6.0],
        [1.5, -0.5, 1.4, -0.4],
        [3.0, 2.0, 3.0, 2.0],
        [400.0, 250.0, 800.0, 250.0],
    )
    assert line == (
        "gaze 1st: eye 2nd: eye  |  raw 1st: eye 2nd: eye  |  pupil 1st: eye 2nd: eye"
        "  |  centre x 1st:   400.0 2nd:   800.0"
    )


def test_a_covered_eye_reads_as_missing_where_its_values_are():
    # The first pair lost in the gaze report (the sentinel), unmeasured in the
    # raw vectors (zeros), and the second pair without a pupil.
    line = script.describe(
        [9000.0, 9000.0, 12.0, 6.0], [0.0, 0.0, 1.4, -0.4], [3.0, 2.0, 0.0, 0.0], None
    )
    assert line == "gaze 1st: --  2nd: eye  |  raw 1st: --  2nd: eye  |  pupil 1st: eye 2nd: -- "


def test_an_uncalibrated_device_has_no_gaze_and_still_has_raw_vectors():
    line = script.describe([NAN, NAN, NAN, NAN], [1.5, -0.5, 1.4, -0.4], [3.0, 2.0, 3.0, 2.0], None)
    assert line.startswith("gaze 1st: --  2nd: --   |  raw 1st: eye 2nd: eye")


def test_a_missing_pupil_centre_is_marked_too():
    line = script.describe(
        [10.0, 5.0, 12.0, 6.0],
        [1.5, -0.5, 1.4, -0.4],
        [0.0, 0.0, 3.0, 2.0],
        [0.0, 0.0, 800.0, 250.0],
    )
    assert line.endswith("centre x 1st:      -- 2nd:   800.0")
