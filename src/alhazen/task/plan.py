"""What a task is handed to build a trial, and what it hands back.

These two live here rather than with the session runner because the *task*
layer is what speaks them: ``build_trial`` is a task's method, and the runner
is simply its caller. Keeping them below the session layer is also what lets
``Task`` type its own contract without importing the thing that runs it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from alhazen.config.models import SessionConfig
from alhazen.config.site import Site
from alhazen.core.trial import CircleRegion
from alhazen.data.exposure import ExposureView
from alhazen.display.backend import DisplayBackend
from alhazen.display.schematic import Shape, check_shapes
from alhazen.display.screen import Screen
from alhazen.paradigms.base import Condition
from alhazen.task.choices import (
    Choice,
    Frame,
    Readout,
    StreamItem,
    check_choices,
    check_frames,
    check_readout,
    check_shape_phases,
    check_stream,
)


@dataclass(frozen=True)
class TrialSetup:
    """Everything needed to place and construct one trial: no bus, no
    tracker, no command source.

    It does carry ``display`` — the window — because constructing a
    stimulus needs one (``make_fixation(setup.display, ...)``). That is for
    ``build_trial`` to build stimuli with, and nothing else: drawing and
    flipping are the engine's, and a phase never sees the window (the
    TrialContext does not carry it)."""

    cfg: SessionConfig
    screen: Screen
    display: DisplayBackend
    rng: np.random.Generator
    refresh_rate_hz: float
    trial_index: int
    attempt: int
    condition: Condition
    # The session's recording site (alhazen.config.site; task/site.py), or
    # None for a session that was given none.
    site: Site | None = None
    # What the subject had seen before this session began
    # (``exposure.count(item)``, ``exposure.counts()``; data/exposure.py),
    # for a task that declares presentation events. None for any other.
    exposure: ExposureView | None = None


@dataclass
class TrialPlan:
    """What ``build_trial`` returns. The runner assembles the TrialContext
    from this, so trial records stay uniform across experiments.

    ``schematic`` is optional: the trial's picture for the live monitor's
    Trial view, as shapes in dva (alhazen.display.schematic), drawn exactly
    as given; the plan's regions are added as outlines unless the picture
    carries a shape with role "region" itself. Left None, the session draws
    only the regions, nothing derived from the stimuli (task/schematic.py).
    Checked here, so a malformed one fails at ``build_trial`` rather than as
    a blank picture.

    The rest describe the trial to the operator and change nothing it does
    or records (task/choices.py): ``choices``, the alternatives, matched
    against the row after the trial to say what was chosen and whether it
    was right; ``frames``, the trial's sequence for the filmstrip (a shape's
    ``phase`` must name one of them); ``stream``, the items of a rapid
    stream; ``readout``, a value phases publish live with
    ``ctx.publish_value``; ``result_line``, the line printed under the
    picture, from the trial's row (None, or a callback that fails, gives the
    default line). All optional, all checked here."""

    phases: list[Any]
    stimuli: dict[str, Any] = field(default_factory=dict)
    regions: dict[str, CircleRegion] = field(default_factory=dict)
    record: dict[str, Any] = field(default_factory=dict)
    schematic: Sequence[Shape] | None = None
    choices: Sequence[Choice] | None = None
    frames: Sequence[Frame] | None = None
    stream: Sequence[StreamItem] | None = None
    readout: Readout | None = None
    result_line: Callable[[dict[str, Any]], str | None] | None = None
    response_fields: Sequence[str] = ()

    def __post_init__(self) -> None:
        if (
            isinstance(self.response_fields, (str, bytes))
            or not isinstance(self.response_fields, (list, tuple))
            or any(
                not isinstance(f, str) or not f.strip() or len(f) > 80 for f in self.response_fields
            )
        ):
            raise ValueError(
                "TrialPlan.response_fields must be a sequence of nonempty column names"
            )
        self.response_fields = tuple(dict.fromkeys(self.response_fields))
        if self.schematic is not None:
            self.schematic = check_shapes(self.schematic, "TrialPlan.schematic")
        if self.choices is not None:
            self.choices = check_choices(self.choices, self.regions)
        if self.frames is not None:
            self.frames = check_frames(self.frames)
            if self.schematic is not None:
                check_shape_phases(self.schematic, self.frames)
        if self.stream is not None:
            self.stream = check_stream(self.stream)
        if self.readout is not None:
            self.readout = check_readout(self.readout)
        if self.result_line is not None and not callable(self.result_line):
            raise ValueError(
                f"TrialPlan.result_line must be callable (row -> str), got {self.result_line!r}"
            )


BuildTrial = Callable[[TrialSetup], TrialPlan]
