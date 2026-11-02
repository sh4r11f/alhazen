"""A drawing vocabulary for the operator's picture of a trial, in dva.

The live monitor's Trial view draws the screen the subject is looking at — the
fixation point, the stimuli, the windows a gaze is judged against — so the
experimenter can see where the eye is relative to what is on it. This module
is the vocabulary that picture is written in: seven shapes, every coordinate in
degrees of visual angle, centred on the screen, y up — the frame stimulus
placement already uses, through ``Screen.deg2px``.

It sits in the display layer, the lowest one that both a stimulus (which may
describe its own outline: ``FixationPoint.schematic``) and a task (which may
hand the whole picture over: ``TrialPlan.schematic``) can import.

A shape checks itself when it is built, and refuses what it cannot draw — a
non-finite coordinate, a non-positive size, a polygon of two points, an
unknown role — with a ``ValueError`` naming the field. A task that builds a
malformed schematic has a bug, and it is met at ``build_trial``, on the first
trial, not as a blank picture on the operator's screen.

What a shape is for, and so how the page draws it, is its ``role``:

- ``stimulus`` — something drawn on the subject's screen;
- ``region`` — a window a gaze is judged against (fixation window, landing
  zone); drawn as an outline, never filled, because nothing is on the screen
  there;
- ``annotation`` — a mark that is on no screen at all (a path, a label).

``approximate=True`` says the outline is not exact — a bounding shape, or the
position a moving stimulus starts from — and the page draws it dashed with
the word "approximate" beside its name. A picture must never pass off a
guess as a measurement.

Two more fields every shape takes, both keyword-only and both optional:

- ``color`` — the ink as the subject sees it, ``"#rrggbb"`` (stored lower
  case). A task whose colours are PsychoPy rgb triples (-1..1) converts them
  with ``psychopy_rgb_to_hex``. Absent, the page draws in its own ink.
- ``phase`` — the name of the trial frame the shape is on the screen in, or a
  tuple of names (a fixation point that stays up through several frames).
  ``None``, the default, means the whole trial. The names are the trial's
  frame names (``TrialPlan.frames``); this module checks only their form.

``Text`` is a stimulus drawn at its true size (a letter, a digit, a colour
word); ``Label`` stays the operator's annotation, drawn at a fixed size the
page chooses.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

# What a shape is for; see the module docstring.
ROLES = ("stimulus", "region", "annotation")
# The most points one schematic may carry, across all its shapes. A dot field
# of a few hundred dots is the largest real case; the bound keeps one publish
# small (it travels to the page at the start of every trial).
MAX_POINTS = 5000
# The longest label and shape name. A label names a thing on a small picture.
MAX_TEXT = 80
# The most frame names one shape can be visible in. A trial has a handful of
# frames; a longer list is a task passing something other than names.
MAX_PHASES = 32

_HEX_DIGITS = frozenset("0123456789abcdef")

Point = tuple[float, float]


def _finite(value: object, what: str) -> float:
    """``value`` as a float, or a ValueError naming ``what``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{what} must be finite, got {number!r}")
    return number


def _point(value: object, what: str) -> Point:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 2:
        raise ValueError(f"{what} must be an (x, y) pair in dva, got {value!r}")
    return (_finite(value[0], f"{what} x"), _finite(value[1], f"{what} y"))


def _points(values: object, what: str, minimum: int) -> tuple[Point, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError(f"{what} must be a sequence of (x, y) pairs, got {values!r}")
    points = tuple(_point(p, f"{what}[{i}]") for i, p in enumerate(values))
    if len(points) < minimum:
        raise ValueError(f"{what} needs at least {minimum} point(s), got {len(points)}")
    if len(points) > MAX_POINTS:
        raise ValueError(
            f"{what} has {len(points)} points; a schematic carries at most {MAX_POINTS}"
        )
    return points


def _positive(value: object, what: str) -> float:
    number = _finite(value, what)
    if number <= 0:
        raise ValueError(f"{what} must be greater than 0, got {number!r}")
    return number


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string, got {value!r}")
    if len(value) > MAX_TEXT:
        raise ValueError(f"{what} is {len(value)} characters; at most {MAX_TEXT}")
    return value


def _color(value: object, what: str) -> str | None:
    """``value`` as ``"#rrggbb"`` in lower case, or None; a ValueError naming
    ``what`` otherwise."""
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 7
        or value[0] != "#"
        or not set(value[1:].lower()) <= _HEX_DIGITS
    ):
        raise ValueError(
            f"{what} must be a '#rrggbb' hex string, got {value!r} "
            "(PsychoPy rgb triples convert with psychopy_rgb_to_hex)"
        )
    return value.lower()


def _phase(value: object, what: str) -> str | tuple[str, ...] | None:
    """``value`` as one frame name, a tuple of distinct names, or None."""
    if value is None:
        return None
    if isinstance(value, str):
        return _text(value, what)
    if isinstance(value, bytes) or not isinstance(value, Sequence):
        raise ValueError(f"{what} must be a frame name or a sequence of frame names, got {value!r}")
    names = tuple(_text(name, f"{what}[{i}]") for i, name in enumerate(value))
    if not names:
        raise ValueError(f"{what} must name at least one frame (None means the whole trial)")
    if len(names) > MAX_PHASES:
        raise ValueError(f"{what} names {len(names)} frames; at most {MAX_PHASES}")
    if len(set(names)) != len(names):
        raise ValueError(f"{what} names a frame twice: {list(names)!r}")
    return names


def psychopy_rgb_to_hex(rgb: Sequence[float]) -> str:
    """A PsychoPy ``rgb`` colour (three numbers, -1 to 1) as ``"#rrggbb"``.

    -1 is 0 and 1 is 255 on each channel, rounded to the nearest step (half to
    even, so PsychoPy's mid-grey 0 is 128). A value outside -1..1, or anything
    but three finite numbers, raises ``ValueError``: a colour PsychoPy would
    clip is a task bug, not something to draw quietly.
    """
    if isinstance(rgb, (str, bytes)) or not isinstance(rgb, Sequence) or len(rgb) != 3:
        raise ValueError(f"a PsychoPy rgb colour is three numbers in -1..1, got {rgb!r}")
    channels = []
    for name, value in zip("rgb", rgb, strict=True):
        number = _finite(value, f"psychopy rgb {name}")
        if not -1.0 <= number <= 1.0:
            raise ValueError(f"psychopy rgb {name} must be within -1..1, got {number!r}")
        channels.append(int(round((number + 1.0) * 127.5)))
    return "#" + "".join(f"{c:02x}" for c in channels)


@dataclass(frozen=True)
class _Shape:
    """What every shape carries besides its geometry."""

    name: str | None = field(default=None, kw_only=True)
    role: str = field(default="stimulus", kw_only=True)
    approximate: bool = field(default=False, kw_only=True)
    color: str | None = field(default=None, kw_only=True)
    phase: str | tuple[str, ...] | None = field(default=None, kw_only=True)

    kind = ""

    def _check_common(self) -> None:
        if self.name is not None:
            _text(self.name, f"{self.kind} name")
        if self.role not in ROLES:
            raise ValueError(f"{self.kind} role must be one of {ROLES}, got {self.role!r}")
        if not isinstance(self.approximate, bool):
            raise ValueError(
                f"{self.kind} approximate must be True or False, got {self.approximate!r}"
            )
        object.__setattr__(self, "color", _color(self.color, f"{self.kind} color"))
        object.__setattr__(self, "phase", _phase(self.phase, f"{self.kind} phase"))

    def n_points(self) -> int:
        return 1

    def phases(self) -> tuple[str, ...] | None:
        """The frame names this shape is on the screen in, as a tuple, or
        None for the whole trial."""
        if self.phase is None:
            return None
        if isinstance(self.phase, str):
            return (self.phase,)
        return self.phase

    def payload(self) -> dict[str, Any]:
        """The shape as the page reads it: plain JSON, its kind first.

        ``color`` and ``phase`` appear only when set; ``phase`` is a string
        when one name was given and a list when a sequence was.
        """
        out: dict[str, Any] = {"kind": self.kind, "role": self.role}
        if self.name is not None:
            out["name"] = self.name
        if self.approximate:
            out["approximate"] = True
        if self.color is not None:
            out["color"] = self.color
        if self.phase is not None:
            out["phase"] = self.phase if isinstance(self.phase, str) else list(self.phase)
        out.update(self._geometry())
        return out

    def _geometry(self) -> dict[str, Any]:  # pragma: no cover - every shape overrides
        raise NotImplementedError


@dataclass(frozen=True)
class Circle(_Shape):
    """A disc or ring: ``center`` (dva) and ``radius`` (dva)."""

    center: Point
    radius: float
    kind = "circle"

    def __post_init__(self) -> None:
        object.__setattr__(self, "center", _point(self.center, "circle center"))
        object.__setattr__(self, "radius", _positive(self.radius, "circle radius"))
        self._check_common()

    def _geometry(self) -> dict[str, Any]:
        return {"center": list(self.center), "radius": self.radius}


@dataclass(frozen=True)
class Rect(_Shape):
    """A rectangle: ``center`` and ``size`` (width, height) in dva, turned
    ``angle_deg`` counter-clockwise about its centre."""

    center: Point
    size: Point
    angle_deg: float = 0.0
    kind = "rect"

    def __post_init__(self) -> None:
        object.__setattr__(self, "center", _point(self.center, "rect center"))
        width, height = _point(self.size, "rect size")
        object.__setattr__(
            self, "size", (_positive(width, "rect width"), _positive(height, "rect height"))
        )
        object.__setattr__(self, "angle_deg", _finite(self.angle_deg, "rect angle_deg"))
        self._check_common()

    def _geometry(self) -> dict[str, Any]:
        return {"center": list(self.center), "size": list(self.size), "angle_deg": self.angle_deg}


@dataclass(frozen=True)
class Line(_Shape):
    """A segment from ``start`` to ``end`` (dva)."""

    start: Point
    end: Point
    kind = "line"

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", _point(self.start, "line start"))
        object.__setattr__(self, "end", _point(self.end, "line end"))
        self._check_common()

    def n_points(self) -> int:
        return 2

    def _geometry(self) -> dict[str, Any]:
        return {"start": list(self.start), "end": list(self.end)}


@dataclass(frozen=True)
class Polygon(_Shape):
    """A closed outline through three or more ``points`` (dva)."""

    points: tuple[Point, ...]
    kind = "polygon"

    def __post_init__(self) -> None:
        object.__setattr__(self, "points", _points(self.points, "polygon points", 3))
        self._check_common()

    def n_points(self) -> int:
        return len(self.points)

    def _geometry(self) -> dict[str, Any]:
        return {"points": [list(p) for p in self.points]}


@dataclass(frozen=True)
class Dots(_Shape):
    """A field of dots of one ``radius`` (dva) at ``points`` (dva)."""

    points: tuple[Point, ...]
    radius: float
    kind = "dots"

    def __post_init__(self) -> None:
        object.__setattr__(self, "points", _points(self.points, "dots points", 1))
        object.__setattr__(self, "radius", _positive(self.radius, "dots radius"))
        self._check_common()

    def n_points(self) -> int:
        return len(self.points)

    def _geometry(self) -> dict[str, Any]:
        return {"points": [list(p) for p in self.points], "radius": self.radius}


@dataclass(frozen=True)
class Label(_Shape):
    """A short ``text`` placed at ``at`` (dva). Annotation by default: a
    label is the operator's, never on the subject's screen."""

    at: Point
    text: str
    role: str = field(default="annotation", kw_only=True)
    kind = "label"

    def __post_init__(self) -> None:
        object.__setattr__(self, "at", _point(self.at, "label at"))
        _text(self.text, "label text")
        self._check_common()

    def _geometry(self) -> dict[str, Any]:
        return {"at": list(self.at), "text": self.text}


@dataclass(frozen=True)
class Text(_Shape):
    """A string drawn on the subject's screen at its true size: ``text``
    centred on ``at`` (dva), its letters ``height_dva`` tall (the height of
    the letter box the stimulus sets, PsychoPy's ``height``). A stimulus by
    default; ``Label`` is for the operator's own notes. One line, at most 80
    characters."""

    at: Point
    text: str
    height_dva: float
    kind = "text"

    def __post_init__(self) -> None:
        object.__setattr__(self, "at", _point(self.at, "text at"))
        _text(self.text, "text text")
        if any(ch in self.text for ch in "\n\r\t"):
            raise ValueError(f"text text must be one line, got {self.text!r}")
        object.__setattr__(self, "height_dva", _positive(self.height_dva, "text height_dva"))
        self._check_common()

    def _geometry(self) -> dict[str, Any]:
        return {"at": list(self.at), "text": self.text, "height_dva": self.height_dva}


Shape = Circle | Rect | Line | Polygon | Dots | Label | Text
SHAPE_TYPES: tuple[type, ...] = (Circle, Rect, Line, Polygon, Dots, Label, Text)


def check_shapes(shapes: object, what: str = "schematic") -> tuple[Shape, ...]:
    """``shapes`` as a tuple, every entry one of this module's shapes, and
    within ``MAX_POINTS`` altogether; a ValueError naming ``what`` otherwise.

    Each shape already checked its own fields when it was built; this checks
    what only the whole list can say.
    """
    if isinstance(shapes, (str, bytes)) or not isinstance(shapes, Sequence):
        raise ValueError(f"{what} must be a sequence of shapes, got {type(shapes).__name__}")
    checked = tuple(shapes)
    for index, shape in enumerate(checked):
        if not isinstance(shape, SHAPE_TYPES):
            raise ValueError(
                f"{what}[{index}] is a {type(shape).__name__}; a schematic holds Circle, Rect, "
                f"Line, Polygon, Dots, Label and Text (alhazen.display.schematic)"
            )
    total = sum(shape.n_points() for shape in checked)
    if total > MAX_POINTS:
        raise ValueError(f"{what} has {total} points altogether; at most {MAX_POINTS}")
    return checked
