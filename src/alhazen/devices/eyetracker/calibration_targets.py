"""The calibration target: what it looks like, how it moves, which picture.

A calibration shows one target at a time and the subject looks at it. Two
choices decide what that target is (``eyetracker.calibration_target``,
config/models.py ``CalibrationTargetConfig``), independent of each other and
of everything else about the calibration:

- **appearance**: the standard disc with a hole, a picture chosen by name, or
  a random picture from a set (alhazen's calibration pictures, package data
  under ``src/alhazen/calibration_images/``);
- **motion**: still; pulsating — swelling and shrinking smoothly about a
  centre that never moves; or with a thin ring around a target that is
  itself drawn still: one that closes in on it again and again
  (``ring_shrink``), or one that swells out from its edge and comes back
  with a knock, until the target is fixated (``ring_knock``).

Neither changes where a target goes, how many there are, how long one stays
up, how gaze is sampled on it or how the fit is made: the EyeLink's Host PC
and the TRACKPixx3 walk (viewpixx.py) still decide all of that, and call in
here only to draw.

What lives here, so the two backends draw a target one way:

- pure decisions, testable with nothing installed: the pulse's size at a
  given time (:func:`pulse_scale`), a ring's (:func:`ring_shrink_scale`,
  :func:`ring_knock_scale`, :func:`knocks_due`), the knock's samples
  (:func:`knock_waveform`), the drawn size in px, whether the largest
  target fits the screen at the outermost calibration point
  (:func:`check_fits`), and the order pictures are dealt in
  (:class:`PictureDeck`);
- the per-tracker state (:class:`CalibrationTargets`): the decoded pictures,
  loaded and checked once before any calibration, and the record of every
  target shown, which the calibration's result carries;
- the drawing (:class:`TargetPresenter`), handed PsychoPy's ``visual`` module
  and the window by the backend that owns them, as the rest of the
  calibration drawing is.

**Timing.** The pulse and the rings are functions of the time since the target appeared,
read from the session clock on every draw — never a count of frames or a
scale nudged each frame — so the same rate holds at any refresh rate, and a
late frame shows the size that belongs to its moment rather than pushing the
cycle back.
"""

from __future__ import annotations

import io
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from alhazen.config.calibration_images import catalog, image_names, verified_bytes
from alhazen.config.models import (
    RING_MOTIONS,
    STANDARD_TARGET_COLOR,
    STANDARD_TARGET_DIAMETER_PX,
    CalibrationPulseConfig,
    CalibrationRingKnockConfig,
    CalibrationRingShrinkConfig,
    CalibrationTargetConfig,
)
from alhazen.core.rng import resolve_seed
from alhazen.devices.eyetracker.protocol import STOPPED_ACCEPTED, TargetShown
from alhazen.display.screen import Screen
from alhazen.errors import ConfigError, TrackerError

log = logging.getLogger(__name__)

# The standard target: a disc 24 px across with a hole a third of that, so
# the subject has an unambiguous point to look at rather than a blob's
# centre. The size both backends have always drawn it at.
STANDARD_HOLE_FRACTION = 1.0 / 3.0


def pulse_scale(elapsed_s: float, pulse: CalibrationPulseConfig) -> float:
    """The target's size, as a multiple of its still size, ``elapsed_s``
    after it appeared.

    A raised cosine: ``min_scale`` at onset, ``max_scale`` half a cycle
    later, back to ``min_scale`` at a whole cycle, with no jump anywhere (its
    rate of change is zero at both ends). Before onset (a clock read a hair
    early) it is the onset size.
    """
    t = max(elapsed_s, 0.0)
    swing = (1.0 - math.cos(2.0 * math.pi * pulse.rate_hz * t)) / 2.0
    return pulse.min_scale + (pulse.max_scale - pulse.min_scale) * swing


def ring_shrink_scale(elapsed_s: float, ring: CalibrationRingShrinkConfig) -> float:
    """The shrinking ring's diameter, as a multiple of the target's size,
    ``elapsed_s`` after the target appeared.

    A sawtooth: ``start_scale`` at onset, down to ``end_scale`` at a steady
    speed over one cycle, then ``start_scale`` again. Before onset it is the
    onset size.
    """
    phase = (max(elapsed_s, 0.0) * ring.rate_hz) % 1.0
    return ring.start_scale - (ring.start_scale - ring.end_scale) * phase


def ring_knock_scale(elapsed_s: float, ring: CalibrationRingKnockConfig) -> float:
    """The knocking ring's diameter, as a multiple of the target's size,
    ``elapsed_s`` after the target appeared.

    A raised cosine: 1 (the target's edge) at onset, ``max_scale`` half a
    cycle later, back to 1 at a whole cycle, where the knock sounds
    (:func:`knocks_due`).
    """
    t = max(elapsed_s, 0.0)
    swing = (1.0 - math.cos(2.0 * math.pi * ring.rate_hz * t)) / 2.0
    return 1.0 + (ring.max_scale - 1.0) * swing


def knocks_due(elapsed_s: float, ring: CalibrationRingKnockConfig) -> int:
    """How many times the knocking ring has come back to the target
    ``elapsed_s`` after the target appeared: the whole cycles completed. A
    knock is played when this count goes up, so a late frame knocks once, at
    its own moment, and never twice for one return."""
    return int(math.floor(max(elapsed_s, 0.0) * ring.rate_hz + 1e-9))


# The knock: a wood-block-like tap, generated here as the calibration beeps
# are (calibration.py), so alhazen ships no sound file. A low tone that dies
# away within tens of ms, with a few ms of noise at its start for the click.
KNOCK_SAMPLE_RATE = 44100
KNOCK_SECONDS = 0.06
KNOCK_TONE_HZ = 220.0
KNOCK_TONE_DECAY_S = 0.012
KNOCK_CLICK_DECAY_S = 0.0015
KNOCK_CLICK_LEVEL = 0.5
# The noise is the same in every session: a fixed seed of its own, never a
# draw from a session stream.
_KNOCK_NOISE_SEED = 0


def knock_waveform(
    sample_rate: int = KNOCK_SAMPLE_RATE, seconds: float = KNOCK_SECONDS
) -> np.ndarray:
    """The knock's samples: mono, float32, peak 1, ``seconds`` long.

    ``sin(2*pi*f*t) * exp(-t/tau_tone)`` plus ``noise * exp(-t/tau_click)``,
    scaled to a peak of 1 and faded to zero over its last millisecond so it
    ends without a click of its own.
    """
    n = max(int(round(sample_rate * seconds)), 2)
    t = np.arange(n) / float(sample_rate)
    tone = np.sin(2.0 * np.pi * KNOCK_TONE_HZ * t) * np.exp(-t / KNOCK_TONE_DECAY_S)
    noise = np.random.default_rng(_KNOCK_NOISE_SEED).uniform(-1.0, 1.0, n)
    click = KNOCK_CLICK_LEVEL * noise * np.exp(-t / KNOCK_CLICK_DECAY_S)
    wave = tone + click
    fade = min(max(int(sample_rate * 0.001), 1), n)
    wave[-fade:] *= np.linspace(1.0, 0.0, fade)
    peak = float(np.max(np.abs(wave)))
    return (wave / peak).astype(np.float32) if peak > 0 else wave.astype(np.float32)


def _psychopy_knock(samples: np.ndarray, volume: float) -> Any:
    from psychopy import sound

    stereo = np.column_stack([samples, samples])
    return sound.Sound(value=stereo, sampleRate=KNOCK_SAMPLE_RATE, volume=volume)


class KnockSound:
    """The knock, built once and played many times.

    The sound is made here — when a procedure makes its presenter, before any
    target is up — so a frame that knocks only starts a sound that exists. A
    knock is a convenience, not data: a machine with no working audio still
    calibrates. A failure to build or to play is logged once, and every later
    knock is silent.

    ``make_sound(samples, volume)`` returns something with ``play()`` (and
    optionally ``stop()``); the default makes a ``psychopy.sound.Sound``.
    """

    def __init__(
        self, volume: float, make_sound: Callable[[np.ndarray, float], Any] | None = None
    ) -> None:
        self._sound: Any = None
        self.failed = False
        try:
            make = make_sound if make_sound is not None else _psychopy_knock
            self._sound = make(knock_waveform(), float(volume))
        except Exception:
            self._fail()

    def _fail(self) -> None:
        self._sound = None
        if not self.failed:
            self.failed = True
            log.warning(
                "the calibration target's knock is unavailable on this machine; the ring "
                "runs silently",
                exc_info=True,
            )

    def play(self) -> None:
        if self._sound is None:
            return
        try:
            # A knock still sounding (a cycle shorter than the knock) is cut
            # for the next one.
            stop = getattr(self._sound, "stop", None)
            if stop is not None:
                stop()
            self._sound.play()
        except Exception:
            self._fail()


def picture_size_px(
    name: str, config: CalibrationTargetConfig, screen: Screen
) -> tuple[float, float]:
    """A picture's still size in px: its longer side ``image_size_dva``, the
    other side in proportion, so the picture is never stretched."""
    image = catalog()[name]
    longer = screen.size2px(config.image_size_dva)
    if image.width_px >= image.height_px:
        return longer, longer * image.height_px / image.width_px
    return longer * image.width_px / image.height_px, longer


def largest_extent_px(config: CalibrationTargetConfig, screen: Screen) -> float:
    """The widest the target is ever drawn, in px, on either axis: the still
    size times the pulse's ``max_scale`` (times 1 when still), or the ring
    at its widest with its line."""
    still = (
        config.dot_size_px
        if config.appearance == "standard"
        else screen.size2px(config.image_size_dva)
    )
    if config.motion == "ring_shrink":
        ring = config.ring_shrink
        return still * ring.start_scale + ring_line_px(ring.line_width_dva, screen)
    if config.motion == "ring_knock":
        knock = config.ring_knock
        return still * knock.max_scale + ring_line_px(knock.line_width_dva, screen)
    return still * (config.pulse.max_scale if config.motion == "pulse" else 1.0)


def ring_line_px(line_width_dva: float, screen: Screen) -> float:
    """A ring's line width in px: its width in degrees on this screen, and
    never under one px."""
    return max(float(screen.size2px(line_width_dva)), 1.0)


def check_fits(config: CalibrationTargetConfig, screen: Screen, area: float) -> None:
    """Refuse a target that would be cut off by the screen edge at the
    outermost calibration point, at its largest.

    The outermost points sit ``area`` of the way from the centre to each edge
    — on every layout, both backends' (the EyeLink's ``calibration_area_
    proportion``, viewpixx.calibration_targets) — so the room left for half a
    target is the rest of the way. Checked before a calibration can start,
    where the fix is a number in the rig file, not with a subject waiting.
    The standard still target is not checked: it is what calibration has
    always drawn, and it is drawn as it always was.
    """
    if config.is_default:
        return
    half = largest_extent_px(config, screen) / 2.0
    room_x = screen.width_px / 2.0 * (1.0 - area)
    room_y = screen.height_px / 2.0 * (1.0 - area)
    room = min(room_x, room_y)
    if half > room:
        largest_area = 1.0 - half / (min(screen.width_px, screen.height_px) / 2.0)
        raise TrackerError(
            f"the calibration target ({config.describe()}) is up to {2 * half:.0f} px across, "
            f"and with calibration_area {area:g} the outermost targets leave only "
            f"{2 * room:.0f} px to the screen edge: it would be cut off there. Make the "
            f"target smaller (dot_size_px, image_size_dva, pulse.max_scale, the ring's "
            f"scale) or set "
            f"calibration_area to at most {max(largest_area, 0.0):.2f}."
        )


class PictureDeck:
    """Which picture each target shows, in turn.

    ``listed``: the names in their order, round and round — a chosen set.
    ``shuffled``: a deck of the names shuffled by ``rng`` and dealt without
    replacement, shuffled again when it runs out; when a new deck would start
    with the picture just shown, that card is swapped to the bottom, so no
    picture shows twice in a row unless the deck holds one. One draw of the
    generator per deck, so the sequence is fixed by the generator's seed and
    how many pictures were dealt.
    """

    def __init__(
        self,
        names: Sequence[str],
        order: str,
        rng: np.random.Generator | None = None,
    ) -> None:
        if not names:
            raise ConfigError("a calibration picture deck needs at least one picture")
        if order not in ("listed", "shuffled"):
            raise ValueError(f"unknown picture order {order!r}")
        if order == "shuffled" and rng is None:
            raise ValueError("a shuffled picture deck needs its random generator")
        self._names = tuple(names)
        self._order = order
        self._rng = rng
        self._deck: list[str] = []
        self._last: str | None = None

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def deal(self) -> str:
        if not self._deck:
            self._deck = self._new_deck()
        name = self._deck.pop(0)
        self._last = name
        return name

    def _new_deck(self) -> list[str]:
        if self._order == "listed":
            return list(self._names)
        assert self._rng is not None  # __init__ checked
        deck = [self._names[i] for i in self._rng.permutation(len(self._names))]
        if len(deck) > 1 and deck[0] == self._last:
            deck.append(deck.pop(0))
        return deck


def decode_picture(name: str) -> Any:
    """A shipped picture as a PIL image, checked: its bytes against the
    manifest, its mode (RGBA — the transparency is the picture's outline) and
    its pixel size against what the manifest records. Every failure is a
    TrackerError naming the picture, raised before a calibration starts."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as e:
        raise TrackerError(
            "calibration pictures need Pillow, which PsychoPy installs; this Python has "
            "neither. Update alhazen-vision (PsychoPy comes with it from 3.8.15), or use "
            "`appearance: standard`."
        ) from e
    try:
        data = verified_bytes(name)
    except ConfigError as e:
        raise TrackerError(str(e)) from e
    expected = catalog()[name]
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as opened:
            opened.load()
            picture = opened.copy()
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise TrackerError(f"calibration picture {name!r} cannot be decoded: {e}") from e
    if picture.mode != "RGBA":
        raise TrackerError(
            f"calibration picture {name!r} is {picture.mode}, not RGBA: without its "
            "transparency it would be drawn as a square"
        )
    if picture.size != (expected.width_px, expected.height_px):
        raise TrackerError(
            f"calibration picture {name!r} is {picture.size[0]}x{picture.size[1]} px, not the "
            f"{expected.width_px}x{expected.height_px} px its manifest records"
        )
    return picture


class CalibrationTargets:
    """One tracker's calibration targets, for the whole session.

    Holds the decoded pictures (loaded once, by :meth:`prepare`, before any
    calibration and outside any frame), the picture deck — which carries on
    from one calibration to the next, so a recalibration does not restart
    the sequence — and the record of every target shown.

    ``rng`` is the session's ``calibration_target`` stream (core/rng.py),
    used only for ``random_images``; the session hands it over with
    :meth:`use_rng` once its seed is resolved. A tracker built outside a
    session (a test, check-rig) gets none, and a random deck then draws a seed
    of its own at the first deal, logged and kept in :attr:`seed_note`.
    """

    def __init__(
        self, config: CalibrationTargetConfig, rng: np.random.Generator | None = None
    ) -> None:
        self.config = config
        self.seed_note = "session seed, stream calibration_target"
        self._rng = rng
        self._deck: PictureDeck | None = None
        if config.appearance == "images":
            self._pool: tuple[str, ...] = tuple(config.images)
        elif config.appearance == "random_images":
            self._pool = tuple(config.images) or image_names()
        else:
            self._pool = ()
        self._pictures: dict[str, Any] = {}
        self._shown: list[TargetShown] = []
        self._procedure_start = 0
        # The knock of ``motion: ring_knock``, built at the first presenter
        # and kept for the session; None when the target does not knock.
        self._knock: KnockSound | None = None
        self._knock_built = False

    def use_rng(self, rng: np.random.Generator) -> None:
        """Deal a random order from ``rng`` (the session's stream), which a
        session hands over once it has resolved its seed. Refused once a
        picture has been dealt: the order is then already someone else's."""
        if self._deck is not None:
            raise RuntimeError("the calibration pictures have already been dealt")
        self._rng = rng

    def _dealer(self) -> PictureDeck | None:
        """The deck, made at the first deal: a random one from the session
        stream, or — for a tracker built outside a session (a test,
        check-rig) — from a seed of its own, logged and named in
        :attr:`seed_note`."""
        if self._deck is None and self._pool:
            if self.config.appearance == "images":
                self._deck = PictureDeck(self._pool, "listed")
            else:
                if self._rng is None:
                    seed = resolve_seed(None)
                    self._rng = np.random.default_rng(seed)
                    self.seed_note = f"own seed {seed} (no session seed was given)"
                    log.info("calibration pictures: no session stream; dealing with seed %d", seed)
                self._deck = PictureDeck(self._pool, "shuffled", self._rng)
        return self._deck

    @property
    def pool(self) -> tuple[str, ...]:
        """The pictures this target can show; empty for the standard one."""
        return self._pool

    def prepare(self, screen: Screen, area: float) -> None:
        """Check the target fits the screen and decode every picture it may
        show, raising TrackerError for the first that cannot be. Called when
        the tracker is configured; idempotent."""
        check_fits(self.config, screen, area)
        for name in self.pool:
            if name not in self._pictures:
                self._pictures[name] = decode_picture(name)

    def picture(self, name: str) -> Any:
        if name not in self._pictures:
            raise TrackerError(
                f"calibration picture {name!r} was not loaded before the calibration; the "
                "tracker's configure() prepares them"
            )
        return self._pictures[name]

    def next_picture(self) -> str | None:
        deck = self._dealer()
        return deck.deal() if deck is not None else None

    def record(
        self,
        target_px: tuple[float, float],
        image: str | None,
        t: float,
        *,
        new_picture: bool = False,
    ) -> TargetShown:
        shown = TargetShown(
            len(self._shown) + 1,
            (float(target_px[0]), float(target_px[1])),
            image,
            t,
            new_picture=new_picture,
        )
        self._shown.append(shown)
        return shown

    def motion_stopped(self, t: float, by: str = STOPPED_ACCEPTED) -> None:
        """The ring of the target now up stopped at ``t``, and what stopped
        it: kept with its record (``TargetShown.motion_stopped_t``,
        ``motion_stopped_by``)."""
        if len(self._shown) > self._procedure_start:
            self._shown[-1] = replace(
                self._shown[-1], motion_stopped_t=float(t), motion_stopped_by=by
            )

    def skipped(self) -> None:
        """The walk left the target now up without accepting it."""
        if len(self._shown) > self._procedure_start:
            self._shown[-1] = replace(self._shown[-1], skipped=True)

    @property
    def knock(self) -> KnockSound | None:
        """The knock a ``ring_knock`` target plays, built once (here, outside
        any frame); None for a target that does not knock."""
        if not self._knock_built:
            self._knock_built = True
            ring = self.config.ring_knock
            if self.config.motion == "ring_knock" and ring.knock and ring.knock_volume > 0:
                self._knock = KnockSound(ring.knock_volume)
        return self._knock

    @knock.setter
    def knock(self, sound: KnockSound | None) -> None:
        self._knock, self._knock_built = sound, True

    def sampled(self, scale: float) -> None:
        """The target now up was sampled while drawn at ``scale`` times its
        still size: kept with its record (``TargetShown.sample_scale``). A
        target sampled again keeps the last."""
        if self._shown:
            self._shown[-1] = replace(self._shown[-1], sample_scale=float(scale))

    def begin_procedure(self) -> None:
        """Mark where a calibration starts, so its result carries only its
        own targets (:meth:`shown_since_begin`)."""
        self._procedure_start = len(self._shown)

    def shown_since_begin(self) -> tuple[TargetShown, ...]:
        return tuple(self._shown[self._procedure_start :])

    @property
    def style(self) -> str:
        """The target in words, with where a random order came from."""
        text = self.config.describe()
        if self.config.appearance == "random_images":
            text += f"; order from the {self.seed_note}"
        return text

    def presenter(
        self, visual: Any, window: Any, screen: Screen, now: Callable[[], float]
    ) -> TargetPresenter:
        return TargetPresenter(self, visual, window, screen, now)


class TargetPresenter:
    """Draws the calibration target into one window, for one procedure.

    ``show(pos)`` puts up a new target — the next picture, if it shows
    pictures — and starts its pulse or ring; ``draw()`` draws it at the size
    the session clock says (no flip: the caller flips, as it always has);
    ``hide()`` takes it down. Showing the same position again while it is up
    keeps the target, picture and pulse as they are: one target, one picture.

    A ring (``motion: ring_shrink`` or ``ring_knock``) is drawn around a
    target that is itself drawn still. ``ring_scale()`` is its size now, or
    None when none is drawn. A knocking ring plays its knock from ``draw()``
    each time it is back on the target, and ``stop_motion()`` ends ring and
    knock for the target up (the walk calls it when the target is fixated or
    accepted), recording when. ``new_picture()`` puts the deck's next
    picture on the target up, and ``skipped()`` marks it as left unaccepted.

    A pulsating target is sampled small, as VPixx's own calibration shrinks
    each target before it takes the sample, so the eye is on its centre:
    ``to_minimum_s()`` is how long until the pulse is next at its minimum
    size, ``hold_minimum()`` keeps it there (every ``draw()`` is then at
    ``min_scale``) until the next target is shown or ``release()`` starts
    the pulse again from that size, and ``sampled()`` records the size last
    drawn. For a still target and a still picture the first is 0, the next
    two do nothing, and the size recorded is 1.

    Every stimulus is made here, when the procedure starts — each picture's
    texture uploaded once — so a frame only moves and resizes what exists.
    """

    def __init__(
        self,
        targets: CalibrationTargets,
        visual: Any,
        window: Any,
        screen: Screen,
        now: Callable[[], float],
    ) -> None:
        self._targets = targets
        self._config = targets.config
        self._now = now
        self._window = window
        self._pos: tuple[float, float] | None = None
        self._image: str | None = None
        self._onset = 0.0
        self._held = False
        self._drawn_scale = 1.0
        # The ring: its stimulus, the px size of the target it surrounds
        # (the dot's diameter, a picture's longer side), when it stopped for
        # the target up, how many knocks that target has had, and whether
        # the last draw drew it (a stopped ring needs one more frame to go).
        self._ring: Any = None
        self._ring_base_px = 0.0
        self._stopped_at: float | None = None
        self._knocks = 0
        self._ring_drawn = False
        self._knock = targets.knock
        self._outer: Any = None
        self._inner: Any = None
        self._stims: dict[str, Any] = {}
        self._sizes: dict[str, tuple[float, float]] = {}
        hex_color = self._config.dot_color
        rgb = tuple(int(hex_color[i : i + 2], 16) / 127.5 - 1.0 for i in (1, 3, 5))
        if hex_color.lower() == STANDARD_TARGET_COLOR and (
            sum(
                channel * weight
                for channel, weight in zip(window.color, (0.2126, 0.7152, 0.0722), strict=True)
            )
            < -0.5
        ):
            rgb = (1.0, 1.0, 1.0)
        if self._config.appearance == "standard":
            radius = self._config.dot_size_px / 2.0
            self._outer = visual.Circle(
                window,
                radius=radius,
                units="pix",
                fillColor=rgb,
                lineColor=rgb,
            )
            self._inner = visual.Circle(
                window,
                radius=radius * STANDARD_HOLE_FRACTION,
                units="pix",
                fillColor=window.color,
                lineColor=window.color,
            )
        else:
            for name in targets.pool:
                size = picture_size_px(name, self._config, screen)
                self._sizes[name] = size
                self._stims[name] = visual.ImageStim(
                    window,
                    image=targets.picture(name),
                    units="pix",
                    size=size,
                    # Smooth resampling for a picture being resized every
                    # frame; the camera image (calibration.py) is the one
                    # thing drawn with nearest-neighbour.
                    interpolate=True,
                )
        if self._config.motion in RING_MOTIONS:
            block = (
                self._config.ring_shrink
                if self._config.motion == "ring_shrink"
                else self._config.ring_knock
            )
            if self._config.appearance == "standard":
                self._ring_base_px = self._config.dot_size_px
            else:
                self._ring_base_px = float(screen.size2px(self._config.image_size_dva))
            self._ring = visual.Circle(
                window,
                radius=self._ring_base_px / 2.0,
                edges=128,
                units="pix",
                fillColor=None,
                lineColor=rgb,
                lineWidth=ring_line_px(block.line_width_dva, screen),
            )

    @property
    def showing(self) -> bool:
        return self._pos is not None

    @property
    def animated(self) -> bool:
        """Whether the target changes between frames (it must be redrawn):
        a pulsating one, one with a ring running, and one whose ring has
        stopped but is still on screen from the last draw."""
        if self._pos is None:
            return False
        return self._config.motion == "pulse" or self._ring_runs() or self._ring_drawn

    @property
    def stops(self) -> bool:
        """Whether the target up has a ring that ``stop_motion()`` would stop."""
        return self._config.motion == "ring_knock" and self._ring_runs()

    def _ring_runs(self) -> bool:
        return self._ring is not None and self._pos is not None and self._stopped_at is None

    @property
    def settles(self) -> bool:
        """Whether the target is brought to its minimum size for the sample:
        the standard target while it pulsates. A picture is sampled at the
        size it has, pulsating or not."""
        return self._config.motion == "pulse" and self._pos is not None and self._image is None

    @property
    def image(self) -> str | None:
        return self._image

    def show(self, pos: tuple[float, float]) -> None:
        if self._pos is not None and tuple(pos) == self._pos:
            return
        self._pos = (float(pos[0]), float(pos[1]))
        self._image = self._targets.next_picture()
        self._onset = self._now()
        self._held = False
        self._stopped_at = None
        self._knocks = 0
        self._targets.record(self._pos, self._image, self._onset)

    def hide(self) -> None:
        self._pos = None
        self._image = None
        self._held = False
        self._ring_drawn = False

    def new_picture(self) -> bool:
        """Put the deck's next picture on the target now up, where it is:
        nothing else about the target changes (its pulse or ring carries
        on). The replacement is recorded as a target shown, marked
        ``new_picture``. False, and nothing done, when no target is up or the
        target is not a picture."""
        if self._pos is None or self._image is None:
            return False
        self._image = self._targets.next_picture()
        self._targets.record(self._pos, self._image, self._now(), new_picture=True)
        return True

    def skipped(self) -> None:
        """The walk is leaving the target up without accepting it."""
        if self._pos is not None:
            self._targets.skipped()

    def stop_motion(self, by: str = STOPPED_ACCEPTED) -> bool:
        """End the knocking ring, and its knock, for the target now up.
        ``by`` says why: gaze was seen on it (``on_target``), it was taken
        (``accepted``), or the tracker took it down (``ended``). The time
        and the reason are recorded with the target. False when there was
        nothing to stop (another motion, no target, already stopped)."""
        if not self.stops:
            return False
        self._stopped_at = self._now()
        self._targets.motion_stopped(self._stopped_at, by)
        return True

    def ring_scale(self) -> float | None:
        """The ring's diameter now, as a multiple of the target's size; None
        when no ring is drawn (another motion, no target, a stopped ring)."""
        if not self._ring_runs():
            return None
        elapsed = self._now() - self._onset
        if self._config.motion == "ring_shrink":
            return ring_shrink_scale(elapsed, self._config.ring_shrink)
        return ring_knock_scale(elapsed, self._config.ring_knock)

    def scale(self) -> float:
        if self._config.motion != "pulse":
            return 1.0
        if self._held:
            return self._config.pulse.min_scale
        return pulse_scale(self._now() - self._onset, self._config.pulse)

    def to_minimum_s(self) -> float:
        """How long until the pulse is next at its minimum size: under one
        pulse period, and 0 for a target that does not pulsate, one already
        held, and one at its minimum now."""
        if not self.settles or self._held:
            return 0.0
        period = 1.0 / self._config.pulse.rate_hz
        phase = max(self._now() - self._onset, 0.0) % period
        return 0.0 if phase < 1e-9 or period - phase < 1e-9 else period - phase

    def hold_minimum(self) -> None:
        """Keep a pulsating target at its minimum size from the next draw."""
        if self.settles:
            self._held = True

    def release(self) -> None:
        """Let a held target pulsate again, from its minimum size."""
        if self._held:
            self._held = False
            self._onset = self._now()

    def sampled(self) -> None:
        """The device sampled the target as last drawn: record that size."""
        self._targets.sampled(self._drawn_scale)

    def draw(self) -> None:
        if self._pos is None:
            return
        scale = self._drawn_scale = self.scale()
        if self._image is None:
            self._outer.pos = self._inner.pos = self._pos
            if self._config.motion == "pulse":
                radius = self._config.dot_size_px / 2.0 * scale
                self._outer.radius = radius
                self._inner.radius = radius * STANDARD_HOLE_FRACTION
            self._outer.draw()
            self._inner.draw()
        else:
            stim = self._stims[self._image]
            width, height = self._sizes[self._image]
            stim.pos = self._pos
            stim.size = (width * scale, height * scale)
            stim.draw()
        self._draw_ring()

    def _draw_ring(self) -> None:
        ring_scale = self.ring_scale()
        self._ring_drawn = ring_scale is not None
        if ring_scale is None:
            return
        self._ring.pos = self._pos
        self._ring.radius = self._ring_base_px / 2.0 * ring_scale
        self._ring.draw()
        if self._config.motion == "ring_knock":
            due = knocks_due(self._now() - self._onset, self._config.ring_knock)
            if due > self._knocks:
                self._knocks = due
                if self._knock is not None:
                    self._knock.play()


__all__ = [
    "STANDARD_TARGET_DIAMETER_PX",
    "CalibrationTargets",
    "KnockSound",
    "PictureDeck",
    "TargetPresenter",
    "check_fits",
    "decode_picture",
    "largest_extent_px",
    "picture_size_px",
    "knock_waveform",
    "knocks_due",
    "pulse_scale",
    "ring_knock_scale",
    "ring_line_px",
    "ring_shrink_scale",
]
