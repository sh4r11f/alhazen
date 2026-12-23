"""ImageStimulus: one of a set of bitmaps, all made into textures beforehand.

Follows the fixation point's template: degrees in, pixels once through
``Screen``, the renderer imported lazily inside construction, and a factory
(:func:`make_image`) that hands the simulated backend a stand-in.

What it is for is a sequence of pictures inside a trial. Every item of the
set is read, verified, resampled if it has to be and turned into a texture
when the stimulus is constructed, which is before the trial's first frame.
Choosing the picture for the next frame is ``stim.item = "<id>"`` (so
``FrameTimeline.at(frame, key, "item", id)`` works), and that is a
dictionary lookup: no file is read, nothing is decoded and no texture is
uploaded inside the frame loop.

**Size and position.** ``size_dva`` is the picture's longer side as a
centred full width (``Screen.size2px``); the other side follows the
picture's aspect. ``pos_dva`` is its centre, each coordinate from the screen
centre along its own axis (``Screen.deg2px``). Both are converted once, the
rectangle is snapped to whole pixels, and a rectangle that would leave the
screen is refused at construction.

**Pixels.** A picture is drawn one texture pixel per screen pixel, without
interpolation. When the drawn size is the file's own size the screen shows
the file's values exactly. When it is not, the picture is resampled once,
on the CPU, at construction (so the stand-in and the window show the same
pixels), and the factor is recorded; resampling changes the statistics the
set's manifest records, so a set whose statistics matter is prepared at the
size it is drawn (docs/image-stimuli.md). An upscale beyond ``max_upscale``
is warned about.

**Order of work.** Construction plans before it loads. Each item's size
is taken from its file's header (or its array's shape), and from those alone
the geometry, the off-screen refusal, the single-input ceiling
(``max_source_px``) and the memory budget (``max_bytes``) are decided: a set
that is refused has had nothing decoded. Then the items are loaded one at a
time: read, verified against the manifest, decoded from the verified bytes,
resampled if they have to be, and only the drawn-size array kept. The
file-size picture of an item is released before the next is read, so
showing a large set small never holds the set at its files' size.

**Memory.** Construction time and the bytes the textures take are reported
(``report()``, and one log line). The budget covers what is kept (the
drawn-size arrays and textures of every item) plus the most that loading a
single item needs on top. What is counted is in :data:`MEMORY_LIMITS`.

**Statistics.** A prepared set's manifest describes the files' pixels. A
set drawn at another size is resampled, and its pixels then have other
statistics. For a set that records preparation settings this is never
silent: ``resample="warn"`` (the default) logs a warning, ``"refuse"``
refuses, naming the size that draws the files as they are, and the set
notes the stimulus's geometry and its draw calls for session.json. ``size_dva=None`` draws the files
at their own size.
"""

from __future__ import annotations

import logging
import time as _time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Protocol, runtime_checkable

import numpy as np

from alhazen.display.backend import DisplayBackend
from alhazen.display.frames import FrameTimeline
from alhazen.display.schematic import Rect
from alhazen.display.screen import Screen
from alhazen.errors import ConfigError
from alhazen.stimuli.imageset import ITEM_ID_PATTERN, ImageSet

log = logging.getLogger(__name__)

# Bytes per pixel of one item. Host: the uint8 RGB array alhazen keeps (it is
# what the stand-in draws and what a movie frame is composited from). On a
# real window PsychoPy is handed an 8-bit RGB image per item and makes an
# RGBA8 texture and a pixel-unpack buffer of the same size from it
# (psychopy.visual.basevisual, _createTexture), and keeps the image.
HOST_BYTES_PER_PIXEL = 3
WINDOW_HOST_BYTES_PER_PIXEL = 3
TEXTURE_BYTES_PER_PIXEL = 4
UNPACK_BUFFER_BYTES_PER_PIXEL = 4

MEMORY_LIMITS = (
    "This is an estimate from the picture sizes and formats. Kept, per item at its drawn "
    "size: the uint8 RGB array alhazen keeps, and for a real window the image handed to "
    "PsychoPy, its RGBA8 texture and its pixel-unpack buffer. Transient, for one item at a "
    "time while loading: the file's bytes, its decoded picture twice (the decoder's and the "
    "array), and the resampled picture. It is the same number on a simulated display, so a "
    "rehearsal refuses what the rig would. It is not read back from the graphics driver: "
    "the driver's own copies and PsychoPy's temporaries are not counted, and neither are "
    "arrays the caller passes in and keeps."
)
# The default budget for one stimulus, by that estimate.
MAX_IMAGE_BYTES = 512 * 1024 * 1024
# The largest single input, in pixels, that is decoded at all: 64 megapixels
# is 192 MiB as RGB, twice that while decoding. A picture beyond it is
# refused from its header.
MAX_SOURCE_PIXELS = 64 * 1024 * 1024
# The largest enlargement of a picture that is not warned about.
MAX_UPSCALE = 2.0
RESAMPLE_POLICIES = ("warn", "refuse", "allow")


def image_bytes(n_items: int, width: int, height: int) -> int:
    """What is kept for ``n_items`` pictures drawn at ``width`` by
    ``height`` px (:data:`MEMORY_LIMITS`)."""
    per_pixel = (
        HOST_BYTES_PER_PIXEL
        + WINDOW_HOST_BYTES_PER_PIXEL
        + TEXTURE_BYTES_PER_PIXEL
        + UNPACK_BUFFER_BYTES_PER_PIXEL
    )
    return n_items * width * height * per_pixel


def transient_bytes(
    native_px: int, channels: int, file_bytes: int, drawn_px: int, *, decoded: bool
) -> int:
    """The most that loading one item needs beyond what is kept
    (:data:`MEMORY_LIMITS`): for a file, its bytes and its decoded picture
    twice; for any item that is resampled, the resampled picture in its own
    channels and the image it is resampled from."""
    resampled = native_px != drawn_px
    needed = 0
    if decoded:
        needed += file_bytes + 2 * native_px * channels
    if resampled:
        needed += drawn_px * channels
        if not decoded:
            # The image made from the caller's array to resample it.
            needed += native_px * channels
    return needed


def _shape_of(pixels: Any, what: str) -> tuple[int, int, int]:
    """``(width, height, channels)`` of an item given as an array, checked
    without copying it."""
    if not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8:
        raise ConfigError(
            f"{what} must be a uint8 array, (height, width) or (height, width, 3); give "
            "an ImageSet, or arrays of 8-bit values"
        )
    if pixels.ndim == 2 and 0 not in pixels.shape:
        return (pixels.shape[1], pixels.shape[0], 1)
    if pixels.ndim == 3 and pixels.shape[2] == 3 and 0 not in pixels.shape:
        return (pixels.shape[1], pixels.shape[0], 3)
    raise ConfigError(f"{what} has shape {pixels.shape}; a picture is (h, w) or (h, w, 3)")


def _drawn_rgb(pixels: np.ndarray, width: int, height: int) -> np.ndarray:
    """One item as it is drawn: uint8 ``(height, width, 3)``. Resampled, if
    it has to be, in the picture's own channels (Lanczos when shrinking,
    bilinear when enlarging), and only then made RGB, so the file-size
    picture is never held as RGB."""
    if (pixels.shape[1], pixels.shape[0]) != (width, height):
        from PIL import Image

        shrinking = width < pixels.shape[1]
        method = Image.Resampling.LANCZOS if shrinking else Image.Resampling.BILINEAR
        pixels = np.asarray(Image.fromarray(pixels).resize((width, height), method))
    if pixels.ndim == 2:
        pixels = np.repeat(pixels[:, :, np.newaxis], 3, axis=2)
    return np.ascontiguousarray(pixels)


class PreparedImages:
    """The part of an image stimulus that needs no window: the items as
    arrays at their drawn size, the rectangle they are drawn in, the memory
    estimate, and the current item. ``ImageStimulus`` and the simulated
    stand-in are both this plus a way to draw."""

    def __init__(
        self,
        screen: Screen,
        images: ImageSet | Mapping[str, np.ndarray],
        size_dva: float | None,
        *,
        pos_dva: tuple[float, float] = (0.0, 0.0),
        item: str | None = None,
        resample: str = "warn",
        max_upscale: float = MAX_UPSCALE,
        max_bytes: int = MAX_IMAGE_BYTES,
        max_source_px: int = MAX_SOURCE_PIXELS,
        timer: Callable[[], float] = _time.perf_counter,
    ) -> None:
        started = timer()
        if size_dva is not None and not size_dva > 0:
            raise ConfigError(f"an image's size_dva must be above 0, got {size_dva!r}")
        if not max_upscale > 0:
            raise ConfigError(f"max_upscale must be above 0, got {max_upscale!r}")
        if resample not in RESAMPLE_POLICIES:
            raise ConfigError(f"resample is one of {RESAMPLE_POLICIES}, got {resample!r}")
        self._screen = screen
        from_set = isinstance(images, ImageSet)
        self.image_set: ImageSet | None = images if isinstance(images, ImageSet) else None
        ids = list(images.ids) if isinstance(images, ImageSet) else list(images)
        if not ids:
            raise ConfigError("an image stimulus needs at least one item")
        for item_id in ids:
            if not isinstance(item_id, str) or not ITEM_ID_PATTERN.fullmatch(item_id):
                raise ConfigError(
                    f"an item id is letters, digits and _ . : / - (one or more), got {item_id!r}"
                )

        # -- plan: sizes only. Nothing is decoded or converted until the
        # geometry and the budget have been accepted.
        planned: dict[str, tuple[int, int, int, int]] = {}
        for item_id in ids:
            if isinstance(images, ImageSet):
                planned[item_id] = images.header(item_id)
            else:
                planned[item_id] = (*_shape_of(images[item_id], f"item {item_id!r}"), 0)
        shapes = {(height, width) for width, height, _channels, _bytes in planned.values()}
        if len(shapes) != 1:
            raise ConfigError(
                "the items of one image stimulus are all the same size in px (they share one "
                f"rectangle on the screen); these are {sorted(shapes)} (height, width)"
            )
        native_h, native_w = next(iter(shapes))
        self.native_px = (native_w, native_h)
        self.max_source_px = int(max_source_px)
        if native_w * native_h > self.max_source_px:
            raise ConfigError(
                f"the pictures are {native_w} x {native_h} px, {native_w * native_h} pixels "
                f"each, over the most a single input may have ({self.max_source_px}, "
                "max_source_px): one is not decoded. Prepare the set at the size it is drawn "
                "(`alhazen stimuli prepare --rig <rig> --size-dva <deg>`), or raise max_source_px"
            )

        # The longer side in px, the other by the aspect; whole pixels, so a
        # texture pixel is a screen pixel. No size: the file's own.
        if size_dva is None:
            width, height = native_w, native_h
            size_dva = screen.px2size(max(native_w, native_h))
        else:
            scale = screen.size2px(size_dva) / max(native_w, native_h)
            width = max(1, int(round(native_w * scale)))
            height = max(1, int(round(native_h * scale)))
        self.size_px = (width, height)
        self.size_dva = float(size_dva)
        # The factor actually applied, after rounding to whole pixels.
        self.scale = max(width, height) / max(native_w, native_h)
        self.resampled = (width, height) != (native_w, native_h)
        self.max_upscale = float(max_upscale)

        centre = (screen.deg2px(pos_dva[0]), screen.deg2px(pos_dva[1]))
        # Snapped so the rectangle's edges are on pixel boundaries: centered
        # px have their origin on the boundary between the two middle pixels.
        left = int(round(centre[0] - width / 2.0))
        bottom = int(round(centre[1] - height / 2.0))
        self.pos_dva = (float(pos_dva[0]), float(pos_dva[1]))
        self.pos_px = (left + width / 2.0, bottom + height / 2.0)
        self._left, self._bottom = left, bottom
        half_w, half_h = screen.width_px / 2.0, screen.height_px / 2.0
        if left < -half_w or left + width > half_w or bottom < -half_h or bottom + height > half_h:
            raise ConfigError(
                f"an image of {width} x {height} px ({size_dva:g} dva on its longer side) "
                f"centred at {self.pos_px} px ({self.pos_dva} dva) would leave the "
                f"{screen.width_px} x {screen.height_px} px screen: it spans x {left} to "
                f"{left + width} and y {bottom} to {bottom + height} in centered px, and the "
                f"screen is x {-half_w:g} to {half_w:g}, y {-half_h:g} to {half_h:g}"
            )

        self.n_items = len(ids)
        self.max_bytes = int(max_bytes)
        self.texture_bytes = image_bytes(self.n_items, width, height)
        self.transient_bytes = max(
            transient_bytes(
                native_w * native_h, channels, file_bytes, width * height, decoded=from_set
            )
            for _w, _h, channels, file_bytes in planned.values()
        )
        self.peak_bytes = self.texture_bytes + self.transient_bytes
        if self.peak_bytes > self.max_bytes:
            raise ConfigError(
                f"{self.n_items} images of {width} x {height} px need about "
                f"{self.peak_bytes / 2**20:.1f} MiB ({self.peak_bytes} bytes: "
                f"{self.texture_bytes} kept as textures and host arrays, and up to "
                f"{self.transient_bytes} more while one {native_w} x {native_h} px picture is "
                f"loaded), over the budget of {self.max_bytes / 2**20:.1f} MiB "
                f"({self.max_bytes} bytes, max_bytes). Nothing was loaded. Show the set "
                f"smaller, give the stimulus fewer items, or raise max_bytes. {MEMORY_LIMITS}"
            )

        # A prepared set's statistics are its files'. Resampled, they are
        # not: said, or refused, never passed over.
        self.statistics_as_manifest: bool | None = None
        controlled = self.image_set is not None and self.image_set.controlled
        if self.image_set is not None and controlled:
            self.statistics_as_manifest = not self.resampled
            if self.resampled:
                native_dva = screen.px2size(max(native_w, native_h))
                changed = (
                    f"image set {self.image_set.name!r} was prepared at {native_w} x {native_h} "
                    f"px and is drawn at {width} x {height} px ({size_dva:g} dva, scale "
                    f"{self.scale:.3f}): the pictures are resampled, so the mean and contrast "
                    "the manifest records are not those of the pixels on the screen. Draw the "
                    f"set at its own size (size_dva=None, which is {native_dva:.4g} dva on this "
                    "screen), or prepare it at the drawn size (`alhazen stimuli prepare --rig "
                    "<rig> --size-dva <deg>`)"
                )
                if resample == "refuse":
                    raise ConfigError(changed)
                if resample == "warn":
                    log.warning("%s", changed)
        if self.scale > self.max_upscale:
            log.warning(
                "image stimulus: the %d x %d px pictures are enlarged %.2f times to %d x %d px "
                "(%g dva), beyond max_upscale %.2f: they will look soft",
                native_w,
                native_h,
                self.scale,
                width,
                height,
                size_dva,
                self.max_upscale,
            )

        # -- load: one item at a time. An item is read, verified, decoded
        # from the verified bytes and brought to its drawn size before the
        # next is touched; only the drawn-size array is kept.
        # How many pictures were read and decoded (or taken from the mapping):
        # it stops at the number of items, at construction.
        self.load_count = 0
        self._pixels: dict[str, np.ndarray] = {}
        for item_id in ids:
            what = f"item {item_id!r}"
            native = images.read(item_id) if isinstance(images, ImageSet) else images[item_id]
            found = _shape_of(native, what)
            if found[:2] != (native_w, native_h):
                raise ConfigError(
                    f"{what} decoded to {found[0]} x {found[1]} px, and its file's header said "
                    f"{native_w} x {native_h}: the file is not what it claims to be"
                )
            self._pixels[item_id] = _drawn_rgb(native, width, height)
            del native
            self.load_count += 1
        # What the set's usage record says of this stimulus: its geometry,
        # that it was constructed, and (in draw) each draw call.
        self._geometry = {
            "native_px": [native_w, native_h],
            "size_px": [width, height],
            "size_dva": self.size_dva,
            "scale": self.scale,
            "resampled": self.resampled,
        }
        self._usage: dict[str, Any] | None = None
        self._usage_generation = -1
        if self.image_set is not None:
            self._usage = self.image_set.usage_entry(self._geometry, constructed=True)
            self._usage_generation = self.image_set.usage_generation
        self._item: str | None = None
        # Every value `item` was set to, in order.
        self.item_changes: list[str | None] = []
        self.draw_count = 0
        self._timer = timer
        self._started = started
        self.construction_s = 0.0
        if item is not None:
            self.item = item
            self.item_changes.clear()

    def _constructed(self) -> None:
        self.construction_s = max(0.0, self._timer() - self._started)
        log.info(
            "image stimulus: %d item(s) of %d x %d px (file %d x %d, scale %.3f) ready in "
            "%.1f ms before the trial; about %.1f MiB kept and %.1f MiB more while loading, "
            "of %.1f MiB budget (an estimate, not read from the driver)",
            self.n_items,
            *self.size_px,
            *self.native_px,
            self.scale,
            1000 * self.construction_s,
            self.texture_bytes / 2**20,
            self.transient_bytes / 2**20,
            self.max_bytes / 2**20,
        )

    # -- the current item ----------------------------------------------

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(self._pixels)

    @property
    def item(self) -> str | None:
        """The id of the picture the next draw shows. Setting it selects a
        texture that already exists; an id this stimulus was not built with
        is refused."""
        return self._item

    @item.setter
    def item(self, item_id: str | None) -> None:
        if item_id is not None and item_id not in self._pixels:
            raise ConfigError(
                f"this image stimulus has no item {item_id!r}: every item is made into a "
                f"texture at construction, and it was built with {list(self._pixels)}"
            )
        self._item = item_id
        self.item_changes.append(item_id)
        self._select(item_id)

    def _select(self, item_id: str | None) -> None:
        return

    def _current(self) -> str:
        if self._item is None:
            raise RuntimeError(
                "an image stimulus was drawn with no item selected: set stim.item (or "
                'FrameTimeline.at(frame, key, "item", id)) before the frame that shows it'
            )
        return self._item

    def pixels(self, item_id: str) -> np.ndarray:
        """One item as it is drawn: uint8 ``(height, width, 3)``, row 0 at
        the top."""
        if item_id not in self._pixels:
            raise ConfigError(f"this image stimulus has no item {item_id!r}")
        return self._pixels[item_id]

    def update(self, dt: float) -> None:
        # A still picture; nothing advances.
        return

    def _count_draw(self) -> None:
        """One draw call: on the stimulus, and in its set's usage record.
        Two integer additions, and for a stimulus kept from an earlier
        session one registration with the new session's record."""
        self.draw_count += 1
        image_set = self.image_set
        if image_set is None or self._usage is None:
            return
        if self._usage_generation != image_set.usage_generation:
            self._usage = image_set.usage_entry(self._geometry, constructed=False)
            self._usage_generation = image_set.usage_generation
        self._usage["draw_calls"] += 1

    # -- what it reports -------------------------------------------------

    def report(self) -> dict[str, Any]:
        """Construction time, the memory estimate against its budget, and
        the geometry, as plain values (for a log or a trial's record)."""
        return {
            "n_items": self.n_items,
            "construction_s": self.construction_s,
            "texture_bytes": self.texture_bytes,
            "transient_bytes": self.transient_bytes,
            "peak_bytes": self.peak_bytes,
            "max_bytes": self.max_bytes,
            "max_source_px": self.max_source_px,
            "statistics_as_manifest": self.statistics_as_manifest,
            "memory_note": MEMORY_LIMITS,
            "native_px": list(self.native_px),
            "size_px": list(self.size_px),
            "size_dva": self.size_dva,
            "scale": self.scale,
            "resampled": self.resampled,
            "pos_px": list(self.pos_px),
            "pos_dva": list(self.pos_dva),
        }

    def schematic(
        self, *, name: str | None = None, phase: str | tuple[str, ...] | None = None
    ) -> Rect:
        """The picture's rectangle for the operator's trial view, in dva:
        exact in size and position. The operator's view draws outlines, not
        bitmaps, so it shows where the picture is and its name."""
        width_px, height_px = self.size_px
        return Rect(
            center=(self._screen.px2deg(self.pos_px[0]), self._screen.px2deg(self.pos_px[1])),
            size=(self._screen.px2size(width_px), self._screen.px2size(height_px)),
            name=name if name is not None else (self._item or "image"),
            phase=phase,
        )

    # -- drawing without a window ---------------------------------------

    def paint(self, canvas: np.ndarray) -> None:
        """Draw the current item into ``canvas``, a screen-sized uint8
        ``(height, width, 3)`` frame with row 0 at the top: the same pixels,
        in the same place, a window shows."""
        screen = self._screen
        if canvas.shape != (screen.height_px, screen.width_px, 3) or canvas.dtype != np.uint8:
            raise ConfigError(
                f"an image is painted into a uint8 frame of the screen's size, "
                f"({screen.height_px}, {screen.width_px}, 3); got {canvas.dtype} {canvas.shape}"
            )
        width, height = self.size_px
        column = self._left + screen.width_px // 2
        row = screen.height_px // 2 - (self._bottom + height)
        canvas[row : row + height, column : column + width] = self._pixels[self._current()]


class SimulatedImageStimulus(PreparedImages):
    """The stand-in a simulated display gets: everything the real stimulus
    does before the window (reading, verifying, resampling, the budget, the
    off-screen refusal), and a record instead of a draw.

    ``draws`` is the item shown at each draw and ``item_changes`` every
    value ``item`` was set to; ``frames`` holds the drawn item's pixels per
    draw (the arrays made at construction, not copies), as
    ``SceneStimulus.frames`` does. ``paint`` and :func:`timeline_frames`
    composite the picture into a screen-sized frame, which is how a movie of
    a simulated rig shows the real pictures.

    Takes no display, so movie mode (which never opens one) builds it
    directly.
    """

    def __init__(
        self, screen: Screen, images: Any, size_dva: float | None = None, **options: Any
    ) -> None:
        super().__init__(screen, images, size_dva, **options)
        self.draws: list[str] = []
        self.frames: list[np.ndarray] = []
        self._constructed()

    def draw(self) -> None:
        current = self._current()
        self._count_draw()
        self.draws.append(current)
        self.frames.append(self._pixels[current])

    @property
    def last_frame(self) -> np.ndarray | None:
        return self.frames[-1] if self.frames else None


class ImageStimulus(PreparedImages):
    """The pictures of a set on a real window: one PsychoPy ``ImageStim``
    per item, each with its texture made here, at construction. A draw is a
    draw of a texture that already exists.

    Each item is handed to PsychoPy as an 8-bit RGB image, drawn at its own
    size with no interpolation, so the framebuffer value of a pixel is the
    file's value over 255 (docs/image-stimuli.md says how that was checked,
    and what the window's gamma then does to it).
    """

    def __init__(
        self,
        display: DisplayBackend,
        screen: Screen,
        images: Any,
        size_dva: float | None = None,
        **options: Any,
    ) -> None:
        super().__init__(screen, images, size_dva, **options)
        from PIL import Image
        from psychopy import visual

        self._stims: dict[str, Any] = {}
        for item_id, pixels in self._pixels.items():
            self._stims[item_id] = visual.ImageStim(
                display.window,
                image=Image.fromarray(pixels),
                units="pix",
                size=self.size_px,
                pos=self.pos_px,
                interpolate=False,
            )
        self._stim: Any = self._stims.get(self._item) if self._item is not None else None
        self._constructed()

    def _select(self, item_id: str | None) -> None:
        stims = getattr(self, "_stims", None)
        if stims is not None:
            self._stim = stims[item_id] if item_id is not None else None

    def draw(self) -> None:
        self._current()
        self._count_draw()
        self._stim.draw()


def make_image(
    display: DisplayBackend,
    screen: Screen,
    images: ImageSet | Mapping[str, np.ndarray],
    size_dva: float | None = None,
    *,
    pos_dva: tuple[float, float] = (0.0, 0.0),
    item: str | None = None,
    resample: str = "warn",
    max_upscale: float = MAX_UPSCALE,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_source_px: int = MAX_SOURCE_PIXELS,
    timer: Callable[[], float] = _time.perf_counter,
) -> ImageStimulus | SimulatedImageStimulus:
    """Backend-appropriate image stimulus: ``ImageStimulus`` on a rendering
    backend, the recording ``SimulatedImageStimulus`` on the simulated one.

    ``images`` is an ``ImageSet`` (every file is verified against the
    manifest as it is read) or a mapping from item id to a uint8 array.
    Build it before the trial's frames: in ``Task.build_trial``, or once for
    the session and reused, which is what a long sequence wants.

    ``size_dva`` is the longer side in degrees; None draws the pictures at
    their files' own size, one file pixel per screen pixel. ``resample``
    says what happens when a prepared set (one whose manifest records
    preparation settings) is drawn at another size, which changes its
    statistics: ``"warn"`` (the default) logs it, ``"refuse"`` raises,
    ``"allow"`` only records it. ``max_bytes`` bounds the textures plus the
    loading of one item, and ``max_source_px`` a single input; both are
    decided from the files' headers, before anything is decoded.
    """
    options: dict[str, Any] = {
        "pos_dva": pos_dva,
        "item": item,
        "resample": resample,
        "max_upscale": max_upscale,
        "max_bytes": max_bytes,
        "max_source_px": max_source_px,
        "timer": timer,
    }
    if display.kind == "simulated":
        return SimulatedImageStimulus(screen, images, size_dva, **options)
    return ImageStimulus(display, screen, images, size_dva, **options)


# ----------------------------------------------------------------------
# Screen-sized frames without a window (movie mode, tests)
# ----------------------------------------------------------------------


@runtime_checkable
class Paintable(Protocol):
    def paint(self, canvas: np.ndarray) -> None:
        """Draw into a screen-sized uint8 (height, width, 3) frame."""
        ...


class PaintedDisc:
    """A filled disc for composited frames: what stands for the fixation
    point in a movie. ``size_dva`` is its diameter (``Screen.size2px``),
    ``pos_dva`` its centre, ``level`` its grey level or RGB in 0..1."""

    def __init__(
        self,
        screen: Screen,
        size_dva: float,
        *,
        pos_dva: tuple[float, float] = (0.0, 0.0),
        level: float | tuple[float, float, float] = 1.0,
    ) -> None:
        radius = screen.size2px(size_dva) / 2.0
        x, y = screen.centered_to_screen(screen.deg2px(pos_dva[0]), screen.deg2px(pos_dva[1]))
        rows, columns = np.mgrid[0 : screen.height_px, 0 : screen.width_px]
        # Pixel centres sit at half-integers of the screen's px coordinates.
        self._mask = (columns + 0.5 - x) ** 2 + (rows + 0.5 - y) ** 2 <= radius * radius
        levels = (level, level, level) if isinstance(level, (int, float)) else level
        self._value = np.asarray([round(255 * float(v)) for v in levels], dtype=np.uint8)

    def paint(self, canvas: np.ndarray) -> None:
        canvas[self._mask] = self._value


def blank_frame(screen: Screen, background: float | tuple[float, float, float] = 0.5) -> np.ndarray:
    """A screen-sized uint8 RGB frame of one grey or RGB ``background`` (0..1).
    The default is the window's own mid-grey."""
    channels = background if isinstance(background, tuple) else (background,) * 3
    if len(channels) != 3 or not all(0.0 <= channel <= 1.0 for channel in channels):
        raise ConfigError(
            f"a frame's background is a grey level or RGB in 0..1, got {background!r}"
        )
    canvas = np.empty((screen.height_px, screen.width_px, 3), dtype=np.uint8)
    canvas[:] = [round(255 * channel) for channel in channels]
    return canvas


def timeline_frames(
    timeline: FrameTimeline,
    stimuli: Mapping[str, Any],
    screen: Screen,
    *,
    background: float | tuple[float, float, float] = 0.5,
) -> Iterator[np.ndarray]:
    """The frames a ``FrameSequence`` playing ``timeline`` puts on the
    screen, composited without a window: one uint8 ``(height, width, 3)``
    frame per flip.

    Each frame applies that frame's settings (``stim.item = ...``) and
    paints what it shows, in the timeline's draw order, exactly as the phase
    does. Every visible stimulus must be able to paint itself (``paint``):
    one that cannot is refused, since leaving it out would be a movie of
    another trial.
    """
    for frame in range(timeline.n_frames):
        for key, attr, value in timeline.settings_at(frame):
            setattr(stimuli[key], attr, value)
        canvas = blank_frame(screen, background)
        for key in timeline.visible_at(frame):
            stimulus = stimuli[key]
            if not isinstance(stimulus, Paintable):
                raise ConfigError(
                    f"stimulus {key!r} ({type(stimulus).__name__}) cannot be painted into a "
                    "frame: give the movie something with paint(canvas) for it "
                    "(SimulatedImageStimulus, PaintedDisc)"
                )
            stimulus.paint(canvas)
        yield canvas
