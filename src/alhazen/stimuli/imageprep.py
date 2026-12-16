"""Preparing an image set: pictures with their statistics under control.

``prepare_image`` takes one picture in display-linear units and returns the
8-bit file values of the prepared item together with what was measured of
them; ``prepare_image_set`` does that for a list of local sources and writes
the set (``imageset.yaml`` beside ``images/``; alhazen.stimuli.imageset).
Nothing here fetches anything: sources are arrays or local files.

**Units.** Every statistic is in display-linear units: 0 is the bottom of
the display's luminance range and 1 the top. A file value ``v`` (0 to 255)
stands for ``(v / 255) ** encoding_gamma`` of that range. With the default
``encoding_gamma`` of 1 the file holds linear values, which is right for a
window whose gamma ramp carries the rig's correction: there, and only
there, a pixel value is a fraction of the luminance range
(docs/image-stimuli.md says how the PsychoPy backend gets it there). A
source file is linearised first (``source_encoding``: the sRGB transfer
function by default).

**The steps**, for one item:

1. Greyscale (the default): the source's linear RGB is weighted into one
   channel (``luminance_weights``, Rec. 709 by default). Colour keeps three
   channels, and its statistics are of that same weighted sum.
2. The picture is fitted without distortion onto a square canvas of
   ``canvas_px``: scaled by one factor so its longer side fills the canvas,
   centred. The rectangle it covers is its footprint.
3. A window ``w`` in 0..1 is made: 1 inside the footprint and 0 outside
   it, times (with ``aperture: circle``) a disc of ``aperture_diameter``
   whose edge falls from 1 to 0 over ``edge_width`` as a raised cosine.
   **The pixels inside the aperture are those where w > 0**: the disc out
   to the end of its edge (or the footprint, with no aperture).
4. The item is ``T + g * w * (x - c)``, with ``T`` the target mean: outside
   the window it is exactly ``T``, the background. ``c`` is the w-weighted
   mean of the picture and ``g`` the one gain for which the pixels inside
   the aperture have mean ``T`` and standard deviation over mean equal to
   the target RMS contrast. Both are closed forms; nothing is iterated.
5. **No clipping.** The largest ``g`` that keeps every pixel inside 0..1
   is known exactly. An item whose ``g`` is larger cannot reach the targets:
   it is rejected with its numbers (``ClippedItem``), or, with ``on_clip:
   lower_contrast``, given that largest gain and the contrast it achieves is
   recorded. Nothing is clipped and nothing is dropped without a record.
6. The values are encoded (``** (1 / encoding_gamma)``) and rounded to 8
   bits, and the statistics are measured from the rounded values.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from alhazen.errors import ConfigError
from alhazen.stimuli.imageset import (
    IMAGES_DIR,
    ITEM_ID_PATTERN,
    MANIFEST_NAME,
    ImageItem,
    ImageSet,
    ImageSetManifest,
    ItemPreparation,
    ItemStatistics,
    PreparationSettings,
    RejectedItem,
    load_image_set,
)

# The file types a source directory is searched for.
SOURCE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")
# A gain is "larger than fits" only beyond this relative margin: the closed
# forms are exact, and this absorbs their floating-point rounding.
_GAIN_SLACK = 1e-9


class ClippedItem(ConfigError):
    """An item cannot reach its targets without clipping. Carries the
    numbers: the contrast asked for and the largest that fits."""

    def __init__(self, message: str, *, requested: float, largest: float) -> None:
        super().__init__(message)
        self.requested = requested
        self.largest = largest


@dataclass(frozen=True)
class SourceImage:
    """One picture to prepare. ``image`` is an array in display-linear units
    (0..1; ``(height, width)`` or ``(height, width, 3)``), as the generators
    return, or a local file's path, linearised with the settings'
    ``source_encoding``."""

    id: str
    image: np.ndarray | Path
    class_: str = ""
    source: str = ""
    licence: str = ""
    notes: str | None = None


@dataclass(frozen=True)
class PreparedImage:
    """One prepared item: its 8-bit file values (``(n, n)`` greyscale or
    ``(n, n, 3)``), what was measured of them, and how it was made."""

    pixels: np.ndarray
    statistics: ItemStatistics
    preparation: ItemPreparation


@dataclass(frozen=True)
class PreparationResult:
    """What ``prepare_image_set`` did: the set it wrote (None when nothing
    was written), and every item it left out, with its numbers."""

    image_set: ImageSet | None
    rejected: tuple[RejectedItem, ...] = ()
    lowered: tuple[str, ...] = ()
    lines: tuple[str, ...] = field(default=(), repr=False)


# ----------------------------------------------------------------------
# Reading a source
# ----------------------------------------------------------------------


def srgb_to_linear(values: np.ndarray) -> np.ndarray:
    """The sRGB transfer function's inverse (IEC 61966-2-1) on 0..1."""
    values = np.asarray(values, dtype=np.float64)
    return np.where(values <= 0.04045, values / 12.92, ((values + 0.055) / 1.055) ** 2.4)


def read_source(path: Path | str, source_encoding: str = "srgb") -> np.ndarray:
    """A local image file as linear floats in 0..1: ``(height, width)`` for
    a greyscale file, ``(height, width, 3)`` otherwise. A file with
    transparency is refused: what is behind it is not in the file."""
    from PIL import Image

    path = Path(path)
    try:
        with Image.open(path) as picture:
            picture.load()
            if picture.mode in ("RGBA", "LA", "PA") or "transparency" in picture.info:
                raise ConfigError(
                    f"{path.name} has transparency; flatten it onto the background it is "
                    "meant to be seen on before preparing it"
                )
            if picture.mode in ("I;16", "I;16L", "I;16B", "I"):
                values = np.asarray(picture, dtype=np.float64) / 65535.0
            elif picture.mode == "L":
                values = np.asarray(picture, dtype=np.float64) / 255.0
            else:
                values = np.asarray(picture.convert("RGB"), dtype=np.float64) / 255.0
    except ConfigError:
        raise
    except Exception as error:
        raise ConfigError(f"{path} cannot be read as an image: {error}") from error
    if source_encoding == "srgb":
        return srgb_to_linear(values)
    if source_encoding == "linear":
        return values
    raise ConfigError(f"source_encoding is 'srgb' or 'linear', got {source_encoding!r}")


# ----------------------------------------------------------------------
# The canvas, the window, and the measurement
# ----------------------------------------------------------------------


def _resize(channel: np.ndarray, width: int, height: int) -> np.ndarray:
    from PIL import Image

    if channel.shape == (height, width):
        return channel
    picture = Image.fromarray(channel.astype(np.float32))
    return np.asarray(picture.resize((width, height), Image.Resampling.LANCZOS), dtype=np.float64)


def footprint_of(width: int, height: int, canvas_px: int) -> tuple[int, int, int, int]:
    """Where a ``width`` by ``height`` picture sits on the square canvas:
    ``(left, top, width, height)`` in px, its longer side filling the canvas
    and the picture centred."""
    scale = canvas_px / max(width, height)
    fitted_w = max(1, min(canvas_px, int(round(width * scale))))
    fitted_h = max(1, min(canvas_px, int(round(height * scale))))
    return ((canvas_px - fitted_w) // 2, (canvas_px - fitted_h) // 2, fitted_w, fitted_h)


def window_of(settings: PreparationSettings, footprint: Sequence[int]) -> np.ndarray:
    """The window ``w`` (the module says what it is): ``(canvas, canvas)``
    floats in 0..1."""
    n = settings.canvas_px
    left, top, width, height = footprint
    window = np.zeros((n, n), dtype=np.float64)
    window[top : top + height, left : left + width] = 1.0
    if settings.aperture == "circle":
        offsets = np.arange(n) + 0.5 - n / 2.0
        radius = np.hypot(offsets[np.newaxis, :], offsets[:, np.newaxis])
        outer = settings.aperture_diameter * n / 2.0
        edge = settings.edge_width * n
        if edge > 0:
            ramp = np.clip((outer - radius) / edge, 0.0, 1.0)
            disc = 0.5 * (1.0 - np.cos(math.pi * ramp))
        else:
            disc = (radius <= outer).astype(np.float64)
        window *= disc
    return window


def _luminance(linear: np.ndarray, weights: Sequence[float]) -> np.ndarray:
    if linear.ndim == 2:
        return linear
    return np.asarray(linear @ np.asarray(weights, dtype=np.float64))


def measure(
    pixels: np.ndarray, settings: PreparationSettings, footprint: Sequence[int]
) -> ItemStatistics:
    """The statistics of 8-bit file values, in display-linear units: decoded
    with the settings' ``encoding_gamma``, weighted to one channel when
    colour, and taken inside the aperture (``w > 0``) and over the canvas."""
    if pixels.dtype != np.uint8 or pixels.shape[:2] != (settings.canvas_px, settings.canvas_px):
        raise ConfigError(
            f"measuring needs the item's uint8 values on its {settings.canvas_px} px canvas, "
            f"got {pixels.dtype} of shape {pixels.shape}"
        )
    linear = (pixels.astype(np.float64) / 255.0) ** settings.encoding_gamma
    luminance = _luminance(linear, settings.luminance_weights)
    inside = window_of(settings, footprint) > 0
    if not inside.any():
        raise ConfigError("the aperture holds no pixel of this item")
    within = luminance[inside]
    mean = float(within.mean())
    low, high = float(within.min()), float(within.max())
    canvas_mean = float(luminance.mean())
    return ItemStatistics(
        mean=mean,
        rms_contrast=float(within.std() / mean) if mean > 0 else 0.0,
        michelson_contrast=float((high - low) / (high + low)) if high + low > 0 else 0.0,
        n_aperture_px=int(inside.sum()),
        mean_canvas=canvas_mean,
        rms_contrast_canvas=float(luminance.std() / canvas_mean) if canvas_mean > 0 else 0.0,
        min=float(luminance.min()),
        max=float(luminance.max()),
    )


def prepare_image(image: np.ndarray, settings: PreparationSettings) -> PreparedImage:
    """Prepare one picture given in display-linear units (the module says
    how). Raises :class:`ClippedItem` when it cannot reach the targets
    without clipping and ``on_clip`` is ``reject``."""
    linear = np.asarray(image, dtype=np.float64)
    colour = linear.ndim == 3 and linear.shape[2] == 3
    if not (linear.ndim == 2 or colour) or 0 in linear.shape or not np.isfinite(linear).all():
        raise ConfigError(
            "a picture to prepare is finite floats of shape (height, width) or "
            f"(height, width, 3), got shape {linear.shape}"
        )
    if linear.min() < -1e-9 or linear.max() > 1.0 + 1e-9:
        raise ConfigError(
            f"a picture to prepare is in display-linear units, 0 to 1; this one spans "
            f"{linear.min():g} to {linear.max():g}"
        )
    if settings.mode == "grayscale" and colour:
        linear = _luminance(linear, settings.luminance_weights)
    elif settings.mode == "colour" and not colour:
        linear = np.repeat(linear[:, :, np.newaxis], 3, axis=2)
    source_h, source_w = linear.shape[:2]
    n = settings.canvas_px
    footprint = footprint_of(source_w, source_h, n)
    left, top, width, height = footprint
    channels = linear[:, :, np.newaxis] if linear.ndim == 2 else linear
    canvas = np.zeros((n, n, channels.shape[2]), dtype=np.float64)
    for index in range(channels.shape[2]):
        canvas[top : top + height, left : left + width, index] = _resize(
            channels[:, :, index], width, height
        )
    window = window_of(settings, footprint)
    inside = window > 0
    if not inside.any():
        raise ConfigError("the aperture holds no pixel of this picture")

    luminance = _luminance(
        canvas if colour and settings.mode == "colour" else canvas[:, :, 0],
        settings.luminance_weights,
    )
    target = settings.target_mean
    wanted = settings.target_rms_contrast
    # c: the w-weighted mean, which makes the in-aperture mean of
    # w * (x - c) zero, so the item's in-aperture mean is the target exactly.
    centre = float((window * luminance)[inside].sum() / window[inside].sum())
    modulation = window[:, :, np.newaxis] * (canvas - centre)
    spread = float((window * (luminance - centre))[inside].std())
    lowest, highest = float(modulation.min()), float(modulation.max())
    # The largest gain that keeps T + g * modulation inside 0..1.
    limits = []
    if lowest < 0:
        limits.append(target / -lowest)
    if highest > 0:
        limits.append((1.0 - target) / highest)
    largest_gain = min(limits) if limits else math.inf
    largest = largest_gain * spread / target if spread > 0 else 0.0
    if wanted > 0 and spread <= 0:
        raise ClippedItem(
            f"the picture is uniform inside the aperture, so no gain gives it an RMS "
            f"contrast of {wanted:g}",
            requested=wanted,
            largest=0.0,
        )
    gain = wanted * target / spread if spread > 0 else 0.0
    lowered = False
    if gain > largest_gain * (1.0 + _GAIN_SLACK):
        if settings.on_clip == "reject":
            raise ClippedItem(
                f"an RMS contrast of {wanted:g} about a mean of {target:g} needs values "
                f"from {target + gain * lowest:.4f} to {target + gain * highest:.4f}, outside "
                f"0..1; the largest contrast that fits without clipping is {largest:.4f}",
                requested=wanted,
                largest=largest,
            )
        gain = largest_gain
        lowered = True
    gain = min(gain, largest_gain)
    item = np.clip(target + gain * modulation, 0.0, 1.0)
    encoded = item ** (1.0 / settings.encoding_gamma)
    pixels = np.rint(encoded * 255.0).astype(np.uint8)
    pixels = pixels[:, :, 0] if settings.mode == "grayscale" else pixels
    return PreparedImage(
        pixels=np.ascontiguousarray(pixels),
        statistics=measure(pixels, settings, footprint),
        preparation=ItemPreparation(
            source_px=(source_w, source_h),
            footprint_px=footprint,
            requested_rms_contrast=wanted,
            largest_rms_contrast=largest,
            achieved_rms_contrast=gain * spread / target,
            contrast_lowered=lowered,
        ),
    )


# ----------------------------------------------------------------------
# A whole set
# ----------------------------------------------------------------------


def collect_sources(
    where: Path | str, *, source: str | None = None, licence: str | None = None
) -> list[SourceImage]:
    """The pictures to prepare, from a directory or a list file.

    A directory: every image file in it and below it, sorted; an item's id
    is its path below the directory without the suffix, and its class is the
    folder it is in (empty at the top). ``source`` and ``licence`` are then
    required and apply to every item, because a folder cannot say them.

    A list file (YAML): ``items:`` with ``file`` (relative to the list) and
    optionally ``id``, ``class``, ``source``, ``licence``, ``notes`` each;
    top-level ``source`` and ``licence`` are the defaults for items that
    give none, and the arguments here are the defaults for those.
    """
    where = Path(where)
    if where.is_dir():
        if not source or not licence:
            raise ConfigError(
                "a source directory says nothing about where its pictures came from: give "
                "--source and --licence (they are recorded for every item), or a list file "
                "that names them per item"
            )
        files = sorted(
            path
            for path in where.rglob("*")
            if path.is_file() and path.suffix.lower() in SOURCE_SUFFIXES
        )
        if not files:
            raise ConfigError(f"{where} holds no image file ({', '.join(SOURCE_SUFFIXES)})")
        found = []
        for path in files:
            below = path.relative_to(where)
            found.append(
                SourceImage(
                    id=below.with_suffix("").as_posix(),
                    image=path,
                    class_=below.parent.as_posix() if below.parent != Path(".") else "",
                    source=source,
                    licence=licence,
                )
            )
        return found
    if not where.is_file():
        raise ConfigError(f"{where} is neither a directory of images nor a list file")
    try:
        data = yaml.safe_load(where.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError, OSError) as error:
        raise ConfigError(f"{where} cannot be read as a source list: {error}") from error
    if not isinstance(data, Mapping) or not isinstance(data.get("items"), list):
        raise ConfigError(f"{where}: a source list is a mapping with an `items:` list")
    unknown = set(data) - {"items", "source", "licence"}
    if unknown:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")
    listed = []
    for index, entry in enumerate(data["items"]):
        if not isinstance(entry, Mapping) or "file" not in entry:
            raise ConfigError(f"{where}: items[{index}] needs a `file`")
        extra = set(entry) - {"id", "file", "class", "source", "licence", "notes"}
        if extra:
            raise ConfigError(f"{where}: items[{index}] has unknown keys {sorted(extra)}")
        file = where.parent / str(entry["file"])
        item_source = entry.get("source") or data.get("source") or source
        item_licence = entry.get("licence") or data.get("licence") or licence
        if not item_source or not item_licence:
            raise ConfigError(
                f"{where}: items[{index}] ({entry['file']}) has no source or no licence, "
                "and the list gives no default"
            )
        listed.append(
            SourceImage(
                id=str(entry.get("id") or Path(str(entry["file"])).stem),
                image=file,
                class_=str(entry.get("class") or ""),
                source=str(item_source),
                licence=str(item_licence),
                notes=None if entry.get("notes") is None else str(entry["notes"]),
            )
        )
    return listed


def _encode_png(pixels: np.ndarray) -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, format="PNG")
    return buffer.getvalue()


def _file_name(item_id: str) -> str:
    # An id may hold ':' and '/', which a file name may not on every system.
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in item_id) + ".png"


def spread(statistics: Sequence[ItemStatistics]) -> dict[str, Any]:
    """The spread across items of the in-aperture mean and RMS contrast:
    ``{n_items, mean: {min, max, mean, sd}, rms_contrast: {...}}``."""

    def of(values: list[float]) -> dict[str, float]:
        array = np.asarray(values, dtype=np.float64)
        return {
            "min": float(array.min()),
            "max": float(array.max()),
            "mean": float(array.mean()),
            "sd": float(array.std()),
        }

    return {
        "n_items": len(statistics),
        "mean": of([entry.mean for entry in statistics]),
        "rms_contrast": of([entry.rms_contrast for entry in statistics]),
    }


def prepare_image_set(
    sources: Sequence[SourceImage],
    out_dir: Path | str,
    *,
    name: str,
    version: str,
    settings: PreparationSettings | None = None,
    drop_rejected: bool = False,
) -> PreparationResult:
    """Prepare ``sources`` and write the set into ``out_dir`` (which must
    not already hold anything).

    An item that cannot reach the targets without clipping is never dropped
    in silence. By default nothing is written when there is one, and the
    result lists each with its numbers. ``drop_rejected`` writes the set
    without them and records them in the manifest (``rejected``).
    ``settings.on_clip = "lower_contrast"`` keeps them at the largest
    contrast that fits, recorded per item.
    """
    settings = settings or PreparationSettings()
    out = Path(out_dir)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ConfigError(
            f"{out} already exists and is not empty: a prepared set is never written over. "
            "Choose a new folder (and a new version)"
        )
    if not sources:
        raise ConfigError("there is nothing to prepare: no source pictures were given")
    ids = [entry.id for entry in sources]
    for item_id in ids:
        if not ITEM_ID_PATTERN.fullmatch(item_id):
            raise ConfigError(
                f"an item id is letters, digits and _ . : / - (one or more), got {item_id!r}"
            )
    twice = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
    if twice:
        raise ConfigError(f"item ids are used twice: {twice}")
    names = [_file_name(item_id) for item_id in ids]
    clash = sorted({n for n in names if names.count(n) > 1})
    if clash:
        raise ConfigError(f"two item ids would be written to the same file: {clash}")

    prepared: list[tuple[SourceImage, PreparedImage]] = []
    rejected: list[RejectedItem] = []
    lines: list[str] = []
    for entry in sources:
        if not entry.source or not entry.licence:
            raise ConfigError(f"item {entry.id!r} needs a source and a licence")
        picture = (
            entry.image
            if isinstance(entry.image, np.ndarray)
            else read_source(entry.image, settings.source_encoding)
        )
        try:
            result = prepare_image(picture, settings)
        except ClippedItem as clipped:
            rejected.append(
                RejectedItem(
                    id=entry.id,
                    reason=str(clipped),
                    requested_rms_contrast=clipped.requested,
                    largest_rms_contrast=clipped.largest,
                )
            )
            lines.append(f"REJECTED {entry.id}: {clipped}")
            continue
        if result.preparation.contrast_lowered:
            lines.append(
                f"LOWERED  {entry.id}: RMS contrast {result.preparation.achieved_rms_contrast:.4f} "
                f"instead of {settings.target_rms_contrast:g} (the largest without clipping); "
                f"measured {result.statistics.rms_contrast:.4f}"
            )
        prepared.append((entry, result))
    lowered = tuple(e.id for e, r in prepared if r.preparation.contrast_lowered)
    if (rejected and not drop_rejected) or not prepared:
        return PreparationResult(None, tuple(rejected), lowered, tuple(lines))

    images = out / IMAGES_DIR
    images.mkdir(parents=True)
    items = []
    for entry, result in prepared:
        raw = _encode_png(result.pixels)
        file = f"{IMAGES_DIR}/{_file_name(entry.id)}"
        (out / file).write_bytes(raw)
        items.append(
            ImageItem(
                id=entry.id,
                file=file,
                sha256=hashlib.sha256(raw).hexdigest(),
                **{"class": entry.class_},
                source=entry.source,
                licence=entry.licence,
                notes=entry.notes,
                statistics=result.statistics,
                preparation=result.preparation,
            )
        )
    manifest = ImageSetManifest(
        name=name,
        version=version,
        preparation=settings,
        statistics=spread([result.statistics for _, result in prepared]),
        items=tuple(items),
        rejected=tuple(rejected),
    )
    (out / MANIFEST_NAME).write_text(manifest.as_yaml(), encoding="utf-8")
    return PreparationResult(load_image_set(out), tuple(rejected), lowered, tuple(lines))


# ----------------------------------------------------------------------
# Checking a set
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class CheckRow:
    id: str
    statistics: ItemStatistics
    target_rms_contrast: float
    lowered: bool
    problems: tuple[str, ...]


@dataclass(frozen=True)
class SetCheck:
    """What ``check_image_set`` measured: a row per item, the spread across
    items, and every failure in words."""

    name: str
    version: str
    settings: PreparationSettings
    rows: tuple[CheckRow, ...]
    spread: dict[str, Any]
    failures: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.failures

    def table(self) -> str:
        head = (
            f"{'item':<24} {'mean':>7} {'rms':>7} {'rms canvas':>10} {'michelson':>9} "
            f"{'min':>6} {'max':>6}  note"
        )
        lines = [head, "-" * len(head)]
        for row in self.rows:
            s = row.statistics
            note = "; ".join((*(("contrast lowered",) if row.lowered else ()), *row.problems))
            lines.append(
                f"{row.id:<24} {s.mean:7.4f} {s.rms_contrast:7.4f} {s.rms_contrast_canvas:10.4f} "
                f"{s.michelson_contrast:9.4f} {s.min:6.3f} {s.max:6.3f}  {note}".rstrip()
            )
        for key, label in (("mean", "mean"), ("rms_contrast", "RMS contrast")):
            values = self.spread[key]
            lines.append(
                f"spread of {label} across {self.spread['n_items']} items: "
                f"{values['min']:.4f} to {values['max']:.4f} (mean {values['mean']:.4f}, "
                f"SD {values['sd']:.4f})"
            )
        return "\n".join(lines)


def check_image_set(
    image_set: ImageSet,
    *,
    mean_tolerance: float | None = None,
    contrast_tolerance: float | None = None,
) -> SetCheck:
    """Measure every file of a set again and hold it to the set's targets.

    An item fails when its in-aperture mean is further than
    ``mean_tolerance`` from the target mean, or its in-aperture RMS contrast
    further than ``contrast_tolerance`` from the target (both absolute;
    default: the set's own settings). An item whose contrast was lowered by
    the explicit option is held to the contrast recorded for it, and marked.
    A file whose measurement differs from the manifest's record of it fails
    too: the record is then not of this file.
    """
    settings = image_set.manifest.preparation
    if settings is None:
        raise ConfigError(
            f"image set {image_set.name!r} records no preparation settings, so there are no "
            "targets to check it against (it was not written by `alhazen stimuli prepare`)"
        )
    mean_tol = settings.mean_tolerance if mean_tolerance is None else mean_tolerance
    contrast_tol = settings.contrast_tolerance if contrast_tolerance is None else contrast_tolerance
    rows = []
    failures: list[str] = []
    for item in image_set.manifest.items:
        if item.preparation is None:
            raise ConfigError(f"item {item.id!r} records no preparation, so it cannot be checked")
        pixels = image_set.read(item.id)
        if pixels.shape[:2] != (settings.canvas_px, settings.canvas_px):
            raise ConfigError(
                f"item {item.id!r} is {pixels.shape[1]} x {pixels.shape[0]} px, not the set's "
                f"{settings.canvas_px} px canvas"
            )
        measured = measure(pixels, settings, item.preparation.footprint_px)
        lowered = item.preparation.contrast_lowered
        wanted = item.preparation.achieved_rms_contrast if lowered else settings.target_rms_contrast
        problems = []
        if abs(measured.mean - settings.target_mean) > mean_tol:
            problems.append(
                f"mean {measured.mean:.4f} is {measured.mean - settings.target_mean:+.4f} from "
                f"the target {settings.target_mean:g} (tolerance {mean_tol:g})"
            )
        if abs(measured.rms_contrast - wanted) > contrast_tol:
            problems.append(
                f"RMS contrast {measured.rms_contrast:.4f} is "
                f"{measured.rms_contrast - wanted:+.4f} from {wanted:.4f} "
                f"(tolerance {contrast_tol:g})"
            )
        if item.statistics is not None and any(
            abs(getattr(measured, key) - getattr(item.statistics, key)) > 1e-9
            for key in ("mean", "rms_contrast", "rms_contrast_canvas", "min", "max")
        ):
            problems.append("the manifest's recorded statistics are not this file's")
        failures.extend(f"{item.id}: {problem}" for problem in problems)
        rows.append(CheckRow(item.id, measured, wanted, lowered, tuple(problems)))
    return SetCheck(
        name=image_set.name,
        version=image_set.version,
        settings=settings,
        rows=tuple(rows),
        spread=spread([row.statistics for row in rows]),
        failures=tuple(failures),
    )
