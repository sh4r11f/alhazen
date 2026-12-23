"""A sequence of pictures from a prepared image set, at fixation.

Each trial is: acquire fixation, then three pictures of the set one after
another, each for a fixed number of frames with a blank between, while gaze
is held on the fixation point. The pictures come from ``imageset/`` (three
synthetic items; ``make_set.py`` is how it was made).

What this example shows of the image-stimulus API:

- every picture is made into a texture when the image stimulus is built,
  before the first trial's frames, and a frame chooses its picture with a
  ``FrameTimeline`` keyframe (``stim.item = "<id>"``), which reads no file;
- each presentation's onset and offset are events queued on the flip that
  shows them, ``STIM_ON`` and ``STIM_OFF``, carrying the shared payload:
  ``item``, ``code``, ``presentation`` and ``role``;
- the task declares its image set (``image_sets``), so session.json records
  the set, the items' codes and whether its statistics are luminance on this
  display;
- the task declares those two events as its presentation events
  (``presentations``), so the session writes ``_presentations.csv``, one row
  per picture that reached the screen, with the same codes: the item set is
  the declared image set, and nothing more is declared;
- the same timeline is what ``--mode movie`` composites and ``--mode demo``
  pages through, so all three show the same pictures.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from alhazen import (
    CircleRegion,
    Condition,
    Duration,
    Model,
    Task,
    TrialPlan,
    TrialSetup,
    outcomes,
)
from alhazen.core.events import EventSchema
from alhazen.data.presentations import PresentationEvents
from alhazen.display.frames import FrameTimeline
from alhazen.paradigms.config import SchedulerConfig
from alhazen.stimuli import (
    ImageSet,
    PaintedDisc,
    SimulatedImageStimulus,
    load_image_set,
    make_image,
    session_item_codes,
    timeline_frames,
)
from alhazen.stimuli.fixation import make_fixation
from alhazen.task import phases
from alhazen.task.schematic_helpers import fixation_mark

HERE = Path(__file__).parent
SET_DIR = HERE / "imageset"


class ImageSequenceParams(Model):
    fix_size_dva: float = 0.3
    fix_window_dva: float = 3.0
    # 128 px on the example rigs, the pictures' own size: one file pixel per
    # screen pixel, so the screen shows the file's values.
    image_size_dva: float = 3.82
    # Whole frames, because a presentation's length is a count of flips.
    # The most the image stimulus may take, textures and loading together.
    # The pictures' sizes come from their headers, so a set over this is
    # refused before one is decoded.
    image_max_mib: float = 64.0
    stimulus_frames: int = 30
    blank_frames: int = 15
    acquire_timeout: Duration = Duration(ms=2000)
    iti: Duration = Duration(ms=500)
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=2)


class ImageSequenceTask(Task):
    name = "image-sequence"
    events = EventSchema(("FIX_ON", "FIX_ACQUIRED", "STIM_ON", "STIM_OFF"))
    outcomes = outcomes(
        VIEWED=dict(completed=True, success=True),
        FIX_BREAK=dict(completed=False),
        NO_FIXATION=dict(completed=False),
    )
    # The session tables one row per picture from these two events.
    presentations = PresentationEvents(onset="STIM_ON", offset="STIM_OFF")
    params_model = ImageSequenceParams

    def __init__(self, params: Any = None) -> None:
        super().__init__(params)
        self._set: ImageSet | None = None
        # The image stimulus, built once per display and reused by every
        # trial: its textures are made before the first trial and never
        # again.
        self._image: Any = None
        self._image_display: Any = None

    @classmethod
    def default_params(cls) -> Path:
        return HERE / "task.yaml"

    def instructions(self) -> str | None:
        return (HERE / "instructions.md").read_text(encoding="utf-8")

    # -- the set -------------------------------------------------------

    def image_set(self) -> ImageSet:
        if self._set is None:
            # Checks every file against the manifest (its checksum and its
            # header) without decoding a picture; pictures are decoded, and
            # checked again, when the image stimulus is built.
            self._set = load_image_set(SET_DIR)
        return self._set

    def image_sets(self) -> list[ImageSet]:
        return [self.image_set()]

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        """One condition per starting item: the three pictures in the set's
        order, rotated, so every picture is shown in every position."""
        ids = list(self.image_set().ids)
        return [
            Condition({"order": " ".join(ids[start:] + ids[:start])}) for start in range(len(ids))
        ]

    # -- the schedule --------------------------------------------------

    def timeline(self, order: list[str]) -> FrameTimeline:
        """The trial's frames: fixation throughout; each picture for
        ``stimulus_frames`` and then ``blank_frames`` of blank. STIM_ON is
        on the flip that first shows a picture and STIM_OFF on the first
        flip without it."""
        params: ImageSequenceParams = self.params  # type: ignore[assignment]
        # The session's codes: the mapping session.json records.
        codes = session_item_codes(self.image_sets())
        shown, blank = params.stimulus_frames, params.blank_frames
        timeline = FrameTimeline(len(order) * (shown + blank))
        # The image first, so the fixation point is drawn over it.
        for position, item in enumerate(order):
            onset = position * (shown + blank)
            payload = {
                "item": item,
                "code": codes[item],
                "presentation": position + 1,
                "role": "test",
            }
            timeline.at(onset, "image", "item", item)
            timeline.show("image", onset, onset + shown)
            timeline.event(onset, "STIM_ON", payload)
            timeline.event(onset + shown, "STIM_OFF", payload)
        timeline.show("fixation", 0)
        return timeline

    def _image_for(self, setup: TrialSetup) -> Any:
        if self._image is None or self._image_display is not setup.display:
            params: ImageSequenceParams = self.params  # type: ignore[assignment]
            # A prepared set: refuse a size that would resample it, because
            # its recorded mean and contrast are of the files' pixels.
            self._image = make_image(
                setup.display,
                setup.screen,
                self.image_set(),
                params.image_size_dva,
                resample="refuse",
                max_bytes=int(params.image_max_mib * 2**20),
            )
            self._image_display = setup.display
        return self._image

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        params: ImageSequenceParams = self.params  # type: ignore[assignment]
        hz = setup.refresh_rate_hz
        order = str(setup.condition.params["order"]).split()
        image = self._image_for(setup)
        return TrialPlan(
            phases=[
                phases.AcquireFixation(
                    timeout_s=params.acquire_timeout.seconds(hz),
                    on_timeout=self.outcomes["NO_FIXATION"],
                ),
                phases.FrameSequence(
                    self.timeline(order),
                    then=self.outcomes["VIEWED"],
                    on_break=self.outcomes["FIX_BREAK"],
                    hold_region="fixation",
                ),
            ],
            stimuli={
                "fixation": make_fixation(setup.display, setup.screen, params.fix_size_dva),
                "image": image,
            },
            regions={
                "fixation": CircleRegion((0.0, 0.0), setup.screen.deg2px(params.fix_window_dva))
            },
            record={"order": " ".join(order), "image_scale": image.scale},
            schematic=(
                image.schematic(name="image"),
                *fixation_mark(size_dva=params.fix_size_dva),
            ),
        )

    # -- the other modes -----------------------------------------------

    def demo_views(self, setup: Any) -> list[Any]:
        """One view per picture, on the real window at session size."""
        from alhazen.modes.demo import DemoView

        params: ImageSequenceParams = self.params  # type: ignore[assignment]
        image = make_image(setup.display, setup.screen, self.image_set(), params.image_size_dva)
        fixation = make_fixation(setup.display, setup.screen, params.fix_size_dva)

        def view(item: str) -> Any:
            def draw(elapsed: float) -> None:
                image.item = item
                image.draw()
                fixation.draw()

            entry = self.image_set().item(item)
            return DemoView(name=item, caption=entry.notes or entry.class_, draw=draw)

        return [view(item) for item in image.ids]

    def movie_clips(self, setup: Any) -> list[Any]:
        """The trial's frames, composited from the set's own pixels."""
        from alhazen.modes.movie import MovieClip

        params: ImageSequenceParams = self.params  # type: ignore[assignment]
        order = list(self.image_set().ids)

        def frames() -> Any:
            stimuli = {
                "image": SimulatedImageStimulus(
                    setup.screen, self.image_set(), params.image_size_dva
                ),
                "fixation": PaintedDisc(setup.screen, params.fix_size_dva),
            }
            r, g, b = setup.background_color
            return timeline_frames(
                self.timeline(order),
                stimuli,
                setup.screen,
                background=((r + 1) / 2, (g + 1) / 2, (b + 1) / 2),
            )

        return [MovieClip(name="sequence", frames=frames, label=" , ".join(order))]

    def simulation(self, seed: int) -> Any:
        from alhazen.devices.automated import AutomatedGazeTracker
        from alhazen.modes.simulation import Simulation

        return Simulation(
            tracker=AutomatedGazeTracker(),
            describe={"seed": seed, "source": "alhazen.devices.automated"},
        )
