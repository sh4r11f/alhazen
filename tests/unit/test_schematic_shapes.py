"""Schematic shapes: colour, the frames a shape is visible in, and Text.

Design: display/schematic.py ("color", "phase", ``Text``), docs/live_monitor.md
("Trial view"). The older shape tests live in test_trial_view.py and must keep
passing unchanged: a shape built without the new fields reads exactly as before.
"""

from __future__ import annotations

import json
import math

import pytest

from alhazen.display.schematic import (
    MAX_PHASES,
    SHAPE_TYPES,
    Circle,
    Dots,
    Label,
    Line,
    Polygon,
    Rect,
    Text,
    check_shapes,
    psychopy_rgb_to_hex,
)
from alhazen.task.plan import TrialPlan

ALL_SHAPES = [
    lambda **kw: Circle((0, 0), 1, **kw),
    lambda **kw: Rect((0, 0), (1, 2), **kw),
    lambda **kw: Line((0, 0), (1, 1), **kw),
    lambda **kw: Polygon([(0, 0), (1, 0), (0, 1)], **kw),
    lambda **kw: Dots([(0, 0)], 0.1, **kw),
    lambda **kw: Label((0, 0), "note", **kw),
    lambda **kw: Text((0, 0), "K", 1.0, **kw),
]


class TestColorAndPhase:
    @pytest.mark.parametrize("build", ALL_SHAPES)
    def test_every_shape_takes_color_and_phase_and_says_so_in_its_payload(self, build):
        shape = build(color="#DC2626", phase=("cue", "target"))
        payload = shape.payload()
        assert payload["color"] == "#dc2626"
        assert payload["phase"] == ["cue", "target"]
        assert shape.phases() == ("cue", "target")
        json.dumps(payload, allow_nan=False)

    @pytest.mark.parametrize("build", ALL_SHAPES)
    def test_without_them_the_payload_is_what_it_was(self, build):
        payload = build().payload()
        assert "color" not in payload and "phase" not in payload
        assert build().phases() is None

    def test_one_frame_name_stays_a_string_and_a_list_becomes_a_tuple(self):
        one = Circle((0, 0), 1, phase="fixation")
        assert one.phase == "fixation" and one.payload()["phase"] == "fixation"
        assert one.phases() == ("fixation",)
        many = Circle((0, 0), 1, phase=["fixation", "cue"])
        assert many.phase == ("fixation", "cue")
        # Still a frozen, hashable shape.
        assert hash(many) == hash(Circle((0, 0), 1, phase=("fixation", "cue")))

    def test_the_payload_keeps_its_order_kind_first_geometry_last(self):
        payload = Circle((1, 2), 0.5, name="dot", color="#ffffff", phase="cue").payload()
        assert list(payload) == ["kind", "role", "name", "color", "phase", "center", "radius"]

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"color": "red"}, "circle color must be a '#rrggbb' hex string"),
            ({"color": "#fff"}, "'#rrggbb'"),
            ({"color": "#12345g"}, "'#rrggbb'"),
            ({"color": "123456#"}, "'#rrggbb'"),
            ({"color": (1.0, 0.0, 0.0)}, "psychopy_rgb_to_hex"),
            ({"phase": ""}, "circle phase must be a non-empty string"),
            ({"phase": []}, "must name at least one frame"),
            ({"phase": ("cue", "cue")}, "names a frame twice"),
            ({"phase": ("cue", 3)}, r"circle phase\[1\] must be a non-empty string"),
            ({"phase": 3}, "a frame name or a sequence of frame names"),
            ({"phase": b"cue"}, "a frame name or a sequence"),
            ({"phase": "x" * 81}, "at most 80"),
            ({"phase": [f"f{i}" for i in range(MAX_PHASES + 1)]}, f"at most {MAX_PHASES}"),
        ],
    )
    def test_a_bad_color_or_phase_is_refused_by_name(self, kwargs, message):
        with pytest.raises(ValueError, match=message):
            Circle((0, 0), 1, **kwargs)

    def test_color_and_phase_are_keyword_only(self):
        with pytest.raises(TypeError):
            Circle((0, 0), 1, "fixation", "stimulus", False, "#ffffff")  # type: ignore[misc]


class TestPsychopyRgb:
    @pytest.mark.parametrize(
        ("rgb", "hex_"),
        [
            ((-1, -1, -1), "#000000"),
            ((1, 1, 1), "#ffffff"),
            ((0, 0, 0), "#808080"),  # 127.5 rounds half to even
            ((1.0, -1.0, -1.0), "#ff0000"),
            ([0.5, -0.5, 0.25], "#bf409f"),
        ],
    )
    def test_converts_minus_one_to_one_onto_0_to_255(self, rgb, hex_):
        assert psychopy_rgb_to_hex(rgb) == hex_
        # The result is a valid shape colour.
        assert Rect((0, 0), (1, 1), color=psychopy_rgb_to_hex(rgb)).color == hex_

    @pytest.mark.parametrize(
        ("rgb", "message"),
        [
            ((1.0, 0.0), "three numbers"),
            ("#ffffff", "three numbers"),
            ((1.1, 0.0, 0.0), "psychopy rgb r must be within -1..1"),
            ((0.0, -1.5, 0.0), "psychopy rgb g must be within"),
            ((0.0, 0.0, math.nan), "psychopy rgb b must be finite"),
            ((0.0, "a", 0.0), "psychopy rgb g must be a number"),
            ((True, 0.0, 0.0), "psychopy rgb r must be a number"),
        ],
    )
    def test_refuses_what_psychopy_would_clip_or_reject(self, rgb, message):
        with pytest.raises(ValueError, match=message):
            psychopy_rgb_to_hex(rgb)


class TestText:
    def test_text_is_a_stimulus_at_its_true_size(self):
        shape = Text((0, 1.7), "B", 1.17, color="#000000", name="row 1", phase="card")
        assert shape.payload() == {
            "kind": "text",
            "role": "stimulus",
            "name": "row 1",
            "color": "#000000",
            "phase": "card",
            "at": [0.0, 1.7],
            "text": "B",
            "height_dva": 1.17,
        }
        assert shape.n_points() == 1

    def test_text_shares_label_keys_so_the_page_reads_both_alike(self):
        text = Text((1, 2), "BLUE", 0.7).payload()
        label = Label((1, 2), "BLUE").payload()
        assert {k: text[k] for k in ("at", "text")} == {k: label[k] for k in ("at", "text")}
        # Label stays the operator's annotation; Text is on the subject's screen.
        assert (label["role"], text["role"]) == ("annotation", "stimulus")

    @pytest.mark.parametrize(
        ("build", "message"),
        [
            (lambda: Text((0, 0), "", 1), "text text must be a non-empty string"),
            (lambda: Text((0, 0), "x" * 81, 1), "at most 80"),
            (lambda: Text((0, 0), "a\nb", 1), "must be one line"),
            (lambda: Text((0, 0), "K", 0), "text height_dva must be greater than 0"),
            (lambda: Text((0, 0), "K", math.inf), "text height_dva must be finite"),
            (lambda: Text((0, math.nan), "K", 1), "text at y must be finite"),
            (lambda: Text((0, 0), "K", 1, role="target"), "role must be one of"),
            (lambda: Text((0, 0), "K", 1, color="blue"), "text color"),
        ],
    )
    def test_text_refuses_what_it_cannot_draw(self, build, message):
        with pytest.raises(ValueError, match=message):
            build()

    def test_text_is_a_schematic_shape(self):
        assert Text in SHAPE_TYPES
        shapes = check_shapes([Text((0, 0), "K", 1), Circle((0, 0), 0.1)])
        assert len(shapes) == 2
        plan = TrialPlan(phases=[], schematic=[Text((0, 0), "K", 1, phase="item")])
        assert isinstance(plan.schematic, tuple)

    def test_the_refusal_names_text_among_the_shapes(self):
        with pytest.raises(ValueError, match="Dots, Label and Text"):
            check_shapes([{"kind": "text"}])
