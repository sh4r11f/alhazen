"""Ready-made parts for a task's Trial-view picture, in dva.

Seventeen classic tasks would otherwise each redraw the same parts: a fixation
mark, an arrow, the corner marks round a field, a grating, a ring, a card of
letters, a dot field, the boxes a report is made in. Each helper here builds
them from the task's own parameters and returns a tuple of shapes
(alhazen.display.schematic), so a picture is written as one list::

    schematic=[
        *fixation_mark(size_dva=0.2, phase=("fixation", "cue")),
        *grating_bars(cycles_per_degree=1.0, size=(10, 10), name="grating", phase="interval 2"),
        *corner_marks((0, 0), (10, 10), 0.8, offset_dva=0.3),
    ]

Every coordinate is in dva, centred on the screen, y up, angles
counter-clockwise, as in alhazen.display.schematic; the one exception is
``grating_bars``' ``ori_deg``, which is PsychoPy's grating ``ori`` so a task can
pass its own parameter unchanged. Every helper takes the shapes' keyword
fields ``name``, ``role``, ``color`` and ``phase`` and hands them on, and checks
its own arguments, raising ``ValueError`` that names the helper and the field.
Each keeps to a fixed point budget (``HELPER_MAX_POINTS``), so no parameter
value can make a picture too large to publish.

What is exact and what is not. Positions and sizes are the task's, so most
parts are exact. A part that stands in for something the picture cannot show
says so with ``approximate=True`` (drawn dotted): grating bars stand for a
luminance profile, a dot sample is not the trial's own dots, and a grating
with more bars than the cap shows only the central ones and names how many.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from typing import TypedDict

from alhazen.display.schematic import (
    MAX_TEXT,
    Circle,
    Dots,
    Label,
    Line,
    Point,
    Polygon,
    Rect,
    Shape,
    Text,
)

# The most points one helper call may produce. A schematic carries at most
# MAX_POINTS (5000) altogether; a few helpers in one picture stay well inside it.
HELPER_MAX_POINTS = 1000
# The most bars ``grating_bars`` draws; more are capped (the central ones kept).
MAX_GRATING_BARS = 200
# The most dots ``dot_sample`` draws.
MAX_SAMPLE_DOTS = 1000
# The most cells ``letter_grid`` lays out.
MAX_GRID_CELLS = 400
# The most boxes ``probe_boxes`` draws.
MAX_PROBE_BOXES = 64

FIXATION_STYLES = ("dot", "cross", "square", "cross_dot")
GRATING_DRAW = ("centres", "edges")

Phase = str | Sequence[str] | None


class _Common(TypedDict):
    """The shape fields a helper hands on unchanged."""

    name: str | None
    role: str
    color: str | None
    phase: str | tuple[str, ...] | None


def _phase_arg(phase: Phase) -> str | tuple[str, ...] | None:
    """A sequence of frame names as a tuple; anything else as given (the
    shapes check it when they are built, and name the field)."""
    if phase is None or isinstance(phase, str):
        return phase
    if isinstance(phase, Sequence) and not isinstance(phase, bytes):
        return tuple(phase)
    return phase


def _common(name: str | None, role: str, color: str | None, phase: Phase) -> _Common:
    """The shared fields, as the shapes take them."""
    return {"name": name, "role": role, "color": color, "phase": _phase_arg(phase)}


# ---------------------------------------------------------------------------
# Argument checks (each names the helper and the field)
# ---------------------------------------------------------------------------


def _num(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{what} must be finite, got {number!r}")
    return number


def _pos(value: object, what: str) -> float:
    number = _num(value, what)
    if number <= 0:
        raise ValueError(f"{what} must be greater than 0, got {number!r}")
    return number


def _nonneg(value: object, what: str) -> float:
    number = _num(value, what)
    if number < 0:
        raise ValueError(f"{what} must be 0 or more, got {number!r}")
    return number


def _xy(value: object, what: str) -> Point:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 2:
        raise ValueError(f"{what} must be an (x, y) pair in dva, got {value!r}")
    return (_num(value[0], f"{what} x"), _num(value[1], f"{what} y"))


def _size(value: object, what: str) -> Point:
    """A size given as one number (a square) or a (width, height) pair."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        side = _pos(value, what)
        return (side, side)
    width, height = _xy(value, what)
    return (_pos(width, f"{what} width"), _pos(height, f"{what} height"))


def _count(value: object, what: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise ValueError(f"{what} must be from {lo} to {hi}, got {value!r}")
    return value


def _name_with(name: str | None, note: str, sep: str = " (", end: str = ")") -> str:
    """``name`` followed by ``sep + note + end`` within the 80-character
    limit: the name is shortened (ending in an ellipsis), never the note."""
    base = name or "shape"
    suffix = f"{sep}{note}{end}"
    room = MAX_TEXT - len(suffix)
    if len(base) > room:
        base = base[: max(1, room - 1)].rstrip() + "…"
    return base + suffix


def _rotate(x: float, y: float, angle_deg: float) -> Point:
    a = math.radians(angle_deg)
    return (x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a))


def _check_budget(shapes: tuple[Shape, ...], helper: str) -> tuple[Shape, ...]:
    total = sum(shape.n_points() for shape in shapes)
    if total > HELPER_MAX_POINTS:  # pragma: no cover - the caps keep every helper inside
        raise ValueError(f"{helper} would draw {total} points; at most {HELPER_MAX_POINTS}")
    return shapes


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def fixation_mark(
    at: Sequence[float] = (0.0, 0.0),
    *,
    size_dva: float,
    style: str = "dot",
    name: str | None = "fixation",
    role: str = "stimulus",
    color: str | None = None,
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """A fixation mark ``size_dva`` across, centred on ``at``.

    ``style``: ``"dot"`` (a disc of diameter ``size_dva``), ``"cross"`` (two
    strokes ``size_dva`` long), ``"square"`` (a filled square) or
    ``"cross_dot"`` (a cross with a dot a fifth of its size at its centre).
    """
    centre = _xy(at, "fixation_mark at")
    size = _pos(size_dva, "fixation_mark size_dva")
    if style not in FIXATION_STYLES:
        raise ValueError(f"fixation_mark style must be one of {FIXATION_STYLES}, got {style!r}")
    common = _common(name, role, color, phase)
    x, y = centre
    half = size / 2
    cross = (
        Line((x - half, y), (x + half, y), **common),
        Line((x, y - half), (x, y + half), **common),
    )
    if style == "dot":
        return (Circle(centre, half, **common),)
    if style == "square":
        return (Rect(centre, (size, size), **common),)
    if style == "cross":
        return cross
    return (*cross, Circle(centre, size / 10, **common))


def arrow(
    start: Sequence[float],
    end: Sequence[float],
    *,
    head_length_dva: float | None = None,
    head_width_dva: float | None = None,
    name: str | None = None,
    role: str = "annotation",
    color: str | None = None,
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """An arrow from ``start`` to ``end`` (its tip): a shaft and a triangular
    head.

    The head is ``head_length_dva`` long (default a third of the arrow, at
    most its whole length) and ``head_width_dva`` wide (default 0.8 of its
    length). An annotation by default (a direction of motion, a step); pass
    ``role="stimulus"`` for an arrow on the subject's screen, such as a
    central cue, whose head is then drawn filled.
    """
    p0 = _xy(start, "arrow start")
    p1 = _xy(end, "arrow end")
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length == 0:
        raise ValueError("arrow start and end must differ")
    head_len = (
        length / 3 if head_length_dva is None else _pos(head_length_dva, "arrow head_length_dva")
    )
    if head_len > length:
        raise ValueError(
            f"arrow head_length_dva must be at most the arrow's length {length!r}, got {head_len!r}"
        )
    head_w = (
        0.8 * head_len if head_width_dva is None else _pos(head_width_dva, "arrow head_width_dva")
    )
    ux, uy = dx / length, dy / length
    bx, by = p1[0] - ux * head_len, p1[1] - uy * head_len
    nx, ny = -uy * head_w / 2, ux * head_w / 2
    common = _common(name, role, color, phase)
    head = Polygon((p1, (bx + nx, by + ny), (bx - nx, by - ny)), **common)
    if head_len == length:
        return (head,)
    return (Line(p0, (bx, by), **common), head)


def corner_marks(
    center: Sequence[float],
    size: float | Sequence[float],
    length_dva: float,
    *,
    offset_dva: float = 0.0,
    angle_deg: float = 0.0,
    name: str | None = "corner mark",
    role: str = "stimulus",
    color: str | None = None,
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """L-shaped marks at the four corners of a field: eight strokes.

    The field is ``size`` (one number for a square, or (width, height)) about
    ``center``, turned ``angle_deg`` counter-clockwise. Each corner sits
    ``offset_dva`` outside the field's corner along both edges, and its two
    arms run ``length_dva`` back along the edges.
    """
    cx, cy = _xy(center, "corner_marks center")
    width, height = _size(size, "corner_marks size")
    arm = _pos(length_dva, "corner_marks length_dva")
    offset = _nonneg(offset_dva, "corner_marks offset_dva")
    angle = _num(angle_deg, "corner_marks angle_deg")
    hx, hy = width / 2 + offset, height / 2 + offset
    common = _common(name, role, color, phase)

    def place(x: float, y: float) -> Point:
        rx, ry = _rotate(x, y, angle)
        return (cx + rx, cy + ry)

    shapes: list[Shape] = []
    for sx in (-1, 1):
        for sy in (-1, 1):
            corner = place(sx * hx, sy * hy)
            shapes.append(Line(corner, place(sx * (hx - arm), sy * hy), **common))
            shapes.append(Line(corner, place(sx * hx, sy * (hy - arm)), **common))
    return tuple(shapes)


def _clip_to_rect(p: Point, d: Point, half_w: float, half_h: float) -> tuple[Point, Point] | None:
    """The part of the line through ``p`` with direction ``d`` (unit) inside
    the axis-aligned box |x| <= half_w, |y| <= half_h, or None."""
    t_lo, t_hi = -math.inf, math.inf
    for pc, dc, h in ((p[0], d[0], half_w), (p[1], d[1], half_h)):
        if abs(dc) < 1e-12:
            if abs(pc) > h:
                return None
            continue
        a, b = (-h - pc) / dc, (h - pc) / dc
        t_lo, t_hi = max(t_lo, min(a, b)), min(t_hi, max(a, b))
    if t_hi - t_lo <= 1e-12:
        return None
    return ((p[0] + t_lo * d[0], p[1] + t_lo * d[1]), (p[0] + t_hi * d[0], p[1] + t_hi * d[1]))


def grating_bars(
    center: Sequence[float] = (0.0, 0.0),
    *,
    cycles_per_degree: float,
    ori_deg: float = 0.0,
    size: float | Sequence[float] | None = None,
    radius: float | None = None,
    aperture_angle_deg: float = 0.0,
    spatial_phase_deg: float = 0.0,
    draw: str = "centres",
    max_bars: int = 40,
    name: str | None = "grating bar",
    role: str = "stimulus",
    color: str | None = None,
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """A grating as one stroke per bar, at its true period and orientation,
    cut to its aperture. Always ``approximate=True``: strokes stand for a
    luminance profile.

    ``cycles_per_degree`` sets the period (1 / cycles_per_degree dva).
    ``ori_deg`` is PsychoPy's grating ``ori``: 0 draws vertical bars (the
    luminance varies along x), and a positive value turns the bars
    clockwise, so a task passes its own parameter unchanged.

    The aperture is a rectangle ``size`` (one number for a square, or
    (width, height), turned ``aperture_angle_deg`` counter-clockwise) or a
    disc of ``radius``; give exactly one.

    The luminance is taken as cos(2π·f·d + φ), d the distance from ``center``
    across the bars and φ = ``spatial_phase_deg``: at 0 a light bar's centre
    passes through ``center``. (PsychoPy's ``sin`` texture with ``phase`` p in
    cycles is φ = 360·p − 90.) ``draw="centres"`` strokes each light bar's
    centre; ``draw="edges"`` strokes both of its half-luminance edges, a
    quarter period either side.

    More bars than ``max_bars`` (at most 200) are capped: the central
    ``max_bars`` are drawn at the true period and the name says how many of
    how many, so a fine grating never passes for a coarse one.
    """
    cx, cy = _xy(center, "grating_bars center")
    f = _pos(cycles_per_degree, "grating_bars cycles_per_degree")
    ori = _num(ori_deg, "grating_bars ori_deg")
    phi = _num(spatial_phase_deg, "grating_bars spatial_phase_deg")
    ap_angle = _num(aperture_angle_deg, "grating_bars aperture_angle_deg")
    cap = _count(max_bars, "grating_bars max_bars", 1, MAX_GRATING_BARS)
    if draw not in GRATING_DRAW:
        raise ValueError(f"grating_bars draw must be one of {GRATING_DRAW}, got {draw!r}")
    if (size is None) == (radius is None):
        raise ValueError("grating_bars needs exactly one aperture: size= (a rectangle) or radius=")
    half_w = half_h = r = 0.0
    if size is not None:
        width, height = _size(size, "grating_bars size")
        half_w, half_h = width / 2, height / 2
    else:
        r = _pos(radius, "grating_bars radius")

    # Across the bars (the direction the luminance varies) and along them,
    # in screen coordinates (y up, counter-clockwise).
    o = math.radians(ori)
    across = (math.cos(o), -math.sin(o))
    along = (math.sin(o), math.cos(o))
    if size is not None:
        # Work in the aperture's own frame, where it is axis-aligned.
        across = _rotate(*across, -ap_angle)
        along = _rotate(*along, -ap_angle)
        reach = abs(half_w * across[0]) + abs(half_h * across[1])
    else:
        reach = r

    period = 1.0 / f
    offsets = (0.0,) if draw == "centres" else (-period / 4, period / 4)
    # Light-bar centres sit at d_k = (k - φ/360) · period; draw those whose
    # strokes reach the aperture.
    shift = phi / 360.0
    margin = period / 4 if draw == "edges" else 0.0
    k_lo = math.ceil((-reach - margin) / period + shift)
    k_hi = math.floor((reach + margin) / period + shift)
    total = max(0, k_hi - k_lo + 1)
    if total > cap:
        k_mid = round(shift)
        k_lo = max(k_lo, k_mid - cap // 2)
        k_hi = k_lo + cap - 1

    segments: list[tuple[Point, Point]] = []
    for k in range(k_lo, k_hi + 1):
        for extra in offsets:
            d = (k - shift) * period + extra
            foot = (across[0] * d, across[1] * d)
            if size is not None:
                clipped = _clip_to_rect(foot, along, half_w, half_h)
                if clipped is None:
                    continue
                a, b = clipped
                a, b = _rotate(*a, ap_angle), _rotate(*b, ap_angle)
            else:
                if abs(d) >= r:
                    continue
                half_chord = math.sqrt(r * r - d * d)
                a = (foot[0] - along[0] * half_chord, foot[1] - along[1] * half_chord)
                b = (foot[0] + along[0] * half_chord, foot[1] + along[1] * half_chord)
            segments.append(((cx + a[0], cy + a[1]), (cx + b[0], cy + b[1])))

    shown = k_hi - k_lo + 1 if total > cap else total
    label = _name_with(name, f"{shown} of {total} bars") if total > cap else name
    shapes = tuple(
        Line(a, b, name=label, role=role, color=color, phase=_phase_arg(phase), approximate=True)
        for a, b in segments
    )
    return _check_budget(shapes, "grating_bars")


def annulus(
    center: Sequence[float],
    inner_radius: float,
    outer_radius: float,
    *,
    cycles: int | None = None,
    spatial_phase_deg: float = 0.0,
    segments: int = 96,
    name: str | None = "annulus",
    role: str = "stimulus",
    color: str | None = None,
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """A ring between ``inner_radius`` and ``outer_radius`` about ``center``.

    As a stimulus it is one polygon of ``segments`` sides round each edge,
    joined so the page fills the ring and leaves the hole empty (the join is
    a hairline along the ring's 0° radius, in the ring's own colour). Any
    other role draws the two edges as circle outlines. A polygon of 96 sides
    is within 0.06% of the circle, so it is not marked approximate.

    ``cycles`` adds the edges of a radial (spoke) grating of that many
    cycles, 2·cycles strokes from the inner to the outer edge, the first at
    ``spatial_phase_deg`` counter-clockwise from +x; those are approximate.
    """
    cx, cy = _xy(center, "annulus center")
    r_in = _pos(inner_radius, "annulus inner_radius")
    r_out = _pos(outer_radius, "annulus outer_radius")
    if r_in >= r_out:
        raise ValueError(
            f"annulus inner_radius must be less than outer_radius, got {r_in!r} >= {r_out!r}"
        )
    n = _count(segments, "annulus segments", 24, 300)
    phi = _num(spatial_phase_deg, "annulus spatial_phase_deg")
    common = _common(name, role, color, phase)
    shapes: list[Shape] = []
    if role == "stimulus":
        outer = [
            (cx + r_out * math.cos(2 * math.pi * i / n), cy + r_out * math.sin(2 * math.pi * i / n))
            for i in range(n + 1)
        ]
        # The inner edge the other way round: under SVG's nonzero rule the
        # hole then has winding 0 and stays empty.
        inner = [
            (cx + r_in * math.cos(-2 * math.pi * i / n), cy + r_in * math.sin(-2 * math.pi * i / n))
            for i in range(n + 1)
        ]
        shapes.append(Polygon(tuple(outer + inner), **common))
    else:
        shapes.append(Circle((cx, cy), r_out, **common))
        shapes.append(Circle((cx, cy), r_in, **common))
    if cycles is not None:
        c = _count(cycles, "annulus cycles", 1, 90)
        spoke_name = _name_with(name, f"{c} cycles")
        for j in range(2 * c):
            a = math.radians(phi + j * 180.0 / c)
            shapes.append(
                Line(
                    (cx + r_in * math.cos(a), cy + r_in * math.sin(a)),
                    (cx + r_out * math.cos(a), cy + r_out * math.sin(a)),
                    name=spoke_name,
                    role=role,
                    color=color,
                    phase=_phase_arg(phase),
                    approximate=True,
                )
            )
    return _check_budget(tuple(shapes), "annulus")


def letter_grid(
    rows: Sequence[str | Sequence[str | None]],
    *,
    height_dva: float,
    spacing_dva: float | Sequence[float],
    center: Sequence[float] = (0.0, 0.0),
    color: str | Sequence[Sequence[str | None]] | None = None,
    name: str | None = "letter",
    role: str = "stimulus",
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """A card of letters (or digits, or short strings) as ``Text`` at its
    true size: ``rows`` top to bottom, each a string (one character per
    cell) or a sequence of cell strings; an empty or ``None`` cell is left
    blank.

    Cells are ``spacing_dva`` apart centre to centre (one number, or
    (column, row) spacing), the grid centred on ``center`` with as many
    columns as the longest row; a shorter row starts at the left column.
    ``color`` is one ``"#rrggbb"`` for every cell or a grid of them shaped
    like ``rows`` (``None`` for the page's ink). Each cell's name is
    "<name>, row r, column c" (from 1).
    """
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence) or not rows:
        raise ValueError(f"letter_grid rows must be a non-empty sequence of rows, got {rows!r}")
    height = _pos(height_dva, "letter_grid height_dva")
    dx, dy = _size(spacing_dva, "letter_grid spacing_dva")
    cx, cy = _xy(center, "letter_grid center")
    cells: list[list[str | None]] = []
    for r_i, row in enumerate(rows):
        if isinstance(row, str):
            cells.append(list(row))
        elif isinstance(row, Sequence) and not isinstance(row, bytes):
            cells.append([None if c is None else c for c in row])
        else:
            raise ValueError(f"letter_grid rows[{r_i}] must be a string or a sequence of cells")
    n_rows, n_cols = len(cells), max(len(row) for row in cells)
    if n_cols == 0:
        raise ValueError("letter_grid rows are all empty")
    if n_rows * n_cols > MAX_GRID_CELLS:
        raise ValueError(f"letter_grid has {n_rows} x {n_cols} cells; at most {MAX_GRID_CELLS}")
    if (
        color is not None
        and not isinstance(color, str)
        and (
            isinstance(color, bytes)
            or not isinstance(color, Sequence)
            or len(color) != n_rows
            or any(
                isinstance(c_row, (str, bytes))
                or not isinstance(c_row, Sequence)
                or len(c_row) != len(row)
                for c_row, row in zip(color, cells, strict=False)
            )
        )
    ):
        raise ValueError("letter_grid color must be one '#rrggbb' or a grid shaped like rows")
    shapes: list[Shape] = []
    for r_i, row in enumerate(cells):
        y = cy + ((n_rows - 1) / 2 - r_i) * dy
        for c_i, cell in enumerate(row):
            if cell is None or (isinstance(cell, str) and not cell.strip()):
                continue
            if not isinstance(cell, str):
                raise ValueError(
                    f"letter_grid rows[{r_i}][{c_i}] must be a string or None, got {cell!r}"
                )
            x = cx + (c_i - (n_cols - 1) / 2) * dx
            if color is None or isinstance(color, str):
                ink = color
            else:
                ink = color[r_i][c_i]
            cell_name = None
            if name is not None:
                cell_name = _name_with(name, f"row {r_i + 1}, column {c_i + 1}", ", ", "")
            shapes.append(
                Text(
                    (x, y),
                    cell,
                    height,
                    name=cell_name,
                    role=role,
                    color=ink,
                    phase=_phase_arg(phase),
                )
            )
    return _check_budget(tuple(shapes), "letter_grid")


def dot_sample(
    n_dots: int,
    *,
    dot_radius_dva: float,
    seed: int,
    center: Sequence[float] = (0.0, 0.0),
    radius: float | None = None,
    size: float | Sequence[float] | None = None,
    hole_radius: float = 0.0,
    max_dots: int = 300,
    name: str | None = "dot field sample",
    role: str = "stimulus",
    color: str | None = None,
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """A seeded sample of ``n_dots`` dots spread uniformly over an aperture:
    a disc of ``radius`` (less an optional central ``hole_radius``) or a
    rectangle ``size``; give exactly one. Always ``approximate=True``: it
    shows the field's extent and density, not the trial's own dots.

    The same ``seed`` gives the same dots on every machine (Python's
    ``random.Random``). More than ``max_dots`` (at most 1000) are capped and
    the name says "k of n dots".
    """
    n = _count(n_dots, "dot_sample n_dots", 1, 10**9)
    dot_r = _pos(dot_radius_dva, "dot_sample dot_radius_dva")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError(f"dot_sample seed must be a whole number, got {seed!r}")
    cx, cy = _xy(center, "dot_sample center")
    cap = _count(max_dots, "dot_sample max_dots", 1, MAX_SAMPLE_DOTS)
    hole = _nonneg(hole_radius, "dot_sample hole_radius")
    if (size is None) == (radius is None):
        raise ValueError("dot_sample needs exactly one aperture: radius= (a disc) or size=")
    rng = random.Random(seed)
    k = min(n, cap)
    points: list[Point] = []
    if radius is not None:
        r = _pos(radius, "dot_sample radius")
        if hole >= r:
            raise ValueError(f"dot_sample hole_radius must be less than radius, got {hole!r}")
        for _ in range(k):
            # Uniform over the ring's area.
            rho = math.sqrt(hole * hole + rng.random() * (r * r - hole * hole))
            theta = 2 * math.pi * rng.random()
            points.append((cx + rho * math.cos(theta), cy + rho * math.sin(theta)))
    else:
        if hole:
            raise ValueError("dot_sample hole_radius applies to a disc aperture (radius=)")
        width, height = _size(size, "dot_sample size")
        for _ in range(k):
            points.append((cx + (rng.random() - 0.5) * width, cy + (rng.random() - 0.5) * height))
    label = _name_with(name, f"{k} of {n} dots") if n > cap else name
    return (
        Dots(
            tuple(points),
            dot_r,
            name=label,
            role=role,
            color=color,
            phase=_phase_arg(phase),
            approximate=True,
        ),
    )


def probe_boxes(
    centers: Sequence[Sequence[float]],
    size: float | Sequence[float],
    *,
    labels: str | Sequence[str] | None = "numbers",
    label_height_dva: float | None = None,
    name: str | None = "probe box",
    role: str = "annotation",
    approximate: bool = False,
    color: str | None = None,
    phase: Phase = None,
) -> tuple[Shape, ...]:
    """The boxes a location report is made in: one rectangle ``size`` (one
    number for a square, or (width, height)) at each of ``centers``, each
    with its label at its centre.

    ``labels``: ``"numbers"`` (1, 2, 3, … in the order given), a sequence of
    one string per box, or ``None`` for no labels. With ``label_height_dva``
    a label is ``Text`` at that true size and the box's role (the numbers
    are on the subject's screen); without it a label is the operator's
    ``Label``. An annotation by default, drawn as outlines; boxes outline
    the place a report names, so pass ``approximate=True`` when they are a
    region of a picture rather than drawn boxes.
    """
    if isinstance(centers, (str, bytes)) or not isinstance(centers, Sequence) or not centers:
        raise ValueError(
            f"probe_boxes centers must be a non-empty sequence of (x, y), got {centers!r}"
        )
    points = [_xy(c, f"probe_boxes centers[{i}]") for i, c in enumerate(centers)]
    if len(points) > MAX_PROBE_BOXES:
        raise ValueError(f"probe_boxes has {len(points)} boxes; at most {MAX_PROBE_BOXES}")
    box = _size(size, "probe_boxes size")
    texts: list[str] | None
    if labels is None:
        texts = None
    elif labels == "numbers":
        texts = [str(i + 1) for i in range(len(points))]
    elif isinstance(labels, str) or not isinstance(labels, Sequence) or len(labels) != len(points):
        raise ValueError(
            "probe_boxes labels must be 'numbers', None, or one string per box "
            f"({len(points)}), got {labels!r}"
        )
    else:
        texts = list(labels)
    height = (
        None if label_height_dva is None else _pos(label_height_dva, "probe_boxes label_height_dva")
    )
    shapes: list[Shape] = []
    for i, centre in enumerate(points):
        box_name = None if name is None else _name_with(name, str(i + 1), " ", "")
        shapes.append(
            Rect(
                centre,
                box,
                name=box_name,
                role=role,
                color=color,
                phase=_phase_arg(phase),
                approximate=approximate,
            )
        )
        if texts is not None:
            if height is None:
                shapes.append(Label(centre, texts[i], name=box_name, phase=_phase_arg(phase)))
            else:
                shapes.append(
                    Text(
                        centre,
                        texts[i],
                        height,
                        name=box_name,
                        role=role,
                        color=color,
                        phase=_phase_arg(phase),
                    )
                )
    return _check_budget(tuple(shapes), "probe_boxes")


__all__ = [
    "HELPER_MAX_POINTS",
    "annulus",
    "arrow",
    "corner_marks",
    "dot_sample",
    "fixation_mark",
    "grating_bars",
    "letter_grid",
    "probe_boxes",
]
