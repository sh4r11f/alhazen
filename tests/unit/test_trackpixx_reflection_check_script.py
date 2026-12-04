"""scripts/trackpixx_reflection_check.py: what the bench check decides about
the two assumptions the corneal reflection read rests on."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def script():
    path = REPO_ROOT / "scripts" / "trackpixx_reflection_check.py"
    spec = importlib.util.spec_from_file_location("trackpixx_reflection_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PUPIL = (30.0, 28.0)
CENTRE = (400.0, 300.0)
GLINT = (410.0, 310.0)
NONE = (0.0, 0.0)


def sample(pupils=(True, True), glints=(GLINT, GLINT)):
    """One read: which positions hold a pupil, and each position's reflection."""
    size = [v for there in pupils for v in (PUPIL if there else NONE)]
    centre = [v for there in pupils for v in (CENTRE if there else NONE)]
    return (size, centre, [*glints[0], *glints[1]])


def many(**kw):
    return [sample(**kw)] * 20


# A device on which both assumptions hold: covering the eye in position N
# empties position N of both reads; no light, no reflection.
LEFT = many(pupils=(False, True), glints=(NONE, GLINT))
RIGHT = many(pupils=(True, False), glints=(GLINT, NONE))
DARK = many(glints=(NONE, NONE))


class TestThePresenceTests:
    def test_a_reflection_is_absent_at_zero_zero_and_when_not_finite(self, script):
        assert script.centre_present(410.0, 310.0)
        assert not script.centre_present(0.0, 0.0)
        assert not script.centre_present(math.nan, 310.0)
        assert not script.centre_present(410.0, math.inf)
        # One zero coordinate is a place in the image.
        assert script.centre_present(0.0, 310.0)

    def test_the_line_marks_what_is_missing(self, script):
        line = script.describe(*sample(pupils=(True, False), glints=(GLINT, NONE)))
        first, second = line.split("  |  ")
        assert "pupil  30.0" in first and "( 410.0,  310.0)" in first
        assert "pupil    --" in second and "reflection        --" in second


class TestTheVerdict:
    def test_both_hold(self, script):
        result = script.verdict(LEFT, RIGHT, DARK)
        assert (result.order_held, result.found_held) == (True, True)
        assert not any("Report these lines" in line for line in result.lines)

    def test_not_finite_counts_as_no_reflection(self, script):
        nan = (math.nan, math.nan)
        result = script.verdict(
            many(pupils=(False, True), glints=(nan, GLINT)),
            many(pupils=(True, False), glints=(GLINT, nan)),
            many(glints=(nan, nan)),
        )
        assert (result.order_held, result.found_held) == (True, True)

    def test_the_other_order(self, script):
        # The reflection array is the other way round from the pupil's.
        result = script.verdict(
            many(pupils=(False, True), glints=(GLINT, NONE)),
            many(pupils=(True, False), glints=(NONE, GLINT)),
            DARK,
        )
        assert result.order_held is False and result.found_held is True
        assert any("calibration_requires_reflection off" in line for line in result.lines)

    def test_a_device_that_keeps_a_lost_reflections_value(self, script):
        result = script.verdict(many(pupils=(False, True)), many(pupils=(True, False)), many())
        assert result.order_held is None and result.found_held is False
        assert any("holds a lost reflection's last centre" in line for line in result.lines)
        assert any("a reflection is still read" in line for line in result.lines)

    def test_a_cover_that_hid_nothing_decides_nothing(self, script):
        result = script.verdict(many(), many(), DARK)
        assert result.order_held is None and result.found_held is None
        assert sum("did not hide one eye" in line for line in result.lines) == 2

    def test_one_condition_against_is_enough(self, script):
        result = script.verdict(LEFT, many(pupils=(True, False), glints=(NONE, GLINT)), DARK)
        assert result.order_held is False

    def test_a_block_that_did_not_take_fails_the_found_test(self, script):
        result = script.verdict(LEFT, RIGHT, many())
        assert result.order_held is True and result.found_held is False

    def test_a_flickering_block_is_not_decided(self, script):
        half = many(glints=(NONE, NONE))[:10] + many()[:10]
        result = script.verdict(LEFT, RIGHT, half)
        assert result.order_held is True and result.found_held is None

    def test_the_last_lines_name_both_assumptions(self, script):
        lines = script.verdict(LEFT, RIGHT, DARK).lines
        assert lines[-2].endswith("HELD") and "assumption 1, the order" in lines[-2]
        assert lines[-1].endswith("HELD") and "assumption 2, the found test" in lines[-1]


class TestTheGuidedRun:
    def test_it_asks_three_things_samples_each_and_writes_nothing(self, script):
        conditions = iter([LEFT[0], RIGHT[0], DARK[0]])
        current = {}
        asked, said = [], []

        def ask(prompt):
            asked.append(prompt)
            current["sample"] = next(conditions)

        result = script.guided(
            lambda: current["sample"],
            ask=ask,
            say=said.append,
            seconds=0.2,
            every=0.05,
            sleep=lambda s: None,
        )
        assert len(asked) == 3
        assert "LEFT" in asked[0] and "RIGHT" in asked[1] and "illuminator" in asked[2]
        assert said.count("  read 4 samples") == 3
        assert (result.order_held, result.found_held) == (True, True)

    def test_the_script_calls_nothing_that_writes_to_the_device(self, script):
        source = Path(script.__file__).read_text(encoding="utf-8")
        for call in ("TPxSet", "DPxWriteRegCache", "TPxClear", "Calibration(", "DPxSet"):
            assert call not in source, call
