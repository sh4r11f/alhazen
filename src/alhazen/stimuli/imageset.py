"""Image sets: a folder of prepared pictures and the manifest that describes it.

A set is a directory::

    my-set/
      imageset.yaml      the manifest (this module's format)
      images/            one 8-bit PNG per item

The manifest names the set (``name``, ``version``), says how it was prepared
and what was measured (``preparation``, ``statistics``; written by
:mod:`alhazen.stimuli.imageprep`), and lists the items: ``id``, ``file``
(relative to the set's folder), ``sha256`` of the file's bytes, ``class`` (a
free label), ``source`` (a URL or text), ``licence``, optional ``notes``, and
the item's measured statistics.

The decision this module hides: what makes a set the same set. A session
records the manifest's checksum, and the manifest holds every file's
checksum, so the one number pins every pixel.

Checking and decoding are separate. :func:`load_image_set` checks every file
against the manifest without decoding a pixel: the checksum is computed by
streaming the file, and the format and size are read from its header. So a
set can be loaded, and an image stimulus's size and memory decided, before
any picture is in memory. A picture is decoded only by
:meth:`ImageSet.read`, which reads the file once, hashes the bytes it read
and decodes from those same bytes: what is decoded is always what was
verified, whatever happened to the file since the set was loaded. A file
that changed is refused at either point, naming it and both checksums.

Item ids and codes follow the contract the presentation table and the
recording share: an id is ``[A-Za-z0-9_.:/-]+``, and a session's codes are
the 1-based positions of its sorted ids (:func:`item_codes`); 0 means "no
item".
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
import yaml
from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator

from alhazen.config.models import Model
from alhazen.data.presentations import ITEM_ID, ItemSet, assign_item_codes
from alhazen.data.presentations import NO_ITEM_CODE as NO_ITEM_CODE
from alhazen.errors import ConfigError

log = logging.getLogger(__name__)

MANIFEST_NAME = "imageset.yaml"
IMAGES_DIR = "images"
MANIFEST_SCHEMA_VERSION = 1

# An item's id, as the shared presentation contract defines it.
# (data/presentations.py owns the contract; these are its names here.)
ITEM_ID_PATTERN = ITEM_ID

# The luminance of linear RGB under Rec. 709 primaries. A nominal choice for
# colour sets: the weights that are true of a rig are its three guns'
# measured luminances, which no file here knows.
REC709_WEIGHTS = (0.2126, 0.7152, 0.0722)


class _Record(Model):
    # `class` is a Python keyword, so the item's field is `class_` with the
    # file's key as its alias; both names are accepted when building one.
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class ItemStatistics(_Record):
    """What was measured of one item's file, after 8-bit quantization, in
    display-linear units (a file value ``v`` is ``(v / 255) **
    encoding_gamma`` of the range; for a colour item, the weighted sum of
    its three channels)."""

    # Over the pixels inside the aperture.
    mean: float
    rms_contrast: float
    michelson_contrast: float
    n_aperture_px: int
    # Over every pixel of the canvas, background included.
    mean_canvas: float
    rms_contrast_canvas: float
    min: float
    max: float


class ItemPreparation(_Record):
    """How one item got from its source to its file."""

    # The source's size and the rectangle it occupies on the canvas
    # (left, top, width, height in px; the rest is background).
    source_px: tuple[int, int]
    footprint_px: tuple[int, int, int, int]
    # The RMS contrast asked for, the largest that fits 0..1 without
    # clipping, and the one the item was given before quantization.
    requested_rms_contrast: float
    largest_rms_contrast: float
    achieved_rms_contrast: float
    contrast_lowered: bool = False


class ImageItem(_Record):
    id: str
    file: str
    sha256: str
    class_: str = Field(default="", alias="class")
    source: str
    licence: str
    notes: str | None = None
    statistics: ItemStatistics | None = None
    preparation: ItemPreparation | None = None

    @field_validator("id")
    @classmethod
    def _id_form(cls, value: str) -> str:
        if not ITEM_ID_PATTERN.fullmatch(value):
            raise ValueError(
                f"an item id is letters, digits and _ . : / - (one or more), got {value!r}"
            )
        return value

    @field_validator("sha256")
    @classmethod
    def _sha_form(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError(f"sha256 is 64 lower-case hex digits, got {value!r}")
        return value

    @field_validator("file")
    @classmethod
    def _file_inside(cls, value: str) -> str:
        parts = Path(value).parts
        if not value or Path(value).is_absolute() or ".." in parts or "\\" in value:
            raise ValueError(
                f"an item's file is a path inside the set's folder with forward slashes, "
                f"got {value!r}"
            )
        return value


class PreparationSettings(_Record):
    """How a set is prepared (:func:`alhazen.stimuli.imageprep.prepare_image`
    says what each setting does). Saved in the manifest, so the set says how
    it was made."""

    mode: Literal["grayscale", "colour"] = "grayscale"
    canvas_px: int = Field(default=256, ge=2)
    aperture: Literal["none", "circle"] = "none"
    # The aperture's outer diameter and the width of its raised-cosine edge,
    # both as fractions of the canvas side.
    aperture_diameter: float = Field(default=1.0, gt=0.0, le=1.0)
    edge_width: float = Field(default=0.1, ge=0.0, le=0.5)
    # Targets, in display-linear units, over the pixels inside the aperture.
    target_mean: float = Field(default=0.5, gt=0.0, lt=1.0)
    target_rms_contrast: float = Field(default=0.2, ge=0.0)
    on_clip: Literal["reject", "lower_contrast"] = "reject"
    # How a source file's values become linear: the sRGB transfer function
    # (photographs, almost every PNG and JPEG), or already linear.
    source_encoding: Literal["srgb", "linear"] = "srgb"
    # The exponent the files are encoded for: a file value is
    # linear ** (1 / encoding_gamma). 1.0 (the default) writes linear values,
    # for a window with the rig's gamma correction applied.
    encoding_gamma: float = Field(default=1.0, gt=0.0)
    luminance_weights: tuple[float, float, float] = REC709_WEIGHTS
    # How far an item's measured mean and RMS contrast may be from its
    # targets (absolute, in the units above) before `stimuli check` fails.
    mean_tolerance: float = Field(default=0.004, gt=0.0)
    contrast_tolerance: float = Field(default=0.01, gt=0.0)

    @model_validator(mode="after")
    def _edge_fits(self) -> PreparationSettings:
        if self.aperture == "circle" and self.edge_width > self.aperture_diameter / 2.0:
            raise ValueError(
                f"edge_width {self.edge_width} is wider than the aperture's radius "
                f"({self.aperture_diameter / 2.0}): the edge would cross the centre"
            )
        if abs(sum(self.luminance_weights) - 1.0) > 1e-6 or min(self.luminance_weights) < 0:
            raise ValueError(
                f"luminance_weights are three non-negative numbers that sum to 1, got "
                f"{list(self.luminance_weights)}"
            )
        return self


class RejectedItem(_Record):
    """An item preparation left out of the set, with the reason and the
    numbers behind it."""

    id: str
    reason: str
    requested_rms_contrast: float | None = None
    largest_rms_contrast: float | None = None


class ImageSetManifest(_Record):
    schema_version: int = MANIFEST_SCHEMA_VERSION
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    preparation: PreparationSettings | None = None
    # The spread of the items' measured statistics (imageprep.spread).
    statistics: dict[str, Any] | None = None
    items: tuple[ImageItem, ...]
    rejected: tuple[RejectedItem, ...] = ()

    @field_validator("version", mode="before")
    @classmethod
    def _version_text(cls, value: object) -> object:
        # `version: 1` in YAML is a number; a version is a label.
        return str(value) if isinstance(value, (int, float)) else value

    @model_validator(mode="after")
    def _checked(self) -> ImageSetManifest:
        if self.schema_version != MANIFEST_SCHEMA_VERSION:
            raise ValueError(
                f"schema_version {self.schema_version} is not one this alhazen reads "
                f"({MANIFEST_SCHEMA_VERSION})"
            )
        if not self.items:
            raise ValueError("an image set needs at least one item")
        ids = [item.id for item in self.items]
        twice = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
        if twice:
            raise ValueError(f"item ids are used twice: {twice}")
        files = [item.file for item in self.items]
        shared = sorted({name for name in files if files.count(name) > 1})
        if shared:
            raise ValueError(f"two items name the same file: {shared}")
        return self

    def as_yaml(self) -> str:
        data = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        if not data.get("rejected"):
            data.pop("rejected", None)
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def check_item_id(item_id: object) -> str:
    """``item_id`` if it is an item id (``[A-Za-z0-9_.:/-]+``), else a
    ConfigError saying what one is."""
    if not isinstance(item_id, str) or not ITEM_ID_PATTERN.fullmatch(item_id):
        raise ConfigError(
            f"an item id is letters, digits and _ . : / - (one or more), got {item_id!r}"
        )
    return item_id


def item_codes(ids: Iterable[str]) -> dict[str, int]:
    """The code for each item: the 1-based position of its id among the
    sorted ids. Sorted as plain strings (code point order), so the mapping
    depends on the set of ids and never on the order they were listed in.
    An id given twice is one item. 0 is "no item" and is never assigned.

    This is the shared presentation contract's assignment, and the same
    function: it calls ``alhazen.data.presentations.assign_item_codes``, the
    one place the codes are assigned. For the codes of
    a session that declares image sets, use :func:`session_item_codes`,
    which is what session.json records.
    """
    return assign_item_codes(check_item_id(item_id) for item_id in ids)


def session_item_codes(sets: Sequence[ImageSet]) -> dict[str, int]:
    """The item codes of a session that declares ``sets``
    (``Task.image_sets``): :func:`item_codes` over every set's ids together,
    so a code is unique in the session.

    The one mapping for a session: session.json's ``display.image_sets``
    records it and a task puts it in its events' payloads. An id that two
    sets share is refused, because it would name two pictures with one code.
    """
    owners: dict[str, str] = {}
    for entry in sets:
        if not isinstance(entry, ImageSet):
            raise ConfigError(
                f"Task.image_sets returns ImageSet objects (alhazen.stimuli.load_image_set), "
                f"got {type(entry).__name__}"
            )
        for item_id in entry.ids:
            if item_id in owners:
                raise ConfigError(
                    f"item id {item_id!r} is in image sets {owners[item_id]!r} and "
                    f"{entry.name!r}: a session's item ids are unique, because its codes are"
                )
            owners[item_id] = entry.name
    return item_codes(owners)


def session_item_set(sets: Sequence[ImageSet]) -> ItemSet:
    """The declared image sets as the presentation table's item set
    (``data.presentations.ItemSet``): every set's ids, each item's file
    checksum from its manifest, and the set each item belongs to. Its codes
    are :func:`session_item_codes`'s, so an id two sets share is refused
    here too. With one set the item set carries its name; with several it
    has no single name and every item names its own."""
    session_item_codes(sets)
    items = [item for entry in sets for item in entry.manifest.items]
    owner = {item.id: entry.name for entry in sets for item in entry.manifest.items}
    return ItemSet(
        sets[0].name if len(sets) == 1 else "",
        tuple(item.id for item in items),
        checksums={item.id: item.sha256 for item in items},
        sets=owner if len(sets) > 1 else {},
    )


def decode_png(raw: bytes, what: str) -> np.ndarray:
    """The picture in ``raw`` as uint8: ``(height, width)`` for an 8-bit
    greyscale file, ``(height, width, 3)`` for 8-bit RGB. Anything else (a
    palette, an alpha channel, 16 bits) is refused: a set's files are what
    preparation writes, and a converted file is a changed one."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw)) as picture:
            picture.load()
            mode = picture.mode
            pixels = np.asarray(picture)
    except Exception as error:
        raise ConfigError(f"{what} cannot be read as an image: {error}") from error
    if mode not in ("L", "RGB") or pixels.dtype != np.uint8:
        raise ConfigError(
            f"{what} is a {mode!r} image; an image set holds 8-bit greyscale ('L') or 8-bit "
            "RGB files, as `alhazen stimuli prepare` writes them"
        )
    return np.ascontiguousarray(pixels)


# How much of a file is read at a time when its checksum is computed.
_HASH_CHUNK_BYTES = 1024 * 1024

# The keys that make two image stimuli the same geometry of a set.
_GEOMETRY_KEYS = ("native_px", "size_px", "size_dva", "scale", "resampled")


class _Usage:
    """How image stimuli used a set since the last session record was
    built: one entry per distinct geometry, with how many stimuli were
    constructed with it and how many draw calls they made. ``generation``
    changes at each reset, so a stimulus kept from an earlier session
    registers again rather than writing into a discarded entry."""

    def __init__(self) -> None:
        self.generation = 0
        self.entries: list[dict[str, Any]] = []

    def reset(self) -> None:
        self.generation += 1
        self.entries = []

    def entry(self, geometry: Mapping[str, Any]) -> dict[str, Any]:
        key = {name: geometry[name] for name in _GEOMETRY_KEYS}
        for existing in self.entries:
            if all(existing[name] == key[name] for name in _GEOMETRY_KEYS):
                return existing
        created = {**key, "constructed": 0, "draw_calls": 0}
        self.entries.append(created)
        return created


@dataclass(frozen=True)
class ImageSet:
    """A manifest as it was read, and where its files are.

    ``manifest_sha256`` is the checksum of the manifest file's bytes: what a
    session records. :meth:`verify` checks the files without decoding them;
    pictures are decoded with :meth:`read`, which verifies the bytes it
    decodes every time.
    """

    root: Path
    manifest: ImageSetManifest
    manifest_sha256: str
    _by_id: dict[str, ImageItem] = field(default_factory=dict, repr=False, compare=False)
    # How image stimuli used this set (geometries, constructions, draw
    # calls): what session.json's display.image_sets.sets[].image_stimuli is
    # written from at the session's end.
    _usage: _Usage = field(default_factory=_Usage, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._by_id.update({item.id: item for item in self.manifest.items})

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def ids(self) -> tuple[str, ...]:
        """The item ids, in the manifest's order."""
        return tuple(item.id for item in self.manifest.items)

    @property
    def encoding_gamma(self) -> float:
        """The exponent the files are encoded for; 1.0 (linear values) for a
        set whose manifest does not say."""
        preparation = self.manifest.preparation
        return 1.0 if preparation is None else preparation.encoding_gamma

    def item(self, item_id: str) -> ImageItem:
        try:
            return self._by_id[item_id]
        except KeyError:
            raise ConfigError(
                f"image set {self.name!r} has no item {item_id!r}; it has {list(self.ids)}"
            ) from None

    def path(self, item_id: str) -> Path:
        return self.root / self.item(item_id).file

    @property
    def controlled(self) -> bool:
        """Whether the manifest records preparation settings, and with them
        target statistics that describe the files' pixels."""
        return self.manifest.preparation is not None

    def codes(self) -> dict[str, int]:
        """This set's item codes when it is the session's only set
        (:func:`session_item_codes` for a session's)."""
        return session_item_codes([self])

    def header(self, item_id: str) -> tuple[int, int, int, int]:
        """``(width, height, channels, file_bytes)`` of one item, from the
        file's header: nothing is decoded and nothing is verified. For
        planning (an image stimulus's geometry and memory budget before it
        loads anything). :meth:`read` is what verifies and decodes."""
        from PIL import Image

        item = self.item(item_id)
        path = self.root / item.file
        try:
            file_bytes = path.stat().st_size
            with Image.open(path) as picture:
                width, height = picture.size
                mode = picture.mode
        except Exception as error:
            raise ConfigError(
                f"image set {self.name!r}: item {item.id!r}'s file {item.file} cannot be "
                f"read as an image: {error}"
            ) from error
        if mode not in ("L", "RGB"):
            raise ConfigError(
                f"{item.file} (item {item.id!r}) is a {mode!r} image; an image set holds 8-bit "
                "greyscale ('L') or 8-bit RGB files, as `alhazen stimuli prepare` writes them"
            )
        return (width, height, 1 if mode == "L" else 3, file_bytes)

    # -- how image stimuli used the set ---------------------------------

    @property
    def usage_generation(self) -> int:
        """Changes whenever the usage record is reset (a new session)."""
        return self._usage.generation

    def usage_entry(self, geometry: Mapping[str, Any], *, constructed: bool) -> dict[str, Any]:
        """The usage entry for an image stimulus of this ``geometry``
        (``native_px``, ``size_px``, ``size_dva``, ``scale``,
        ``resampled``), created if it is new. ``constructed`` counts a
        construction; a stimulus kept from before the last reset registers
        with False. The stimulus adds to the entry's ``draw_calls``."""
        entry = self._usage.entry(geometry)
        if constructed:
            entry["constructed"] += 1
        return entry

    def image_stimuli(self) -> list[dict[str, Any]]:
        """A copy of the usage record: one entry per geometry, with
        ``constructed`` and ``draw_calls``."""
        return [dict(entry) for entry in self._usage.entries]

    def reset_usage(self) -> None:
        """Forget how the set was used. Called when a session's record is
        built, so one session's geometries are never reported by the next."""
        self._usage.reset()

    def read(self, item_id: str) -> np.ndarray:
        """One item's picture as uint8, from bytes that match the manifest.

        The file is read once; the checksum is of those bytes and the
        picture is decoded from them, so what is returned is what was
        verified."""
        item = self.item(item_id)
        path = self.root / item.file
        try:
            raw = path.read_bytes()
        except OSError as error:
            raise ConfigError(
                f"image set {self.name!r}: item {item.id!r}'s file {item.file} cannot be "
                f"read: {error.strerror or error}"
            ) from error
        self._refuse_changed(item, hashlib.sha256(raw).hexdigest())
        return decode_png(raw, f"{item.file} (item {item.id!r})")

    def verify(self) -> None:
        """Check every file against the manifest without decoding it: the
        checksum, computed by streaming the file in pieces, and the header
        (an 8-bit greyscale or RGB image). The first file that changed, is
        missing or is not such an image is refused, naming it.

        Constant memory whatever the pictures' size. :meth:`read` checks
        again, on the bytes it decodes."""
        for item in self.manifest.items:
            path = self.root / item.file
            digest = hashlib.sha256()
            try:
                with path.open("rb") as stream:
                    while chunk := stream.read(_HASH_CHUNK_BYTES):
                        digest.update(chunk)
            except OSError as error:
                raise ConfigError(
                    f"image set {self.name!r}: item {item.id!r}'s file {item.file} cannot be "
                    f"read: {error.strerror or error}"
                ) from error
            self._refuse_changed(item, digest.hexdigest())
            self.header(item.id)

    def _refuse_changed(self, item: ImageItem, found: str) -> None:
        if found != item.sha256:
            raise ConfigError(
                f"image set {self.name!r}: {item.file} (item {item.id!r}) is not the file the "
                f"manifest describes: sha256 {found}, manifest {item.sha256}. A changed "
                "picture is another stimulus. Restore the file, or prepare the set again "
                "under a new version"
            )


def manifest_path(set_dir: Path | str) -> Path:
    """The manifest of a set given as its folder or as the manifest itself."""
    path = Path(set_dir)
    return path if path.is_file() else path / MANIFEST_NAME


def load_image_set(set_dir: Path | str, *, verify: bool = True) -> ImageSet:
    """Read a set's manifest and, unless ``verify`` is False, check every
    file against it (:meth:`ImageSet.verify`): its checksum, by streaming
    the file, and its header. No picture is decoded, so loading a set costs
    no picture's memory, and an image stimulus decides its size and budget
    before the first decode. A ConfigError names the file that is wrong."""
    path = manifest_path(set_dir)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ConfigError(
            f"no image set at {set_dir}: {path.name} cannot be read "
            f"({error.strerror or error}). A set is a folder holding {MANIFEST_NAME} and "
            f"{IMAGES_DIR}/"
        ) from error
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path} is not a YAML manifest: {error}") from error
    if not isinstance(data, Mapping):
        raise ConfigError(f"{path} is not a manifest: it must be a mapping with name and items")
    try:
        manifest = ImageSetManifest.model_validate(data)
    except ValidationError as error:
        raise ConfigError(f"invalid image set manifest {path}:\n{error}") from error
    loaded = ImageSet(path.parent, manifest, hashlib.sha256(raw).hexdigest())
    if verify:
        loaded.verify()
    return loaded


# ----------------------------------------------------------------------
# What a session records
# ----------------------------------------------------------------------

NO_GAMMA = (
    "no stored gamma was applied to this display, so a pixel value of this set is a code "
    "value, not a fraction of the luminance range: the set's mean and contrast, computed "
    "in display-linear units, are not claimed as luminance on this display"
)
GAMMA_APPLIED = (
    "the rig's stored gamma was applied through the window's ramp, so a pixel value v of "
    "this set is the fraction v / 255 of the range between the fit's minimum and maximum "
    "luminance, to the accuracy of that fit"
)
SET_ENCODED = (
    "no stored gamma was applied; the set's files are encoded for a display exponent of "
    "{gamma:g}, and its statistics are luminance only if this display's response has that "
    "exponent, which nothing here measured"
)
DOUBLE_CORRECTION = (
    "the rig's stored gamma was applied AND the set's files are encoded for a display "
    "exponent of {gamma:g}: the correction is made twice, and the set's statistics are "
    "not luminance on this display. Prepare the set with encoding_gamma 1 for this rig"
)


def luminance_basis(gamma_record: Mapping[str, Any] | None, encoding_gamma: float) -> dict:
    """Whether a set's statistics are luminance on a display with this
    ``display.gamma`` record, and why: ``{claimed, basis, statement}``.

    ``claimed`` is True in one case only: a stored gamma was applied and the
    files hold linear values.
    """
    applied = bool(gamma_record and gamma_record.get("applied"))
    linear_files = abs(encoding_gamma - 1.0) < 1e-9
    if applied and linear_files:
        return {"claimed": True, "basis": "gamma_file", "statement": GAMMA_APPLIED}
    if applied:
        return {
            "claimed": False,
            "basis": "double_correction",
            "statement": DOUBLE_CORRECTION.format(gamma=encoding_gamma),
        }
    if linear_files:
        return {"claimed": False, "basis": "none", "statement": NO_GAMMA}
    return {
        "claimed": False,
        "basis": "set_encoding_assumed",
        "statement": SET_ENCODED.format(gamma=encoding_gamma),
    }


STATISTICS_SCOPE = (
    "the set's targets and each item's recorded statistics are of the file's own pixels: "
    "they apply to an image stimulus only where it draws one file pixel per screen pixel "
    "(image_stimuli[].resampled false). A resampled picture has other statistics, which "
    "nothing here measures"
)
USAGE_SCOPE = (
    "image_stimuli lists the geometries of the image stimuli built from the set in this "
    "session, with how many were constructed and how many draw calls they made. A draw "
    "call puts a picture in the back buffer; it is not evidence of a flip. What reached "
    "the screen, and when, is in the session's events"
)
# sets[].statistics_apply: whether the manifest's statistics apply to the
# image stimuli that made draw calls.
AS_PREPARED = "as_prepared"
RESAMPLED = "resampled"
NO_DRAW_CALLS = "no_draw_calls"
UNCONTROLLED = "no_targets"


def _statistics_apply(entry: ImageSet) -> str:
    if not entry.controlled:
        return UNCONTROLLED
    used = [usage for usage in entry.image_stimuli() if usage["draw_calls"] > 0]
    if not used:
        return NO_DRAW_CALLS
    return RESAMPLED if any(usage["resampled"] for usage in used) else AS_PREPARED


def image_sets_record(
    sets: Sequence[ImageSet], gamma_record: Mapping[str, Any] | None
) -> dict[str, Any]:
    """session.json's ``display.image_sets`` for a session that declares
    ``sets`` (``Task.image_sets``): each set's name, version and manifest
    checksum, the items with their session codes
    (:func:`session_item_codes`), the gamma in effect, and whether the sets'
    statistics are luminance on this display.

    Two separate questions are answered per set, and both must be yes for
    the manifest's mean and contrast to apply to what the session drew:

    - ``luminance``: do pixel values stand for luminance through this
      window's gamma? (:func:`luminance_basis`)
    - ``image_stimuli`` and ``statistics_apply``: did the image stimuli that
      drew the set use one file pixel per screen pixel? Not known when the
      session is built, because stimuli are built after;
      :func:`with_image_stimuli` fills it in at the session's end.

    Building the record starts each set's usage afresh
    (``ImageSet.reset_usage``), so a set object used by an earlier session
    brings none of that session's geometries into this one.

    The session says the same in its log (:func:`log_image_sets`).
    """
    if not sets:
        raise ConfigError("image_sets_record needs at least one image set")
    codes = session_item_codes(sets)
    gamma = dict(gamma_record) if gamma_record is not None else None
    records = []
    for entry in sets:
        # A set object reused from an earlier session starts this one clean.
        entry.reset_usage()
        preparation = entry.manifest.preparation
        records.append(
            {
                "name": entry.name,
                "version": entry.version,
                "manifest_sha256": entry.manifest_sha256,
                "encoding_gamma": entry.encoding_gamma,
                "targets": (
                    None
                    if preparation is None
                    else {
                        "mean": preparation.target_mean,
                        "rms_contrast": preparation.target_rms_contrast,
                        "canvas_px": preparation.canvas_px,
                    }
                ),
                "luminance": luminance_basis(gamma, entry.encoding_gamma),
                "statistics_scope": STATISTICS_SCOPE,
                "usage_scope": USAGE_SCOPE,
                # Filled in at the session's end (with_image_stimuli).
                "image_stimuli": [],
                "statistics_apply": _statistics_apply(entry),
                "items": [
                    {
                        "item": item.id,
                        "code": codes[item.id],
                        "class": item.class_,
                        "sha256": item.sha256,
                    }
                    for item in entry.manifest.items
                ],
            }
        )
    return {
        # The same record as display.gamma, repeated here so the sets and
        # the ramp they were shown through are read in one place.
        "gamma": gamma,
        "codes": codes,
        "sets": records,
    }


def with_image_stimuli(record: Mapping[str, Any], sets: Sequence[ImageSet]) -> dict[str, Any]:
    """``record`` (``display.image_sets``) completed with how image stimuli
    used each set in the session.

    ``image_stimuli``: one entry per geometry (file size, drawn size,
    scale, ``resampled``) with ``constructed`` (stimuli built with it in
    this session; 0 for one kept from before) and ``draw_calls``. A draw
    call is a request to draw into the back buffer, not a flip: it says the
    geometry was used, not what reached the screen.

    ``statistics_apply``, over the geometries that made draw calls:
    ``as_prepared`` when every one was one file pixel per screen pixel,
    ``resampled`` when any was not, ``no_draw_calls`` when there were none,
    ``no_targets`` for a set that records no preparation."""
    by_checksum = {entry.manifest_sha256: entry for entry in sets}
    completed = dict(record)
    completed["sets"] = []
    for written in record["sets"]:
        entry = by_checksum.get(written["manifest_sha256"])
        updated = dict(written)
        if entry is not None:
            updated["image_stimuli"] = entry.image_stimuli()
            updated["statistics_apply"] = _statistics_apply(entry)
        completed["sets"].append(updated)
    return completed


def log_image_sets(record: Mapping[str, Any] | None) -> None:
    """Say in the log what ``display.image_sets`` says: each set, its
    manifest checksum, and whether its statistics are luminance on this
    display. A set that is not luminance here is a warning. The session
    runner calls this once its log file is open, so session.log holds it."""
    for entry in (record or {}).get("sets", ()):
        luminance = entry["luminance"]
        log.log(
            logging.INFO if luminance["claimed"] else logging.WARNING,
            "image set %s %s (manifest sha256 %s, %d items): %s",
            entry["name"],
            entry["version"],
            entry["manifest_sha256"],
            len(entry["items"]),
            luminance["statement"],
        )
