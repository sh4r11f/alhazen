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


# --- the guided cover test -------------------------------------------------
# Arrays as the device hands them back. EYE in a position, GONE where a cover
# emptied it; the raw vectors keep an eye in both positions throughout, as
# they did in the rig measurement of 3 December 2026.
GAZE_BOTH = [10.0, 5.0, 12.0, 6.0]
GAZE_1ST = [10.0, 5.0, 9000.0, 9000.0]
GAZE_2ND = [9000.0, 9000.0, 12.0, 6.0]
GAZE_NONE = [NAN, NAN, NAN, NAN]
RAW_BOTH = [1.5, -0.5, 1.4, -0.4]
PUPIL_1ST = [3.0, 2.0, 0.0, 0.0]
PUPIL_2ND = [0.0, 0.0, 3.0, 2.0]
PUPIL_BOTH = [3.0, 2.0, 3.0, 2.0]
CENTRE_1ST = [300.0, 250.0, 0.0, 0.0]
CENTRE_2ND = [0.0, 0.0, 1000.0, 250.0]


def _n(gaze, pupil, centre, raw=RAW_BOTH, n=20):
    return [(gaze, raw, pupil, centre)] * n


class TestTheVerdict:
    def test_a_camera_facing_the_subject_as_measured_on_the_rig(self):
        # Left eye covered: only the right eye is open, which the gaze report
        # holds in its 2nd pair and the pupil arrays in their 1st position.
        result = script.verdict(
            _n(GAZE_2ND, PUPIL_1ST, CENTRE_1ST), _n(GAZE_1ST, PUPIL_2ND, CENTRE_2ND)
        )
        assert result.camera_left_is == "subject_right"
        assert result.decided_by == ("gaze",)
        assert "    camera_left_is: subject_right" in result.lines
        assert any("decided from the gaze report" in line for line in result.lines)

    def test_a_camera_that_sees_a_mirror_image(self):
        result = script.verdict(
            _n(GAZE_1ST, PUPIL_2ND, CENTRE_2ND), _n(GAZE_2ND, PUPIL_1ST, CENTRE_1ST)
        )
        assert result.camera_left_is == "subject_left"
        assert "    camera_left_is: subject_left" in result.lines

    def test_without_a_calibration_the_pupil_arrays_decide(self):
        result = script.verdict(
            _n(GAZE_NONE, PUPIL_1ST, CENTRE_1ST), _n(GAZE_NONE, PUPIL_2ND, CENTRE_2ND)
        )
        assert result.camera_left_is == "subject_right"
        assert result.decided_by == ("pupil", "centre")
        assert any("pupil sizes and centres" in line for line in result.lines)

    def test_a_centre_the_device_keeps_for_a_covered_eye_leaves_it_to_the_sizes(self):
        kept = [300.0, 250.0, 1000.0, 250.0]
        result = script.verdict(_n(GAZE_NONE, PUPIL_1ST, kept), _n(GAZE_NONE, PUPIL_2ND, kept))
        assert result.camera_left_is == "subject_right"
        assert result.decided_by == ("pupil",)

    def test_a_pypixxlib_without_the_centre_call_still_decides(self):
        result = script.verdict(_n(GAZE_NONE, PUPIL_1ST, None), _n(GAZE_NONE, PUPIL_2ND, None))
        assert result.camera_left_is == "subject_right"

    def test_arrays_that_disagree_give_no_verdict_and_say_so(self):
        # The gaze report says a facing camera, the pupil arrays a mirror.
        result = script.verdict(
            _n(GAZE_2ND, PUPIL_2ND, CENTRE_2ND), _n(GAZE_1ST, PUPIL_1ST, CENTRE_1ST)
        )
        assert result.camera_left_is is None
        assert any("disagree" in line for line in result.lines)
        assert not any(line.strip().startswith("camera_left_is:") for line in result.lines)

    def test_pupil_sizes_and_centres_that_disagree_give_no_verdict(self):
        result = script.verdict(
            _n(GAZE_NONE, PUPIL_1ST, CENTRE_2ND), _n(GAZE_NONE, PUPIL_2ND, CENTRE_1ST)
        )
        assert result.camera_left_is is None
        assert any("disagree" in line for line in result.lines)

    def test_covering_that_changed_nothing_gives_no_verdict_and_says_so(self):
        both = _n(GAZE_BOTH, PUPIL_BOTH, [300.0, 250.0, 1000.0, 250.0])
        result = script.verdict(both, both)
        assert result.camera_left_is is None
        assert any("changed nothing" in line for line in result.lines)

    def test_the_same_eye_gone_both_times_is_not_an_answer(self):
        same = _n(GAZE_2ND, PUPIL_1ST, CENTRE_1ST)
        assert script.verdict(same, same).camera_left_is is None

    def test_the_raw_vectors_are_ignored(self):
        # Raw vectors that drop the "wrong" position, or none, change nothing.
        for raw_left, raw_right in (
            (RAW_BOTH, RAW_BOTH),
            ([1.5, -0.5, 0.0, 0.0], [0.0, 0.0, 1.4, -0.4]),
            ([0.0, 0.0, 1.4, -0.4], [1.5, -0.5, 0.0, 0.0]),
        ):
            result = script.verdict(
                _n(GAZE_2ND, PUPIL_1ST, CENTRE_1ST, raw=raw_left),
                _n(GAZE_1ST, PUPIL_2ND, CENTRE_2ND, raw=raw_right),
            )
            assert result.camera_left_is == "subject_right"
        # And raw vectors alone decide nothing.
        only_raw = script.verdict(
            _n(GAZE_NONE, [0.0] * 4, None, raw=[0.0, 0.0, 1.4, -0.4]),
            _n(GAZE_NONE, [0.0] * 4, None, raw=[1.5, -0.5, 0.0, 0.0]),
        )
        assert only_raw.camera_left_is is None

    def test_a_few_stray_samples_do_not_change_the_answer(self):
        left = _n(GAZE_2ND, PUPIL_1ST, CENTRE_1ST, n=18) + _n(GAZE_BOTH, PUPIL_BOTH, None, n=2)
        right = _n(GAZE_1ST, PUPIL_2ND, CENTRE_2ND, n=18) + _n(GAZE_NONE, [0.0] * 4, None, n=2)
        assert script.verdict(left, right).camera_left_is == "subject_right"

    def test_no_samples_is_no_verdict(self):
        assert script.verdict([], []).camera_left_is is None


class TestTheGuidedRun:
    def test_it_asks_for_the_left_eye_then_the_right_and_prints_the_rig_line(self):
        asked: list[str] = []
        said: list[str] = []
        reads = iter(
            _n(GAZE_2ND, PUPIL_1ST, CENTRE_1ST, n=4) + _n(GAZE_1ST, PUPIL_2ND, CENTRE_2ND, n=4)
        )
        result = script.guided(
            lambda: next(reads),
            ask=asked.append,
            say=said.append,
            seconds=0.2,
            every=0.05,
            sleep=lambda _s: None,
        )
        assert ["LEFT" in asked[0], "RIGHT" in asked[1], len(asked)] == [True, True, 2]
        assert result.camera_left_is == "subject_right"
        assert "    camera_left_is: subject_right" in said

    def test_the_docstring_says_the_raw_vectors_did_not_drop(self):
        assert "never decides from the raw eye vectors" in " ".join(script.__doc__.split())
        assert "goes ``--``: that array is LEFT eye first" not in script.__doc__
