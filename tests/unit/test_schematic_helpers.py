"""Schematic helpers: ready-made parts of a Trial-view picture, in dva.

Design: task/schematic_helpers.py. Each helper returns shapes from the task's
own parameters, checks its arguments by name, keeps to a point budget, and
marks what it cannot draw exactly as approximate.
"""

from __future__ import annotations

import json
import math

import pytest

from alhazen.display.schematic import (
    MAX_TEXT,
    Circle,
    Dots,
    Label,
    Line,
    Polygon,
    Rect,
    Text,
    check_shapes,
)
from alhazen.task.schematic_helpers import (
    HELPER_MAX_POINTS,
    annulus,
    arrow,
    corner_marks,
    dot_sample,
    fixation_mark,
    grating_bars,
    letter_grid,
    probe_boxes,
)


def _close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


def _winding(point, polygon):
    """Winding number of a closed polygon round ``point`` (nonzero rule)."""
    x, y = point
    total = 0.0
    for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1], strict=True):
        a0 = math.atan2(y0 - y, x0 - x)
        a1 = math.atan2(y1 - y, x1 - x)
        d = a1 - a0
        while d > math.pi:
            d -= 2 * math.pi
        while d < -math.pi:
            d += 2 * math.pi
        total += d
    return round(total / (2 * math.pi))


EVERY_HELPER = [
    lambda **kw: fixation_mark(size_dva=0.2, style="cross_dot", **kw),
    lambda **kw: arrow((0, 0), (2, 0), **kw),
    lambda **kw: corner_marks((0, 0), 10, 0.8, **kw),
    lambda **kw: grating_bars(cycles_per_degree=1, size=10, **kw),
    lambda **kw: annulus((0, 0), 4, 8.4, cycles=8, **kw),
    lambda **kw: letter_grid(["AB", "CD"], height_dva=1, spacing_dva=1.5, **kw),
    lambda **kw: dot_sample(50, dot_radius_dva=0.05, seed=3, radius=5, **kw),
    lambda **kw: probe_boxes([(0, 0), (5, 5)], 2, **kw),
]


class TestCommon:
    @pytest.mark.parametrize("helper", EVERY_HELPER)
    def test_every_helper_returns_checked_shapes_in_plain_json(self, helper):
        shapes = helper(phase=["cue", "target"])
        assert isinstance(shapes, tuple) and shapes
        assert check_shapes(shapes) == shapes
        for shape in shapes:
            # A list of frame names reaches every shape as a tuple.
            assert shape.phases() == ("cue", "target")
        json.dumps([s.payload() for s in shapes], allow_nan=False)

    @pytest.mark.parametrize("helper", EVERY_HELPER)
    def test_color_reaches_the_shapes_and_a_bad_one_is_refused(self, helper):
        shapes = helper(color="#16A34A")
        assert {s.color for s in shapes if not isinstance(s, Label)} == {"#16a34a"}
        with pytest.raises(ValueError, match="'#rrggbb'"):
            helper(color="green")

    @pytest.mark.parametrize("helper", EVERY_HELPER)
    def test_a_bad_phase_or_role_is_refused(self, helper):
        with pytest.raises(ValueError, match="phase"):
            helper(phase=["cue", "cue"])
        with pytest.raises(ValueError, match="role must be one of"):
            helper(role="target")


class TestFixationMark:
    def test_styles(self):
        (dot,) = fixation_mark((1, 2), size_dva=0.3)
        assert isinstance(dot, Circle) and dot.center == (1.0, 2.0) and dot.radius == 0.15
        assert dot.name == "fixation"
        h, v = fixation_mark(size_dva=0.4, style="cross")
        assert (h.start, h.end, v.start, v.end) == ((-0.2, 0), (0.2, 0), (0, -0.2), (0, 0.2))
        (square,) = fixation_mark(size_dva=0.1, style="square")
        assert isinstance(square, Rect) and square.size == (0.1, 0.1)
        cross_dot = fixation_mark(size_dva=0.5, style="cross_dot")
        assert [type(s) for s in cross_dot] == [Line, Line, Circle]
        assert cross_dot[2].radius == pytest.approx(0.05)

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"size_dva": 0}, "fixation_mark size_dva must be greater than 0"),
            ({"size_dva": 0.2, "style": "ring"}, "fixation_mark style must be one of"),
            ({"size_dva": 0.2, "at": (0, math.nan)}, "fixation_mark at y must be finite"),
        ],
    )
    def test_refusals(self, kwargs, message):
        with pytest.raises(ValueError, match=message):
            fixation_mark(**kwargs)


class TestArrow:
    def test_the_tip_is_at_end_and_the_head_a_third_by_default(self):
        shaft, head = arrow((0, 0), (3, 0))
        assert isinstance(shaft, Line) and isinstance(head, Polygon)
        assert head.points[0] == (3.0, 0.0)
        assert shaft.start == (0.0, 0.0) and _close(shaft.end, (2.0, 0.0))
        # Head width 0.8 of its length, symmetric about the shaft.
        assert _close(head.points[1], (2.0, 0.4)) and _close(head.points[2], (2.0, -0.4))
        assert shaft.role == head.role == "annotation"

    def test_any_direction_and_a_cue_on_the_screen(self):
        shaft, head = arrow(
            (0, 0),
            (0, -2),
            head_length_dva=0.5,
            head_width_dva=0.4,
            role="stimulus",
            name="cue (down)",
        )
        assert head.points[0] == (0.0, -2.0) and _close(shaft.end, (0.0, -1.5))
        assert _close(head.points[1], (0.2, -1.5)) and _close(head.points[2], (-0.2, -1.5))
        assert head.role == "stimulus" and head.name == "cue (down)"

    def test_a_head_as_long_as_the_arrow_is_all_head(self):
        (head,) = arrow((0, 0), (1, 0), head_length_dva=1)
        assert isinstance(head, Polygon)

    @pytest.mark.parametrize(
        ("args", "kwargs", "message"),
        [
            (((1, 1), (1, 1)), {}, "arrow start and end must differ"),
            (((0, 0), (1, 0)), {"head_length_dva": 2}, "at most the arrow's length"),
            (((0, 0), (1, 0)), {"head_width_dva": -1}, "head_width_dva must be greater than 0"),
            (((0, 0), (1,)), {}, r"arrow end must be an \(x, y\) pair"),
        ],
    )
    def test_refusals(self, args, kwargs, message):
        with pytest.raises(ValueError, match=message):
            arrow(*args, **kwargs)


class TestCornerMarks:
    def test_eight_strokes_at_the_offset_corners_running_back_along_the_edges(self):
        marks = corner_marks((0, 0), 10, 0.8, offset_dva=0.3)
        assert len(marks) == 8 and all(isinstance(m, Line) for m in marks)
        corners = {m.start for m in marks}
        assert corners == {(-5.3, -5.3), (-5.3, 5.3), (5.3, -5.3), (5.3, 5.3)}
        for m in marks:
            assert math.dist(m.start, m.end) == pytest.approx(0.8)
            # Each arm points inward along an edge.
            assert math.hypot(*m.end) < math.hypot(*m.start)

    def test_a_rectangle_turned_about_its_centre(self):
        marks = corner_marks((1, 1), (4, 2), 0.5, angle_deg=90)
        starts = {(round(m.start[0], 9), round(m.start[1], 9)) for m in marks}
        assert starts == {(0.0, -1.0), (2.0, -1.0), (0.0, 3.0), (2.0, 3.0)}

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"length_dva": 0}, "corner_marks length_dva must be greater than 0"),
            ({"offset_dva": -0.1}, "corner_marks offset_dva must be 0 or more"),
            ({"size": (4, 0)}, "corner_marks size height must be greater than 0"),
        ],
    )
    def test_refusals(self, kwargs, message):
        args = {"center": (0, 0), "size": 10, "length_dva": 0.8} | kwargs
        with pytest.raises(ValueError, match=message):
            corner_marks(**args)


class TestGratingBars:
    def test_true_period_vertical_bars_at_ori_0_cut_to_the_field(self):
        bars = grating_bars(cycles_per_degree=2.0, size=(4, 3))
        xs = sorted(b.start[0] for b in bars)
        assert all(b.approximate and b.role == "stimulus" for b in bars)
        # Phase 0: a light-bar centre through the centre; 0.5 dva apart.
        assert xs == pytest.approx([-2.0, -1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0])
        for b in bars:
            assert b.start[0] == pytest.approx(b.end[0])  # vertical
            assert sorted((b.start[1], b.end[1])) == pytest.approx([-1.5, 1.5])

    def test_spatial_phase_and_centre(self):
        bars = grating_bars((10, 0), cycles_per_degree=1, size=10, spatial_phase_deg=180)
        assert sorted(b.start[0] for b in bars) == pytest.approx(
            [10 + x + 0.5 for x in range(-5, 5)]
        )

    def test_ori_follows_psychopy_clockwise_from_vertical(self):
        (bar,) = [
            b
            for b in grating_bars(cycles_per_degree=1, radius=3, ori_deg=45)
            if abs(b.start[0] + b.start[1] - (b.end[0] + b.end[1])) > 0
            and math.isclose(b.start[0] - b.start[1], b.end[0] - b.end[1], abs_tol=1e-9)
            and abs((b.start[0] + b.end[0]) / 2) < 1e-9
        ]
        # Vertical bars turned 45° clockwise run from lower left to upper right.
        dx, dy = bar.end[0] - bar.start[0], bar.end[1] - bar.start[1]
        assert dx / dy == pytest.approx(1.0) and dx > 0
        (horizontal,) = [
            b
            for b in grating_bars(cycles_per_degree=1, size=2, ori_deg=90)
            if abs(b.start[1]) < 1e-9
        ]
        assert horizontal.start[1] == pytest.approx(horizontal.end[1])

    def test_spacing_is_the_period_across_the_bars_at_any_orientation(self):
        bars = grating_bars(cycles_per_degree=1.5, radius=4, ori_deg=30)
        o = math.radians(30)
        across = (math.cos(o), -math.sin(o))
        ds = sorted(b.start[0] * across[0] + b.start[1] * across[1] for b in bars)
        gaps = [b - a for a, b in zip(ds, ds[1:], strict=False)]
        assert gaps == pytest.approx([1 / 1.5] * len(gaps))

    def test_a_disc_aperture_cuts_chords(self):
        for b in grating_bars(cycles_per_degree=1, radius=2.5):
            assert math.hypot(*b.start) == pytest.approx(2.5)
            assert math.hypot(*b.end) == pytest.approx(2.5)

    def test_a_turned_rectangle_keeps_its_strokes_inside(self):
        bars = grating_bars(cycles_per_degree=1, size=(6, 2), aperture_angle_deg=30)
        a = math.radians(-30)
        for b in bars:
            for x, y in (b.start, b.end):
                lx, ly = x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)
                assert abs(lx) <= 3 + 1e-9 and abs(ly) <= 1 + 1e-9

    def test_edges_are_a_quarter_period_either_side_of_each_centre(self):
        bars = grating_bars(cycles_per_degree=1, size=(2.2, 1), draw="edges")
        assert sorted(b.start[0] for b in bars) == pytest.approx(
            [-1.25, -0.75, -0.25, 0.25, 0.75, 1.25][1:-1]
        )

    def test_a_fine_grating_is_capped_to_its_central_bars_and_says_so(self):
        bars = grating_bars(cycles_per_degree=20, size=40, max_bars=10, name="grating 20 c/deg")
        assert len(bars) == 10
        assert bars[0].name == "grating 20 c/deg (10 of 801 bars)"
        xs = sorted(b.start[0] for b in bars)
        # Still the true period, round the centre.
        assert [round(b - a, 9) for a, b in zip(xs, xs[1:], strict=False)] == [0.05] * 9
        assert -0.3 < xs[0] < 0 < xs[-1] < 0.3

    def test_an_extreme_grating_stays_within_the_point_budget(self):
        bars = grating_bars(
            cycles_per_degree=1000, size=100, max_bars=200, draw="edges", name="x" * MAX_TEXT
        )
        assert sum(b.n_points() for b in bars) <= HELPER_MAX_POINTS
        assert len(bars[0].name) <= MAX_TEXT and bars[0].name.endswith("of 100001 bars)")

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"cycles_per_degree": 0, "size": 2}, "cycles_per_degree must be greater than 0"),
            ({"cycles_per_degree": 1}, "exactly one aperture"),
            ({"cycles_per_degree": 1, "size": 2, "radius": 1}, "exactly one aperture"),
            ({"cycles_per_degree": 1, "size": 2, "draw": "bars"}, "draw must be one of"),
            (
                {"cycles_per_degree": 1, "size": 2, "max_bars": 201},
                "max_bars must be from 1 to 200",
            ),
            (
                {"cycles_per_degree": 1, "size": 2, "max_bars": 2.5},
                "max_bars must be a whole number",
            ),
            ({"cycles_per_degree": 1, "radius": -1}, "grating_bars radius must be greater than 0"),
            ({"cycles_per_degree": 1, "size": 2, "ori_deg": math.nan}, "ori_deg must be finite"),
        ],
    )
    def test_refusals(self, kwargs, message):
        with pytest.raises(ValueError, match=message):
            grating_bars(**kwargs)


class TestAnnulus:
    def test_a_stimulus_ring_fills_the_ring_and_leaves_the_hole(self):
        (ring,) = annulus((1, 0), 4, 8.4)
        assert isinstance(ring, Polygon) and not ring.approximate
        pts = list(ring.points)
        assert _winding((1, 0), pts) == 0  # the hole
        assert _winding((1 + 6, 0.3), pts) != 0  # the ring
        assert _winding((1 + 9, 0), pts) == 0  # outside
        assert max(math.dist(p, (1, 0)) for p in pts) == pytest.approx(8.4)
        assert min(math.dist(p, (1, 0)) for p in pts) == pytest.approx(4.0)

    def test_any_other_role_draws_the_two_edges(self):
        outer, inner = annulus((0, 0), 2, 3, role="annotation")
        assert (outer.radius, inner.radius) == (3.0, 2.0)
        assert outer.role == inner.role == "annotation"

    def test_spokes_of_a_radial_grating(self):
        shapes = annulus((0, 0), 4, 8.4, cycles=8, spatial_phase_deg=0)
        spokes = shapes[1:]
        assert len(spokes) == 16 and all(s.approximate for s in spokes)
        assert spokes[0].start == (4.0, 0.0) and spokes[0].end == (8.4, 0.0)
        angle = math.degrees(math.atan2(spokes[1].start[1], spokes[1].start[0]))
        assert angle == pytest.approx(22.5)
        assert spokes[0].name == "annulus (8 cycles)"

    @pytest.mark.parametrize(
        ("args", "kwargs", "message"),
        [
            (((0, 0), 3, 3), {}, "inner_radius must be less than outer_radius"),
            (((0, 0), 0, 3), {}, "inner_radius must be greater than 0"),
            (((0, 0), 1, 3), {"segments": 10}, "segments must be from 24 to 300"),
            (((0, 0), 1, 3), {"cycles": 0}, "cycles must be from 1 to 90"),
        ],
    )
    def test_refusals(self, args, kwargs, message):
        with pytest.raises(ValueError, match=message):
            annulus(*args, **kwargs)

    def test_the_largest_ring_stays_within_the_budget(self):
        shapes = annulus((0, 0), 1, 2, segments=300, cycles=90)
        assert sum(s.n_points() for s in shapes) <= HELPER_MAX_POINTS


class TestLetterGrid:
    def test_a_sperling_card(self):
        card = letter_grid(["BKDF", "MXQL", "TGSV"], height_dva=1.17, spacing_dva=1.7, phase="card")
        assert len(card) == 12 and all(isinstance(t, Text) for t in card)
        first, last = card[0], card[-1]
        assert first.text == "B" and _close(first.at, (-2.55, 1.7))
        assert last.text == "V" and _close(last.at, (2.55, -1.7))
        assert first.height_dva == 1.17 and first.phase == "card"
        assert first.name == "letter, row 1, column 1"

    def test_blanks_ragged_rows_multi_character_cells_and_colours(self):
        grid = letter_grid(
            [["10", None, "3"], "A "],
            height_dva=0.8,
            spacing_dva=(2, 1),
            center=(1, 1),
            color=[["#ff0000", None, "#00ff00"], [None, None]],
            name="item",
        )
        assert [(t.text, t.at, t.color) for t in grid] == [
            ("10", (-1.0, 1.5), "#ff0000"),
            ("3", (3.0, 1.5), "#00ff00"),
            ("A", (-1.0, 0.5), None),
        ]

    def test_one_colour_for_every_cell(self):
        assert {
            t.color for t in letter_grid(["TX"], height_dva=1, spacing_dva=1, color="#92400E")
        } == {"#92400e"}

    @pytest.mark.parametrize(
        ("rows", "kwargs", "message"),
        [
            ([], {}, "rows must be a non-empty sequence"),
            ("ABC", {}, "rows must be a non-empty sequence"),
            (["", ""], {}, "rows are all empty"),
            (["A" * 21] * 20, {}, "at most 400"),
            (["AB"], {"color": [["#ffffff"]]}, "grid shaped like rows"),
            (["AB"], {"height_dva": 0}, "letter_grid height_dva must be greater than 0"),
            ([["A", 3]], {}, r"rows\[0\]\[1\] must be a string or None"),
            ([5], {}, r"rows\[0\] must be a string or a sequence"),
        ],
    )
    def test_refusals(self, rows, kwargs, message):
        args = {"height_dva": 1, "spacing_dva": 1} | kwargs
        with pytest.raises(ValueError, match=message):
            letter_grid(rows, **args)


class TestDotSample:
    def test_a_seeded_sample_inside_a_disc_with_a_hole(self):
        (dots,) = dot_sample(
            200, dot_radius_dva=0.05, seed=7, center=(2, 0), radius=5, hole_radius=1
        )
        assert isinstance(dots, Dots) and dots.approximate and dots.name == "dot field sample"
        assert len(dots.points) == 200
        for p in dots.points:
            assert 1 - 1e-9 <= math.dist(p, (2, 0)) <= 5 + 1e-9
        again = dot_sample(200, dot_radius_dva=0.05, seed=7, center=(2, 0), radius=5, hole_radius=1)
        assert again[0].points == dots.points
        other = dot_sample(200, dot_radius_dva=0.05, seed=8, center=(2, 0), radius=5, hole_radius=1)
        assert other[0].points != dots.points

    def test_a_rectangle_and_a_cap_that_says_so(self):
        (dots,) = dot_sample(5000, dot_radius_dva=0.1, seed=1, size=(4, 2), max_dots=100)
        assert len(dots.points) == 100
        assert dots.name == "dot field sample (100 of 5000 dots)"
        assert all(abs(x) <= 2 and abs(y) <= 1 for x, y in dots.points)

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"radius": 1, "size": 1}, "exactly one aperture"),
            ({}, "exactly one aperture"),
            ({"size": 2, "hole_radius": 0.5}, "applies to a disc aperture"),
            ({"radius": 1, "hole_radius": 1}, "hole_radius must be less than radius"),
            ({"radius": 1, "seed": True}, "seed must be a whole number"),
            ({"radius": 1, "max_dots": 1001}, "max_dots must be from 1 to 1000"),
            ({"radius": 1, "n_dots": 0}, "n_dots must be from 1"),
        ],
    )
    def test_refusals(self, kwargs, message):
        args = {"n_dots": 10, "dot_radius_dva": 0.05, "seed": 1} | kwargs
        with pytest.raises(ValueError, match=message):
            dot_sample(**args)


class TestProbeBoxes:
    def test_numbered_boxes_for_the_operator(self):
        shapes = probe_boxes([(-8, 4), (4.5, -2.5)], 5.5, approximate=True)
        assert [type(s) for s in shapes] == [Rect, Label, Rect, Label]
        assert shapes[0].size == (5.5, 5.5) and shapes[0].approximate
        assert shapes[0].role == "annotation" and shapes[0].name == "probe box 1"
        assert [s.text for s in shapes if isinstance(s, Label)] == ["1", "2"]

    def test_labels_on_the_screen_are_text_at_true_size(self):
        shapes = probe_boxes(
            [(0, 0), (3, 0)],
            (2, 1),
            labels=["L", "R"],
            label_height_dva=0.6,
            role="stimulus",
            phase="report",
        )
        texts = [s for s in shapes if isinstance(s, Text)]
        assert [(t.text, t.height_dva, t.role, t.phase) for t in texts] == [
            ("L", 0.6, "stimulus", "report"),
            ("R", 0.6, "stimulus", "report"),
        ]

    def test_no_labels(self):
        assert all(isinstance(s, Rect) for s in probe_boxes([(0, 0)], 1, labels=None))

    @pytest.mark.parametrize(
        ("args", "kwargs", "message"),
        [
            (([], 1), {}, "centers must be a non-empty sequence"),
            (([(0, 0)] * 65, 1), {}, "at most 64"),
            (([(0, 0)], 0), {}, "probe_boxes size must be greater than 0"),
            (([(0, 0), (1, 1)], 1), {"labels": ["A"]}, "one string per box"),
            (([(0, 0)], 1), {"labels": "AB"}, "one string per box"),
            (([(0, 0)], 1), {"label_height_dva": -1}, "label_height_dva must be greater than 0"),
        ],
    )
    def test_refusals(self, args, kwargs, message):
        with pytest.raises(ValueError, match=message):
            probe_boxes(*args, **kwargs)
