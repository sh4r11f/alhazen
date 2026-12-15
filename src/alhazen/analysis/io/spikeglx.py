"""Reading SpikeGLX files: the meta, and the digital lines the sync rides on.

SpikeGLX writes a raw ``.bin`` of interleaved int16 samples and a ``.meta``
text file describing it. Sync pulses arrive on the NI stream's packed 16-bit
*digital word*: one channel whose bits are the physical lines. Getting an
event's pulse times means reading one bit of that word.

Two things this module refuses to guess. The sample rate comes from the meta,
never from the nominal rate an experimenter remembers — the pilot rig's NI
stream runs at 24999.92 Hz, and using 25000 drifts 3 ms over ten minutes,
which is more than the effects these recordings measure. And the file is
memory-mapped, never loaded: an hour of Neuropixels is tens of gigabytes and
no analysis here needs more than one column at a time.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from alhazen.errors import DataError

log = logging.getLogger(__name__)

# SpikeGLX writes interleaved signed 16-bit samples, always.
SAMPLE_DTYPE = np.dtype("<i2")
# Samples read at a time when scanning for edges. Big enough that the scan is
# not dominated by per-chunk overhead, small enough to stay off the heap.
DEFAULT_CHUNK_SAMPLES = 1_000_000


def parse_meta(meta_path: Path | str) -> dict[str, str]:
    """A ``.meta`` file as a dict of its ``key=value`` lines.

    Keys are kept exactly as written, including SpikeGLX's ``~`` prefixes, so
    a caller looking for a documented key name finds it.

    Read as UTF-8, and if the file is not UTF-8, read again with each
    undecodable byte replaced by U+FFFD and a warning naming the keys that
    lost one. SpikeGLX on Windows can write text values — a path with an
    accented folder name — in the local code page, and one such byte used to
    make the whole meta unreadable. Replacing is safe because every field
    this module interprets (rates, channel counts, sizes) is ASCII digits: a
    replaced byte there cannot pass for a number, so ``float``/``int`` still
    refuses it loudly; it can only land in a value that is used as text.
    """
    meta_path = Path(meta_path)
    if not meta_path.exists():
        raise DataError(f"SpikeGLX meta file not found: {meta_path}")
    raw = meta_path.read_bytes()
    try:
        text = raw.decode("utf-8")
        replaced = False
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        replaced = True
    meta: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        meta[key.strip()] = value.strip()
    if replaced:
        damaged = sorted(key for key, value in meta.items() if "�" in key + value)
        log.warning(
            "%s is not UTF-8; undecodable bytes were replaced with U+FFFD in: %s. "
            "Those values are text only — no number this module reads is among them "
            "unless it is listed here.",
            meta_path.name,
            ", ".join(damaged) or "(no key=value line)",
        )
    return meta


def sample_rate_hz(meta: dict[str, str]) -> float:
    """The stream's actual sampling rate.

    ``imSampRate`` for a Neuropixels stream, ``niSampRate`` for the NI-DAQ
    one, ``obSampRate`` for a OneBox. Which key is present says which stream
    this is.
    """
    for key in ("imSampRate", "niSampRate", "obSampRate", "fileSampRate"):
        if key in meta:
            try:
                return float(meta[key])
            except ValueError as error:
                raise DataError(f"{key}={meta[key]!r} is not a number") from error
    raise DataError(
        f"no sample-rate field in this meta (looked for imSampRate, niSampRate, "
        f"obSampRate, fileSampRate); present keys: {sorted(meta)[:20]}"
    )


def channel_count(meta: dict[str, str], source: Path | str | None = None) -> int:
    """``nSavedChans``: how many int16 channels each frame of the binary holds.

    ``source`` names the recording in an error. Anything but a positive
    integer is refused here, because every sample offset in the file is a
    multiple of it — a zero was a ZeroDivisionError further down, and a
    non-number a bare ValueError that named neither the file nor the field.
    """
    where = f" for {source}" if source is not None else ""
    if "nSavedChans" not in meta:
        raise DataError(f"meta{where} has no nSavedChans; present keys: {sorted(meta)[:20]}")
    value = meta["nSavedChans"]
    try:
        count = int(value)
    except ValueError as error:
        raise DataError(
            f"nSavedChans={value!r} in the meta{where} is not an integer channel count"
        ) from error
    if count <= 0:
        raise DataError(
            f"nSavedChans={value!r} in the meta{where}: a recording needs at least one "
            f"saved channel, so this meta cannot describe its binary"
        )
    return count


def has_digital_word(meta: dict[str, str]) -> bool:
    """Whether the last saved channel is the packed digital word.

    ``acqMnMaXaDw`` counts multiplexed-neural, multiplexed-aux, analog and
    digital-word channels; a non-zero fourth entry means the word is there.
    """
    spec = meta.get("acqMnMaXaDw")
    if not spec:
        return False
    parts = [part.strip() for part in spec.split(",")]
    if len(parts) != 4:
        return False
    try:
        return int(parts[3]) > 0
    except ValueError:
        return False


def _counts(
    meta: dict[str, str], key: str, n: int, source: Path | str | None = None
) -> tuple[int, ...] | None:
    """A comma-separated count field (``snsMnMaXaDw=0,0,2,1``). None only
    when the field is absent: one that is present and is not ``n``
    non-negative integers is refused, never read as if it were missing."""
    if key not in meta:
        return None
    where = f" for {source}" if source is not None else ""
    parts = [part.strip() for part in meta[key].split(",")]
    try:
        counts = tuple(int(part) for part in parts)
    except ValueError:
        counts = ()
    if len(counts) != n or any(count < 0 for count in counts):
        raise DataError(
            f"{key}={meta[key]!r} in the meta{where} is not {n} channel counts; the "
            f"layout of the binary is not read from a damaged field"
        )
    return counts


def stream_kind(meta: dict[str, str]) -> str:
    """``nidq``, ``imec`` or ``obx``: which kind of stream this meta describes."""
    kind = meta.get("typeThis", "").strip().lower()
    if kind in ("nidq", "imec", "obx"):
        return kind
    if "niSampRate" in meta:
        return "nidq"
    if "imSampRate" in meta:
        return "imec"
    if "obSampRate" in meta:
        return "obx"
    raise DataError(
        f"cannot tell which stream this meta describes (no typeThis, niSampRate, "
        f"imSampRate or obSampRate); present keys: {sorted(meta)[:20]}"
    )


# Per stream kind: the saved-counts key, the acquired-counts key, and the
# channel kinds in the order SpikeGLX lays them out in a timepoint.
_LAYOUT = {
    "nidq": ("snsMnMaXaDw", "acqMnMaXaDw", ("mn", "ma", "xa", "dw")),
    "imec": ("snsApLfSy", "acqApLfSy", ("ap", "lf", "sy")),
    "obx": ("snsXaDwSy", "acqXaDwSy", ("xa", "dw", "sy")),
}


def saved_subset(meta: dict[str, str], source: Path | str | None = None) -> list[int] | None:
    """``snsSaveChanSubset``: the acquired-stream indices of the channels
    saved, in file order; None when every channel was saved (``all``, or a
    meta without the field). A list that cannot be read is refused."""
    where = f" for {source}" if source is not None else ""
    if "snsSaveChanSubset" not in meta:
        return None
    text = meta["snsSaveChanSubset"].strip()
    if text.lower() == "all":
        return None
    saved: list[int] = []
    try:
        for part in text.split(","):
            first, colon, last = part.partition(":")
            start, stop = int(first), int(last) if colon else int(first)
            if start < 0 or stop < start:
                raise ValueError(part)
            saved.extend(range(start, stop + 1))
    except ValueError as error:
        raise DataError(
            f"snsSaveChanSubset={meta['snsSaveChanSubset']!r} in the meta{where} is "
            f"neither 'all' nor a channel list (e.g. 2,4,8,12:150)"
        ) from error
    if sorted(set(saved)) != saved:
        raise DataError(
            f"snsSaveChanSubset={meta['snsSaveChanSubset']!r} in the meta{where} is not "
            f"an increasing list of distinct channels"
        )
    return saved


def _ranges(names: tuple[str, ...], counts: tuple[int, ...]) -> dict[str, range]:
    ranges: dict[str, range] = {}
    start = 0
    for name, count in zip(names, counts, strict=True):
        ranges[name] = range(start, start + count)
        start += count
    return ranges


@dataclass(frozen=True)
class StreamLayout:
    """What a binary's columns are, and what they were in the acquired
    stream. ``saved``: channel kind → columns of the file. ``acquired``:
    channel kind → indices in the acquired stream. ``subset``: the acquired
    index of each saved column, or None when every channel was saved (the
    two numberings are then the same)."""

    kind: str
    saved: dict[str, range]
    acquired: dict[str, range]
    subset: tuple[int, ...] | None

    def column_of(self, acquired_index: int) -> int | None:
        """The file column holding an acquired channel; None: not saved."""
        if self.subset is None:
            return acquired_index
        try:
            return self.subset.index(acquired_index)
        except ValueError:
            return None


def stream_layout(meta: dict[str, str], source: Path | str | None = None) -> StreamLayout:
    """The layout of a binary, from its meta, or a refusal.

    The counts of channels *saved* (``snsMnMaXaDw`` on NI, ``snsApLfSy`` on
    a probe, ``snsXaDwSy`` on a OneBox) describe the file. The counts
    acquired (``acq...``) do not: SpikeGLX can save a subset
    (``snsSaveChanSubset``), and a recording that acquired the digital word
    and saved only analog channels has an analog channel last.

    Everything the meta says has to agree: the saved counts add up to
    ``nSavedChans``; a saved subset has that many entries and, sorted into
    the acquired layout, gives those counts; "all saved" means the saved and
    acquired counts are equal. A meta with only acquired counts (an old or
    hand-written file) is accepted when they add up to ``nSavedChans`` and
    no subset is named, which is the case where the two cannot differ.
    """
    where = f" for {source}" if source is not None else ""
    kind = stream_kind(meta)
    sns_key, acq_key, names = _LAYOUT[kind]
    n_saved = channel_count(meta, source=source)
    sns = _counts(meta, sns_key, len(names), source)
    acq = _counts(meta, acq_key, len(names), source)
    subset = saved_subset(meta, source)
    if sns is None and acq is None:
        raise DataError(
            f"the meta{where} has neither {sns_key} nor {acq_key}, so the layout of its "
            f"binary is unknown; present keys: {sorted(meta)[:20]}"
        )
    if sns is not None and sum(sns) != n_saved:
        raise DataError(
            f"{sns_key}={meta[sns_key]!r} in the meta{where} adds up to {sum(sns)} "
            f"channels, but nSavedChans={n_saved}: the meta does not describe its own binary"
        )
    if subset is None:
        if sns is None:
            assert acq is not None
            if sum(acq) != n_saved:
                raise DataError(
                    f"the meta{where} has no {sns_key}, and its {acq_key}="
                    f"{meta[acq_key]!r} (channels acquired) adds up to {sum(acq)} while "
                    f"nSavedChans={n_saved}: only some channels were saved, and nothing "
                    f"here says which. The digital word cannot be located, so no "
                    f"channel is taken for it"
                )
            sns = acq
        elif acq is not None and acq != sns:
            raise DataError(
                f"the meta{where} names no saved subset (snsSaveChanSubset absent or "
                f"'all'), yet {acq_key}={meta[acq_key]!r} and {sns_key}="
                f"{meta[sns_key]!r} differ: which acquired channels the file holds is "
                f"ambiguous, so none is taken"
            )
        return StreamLayout(kind, _ranges(names, sns), _ranges(names, acq or sns), None)
    if acq is None:
        raise DataError(
            f"the meta{where} names a saved subset (snsSaveChanSubset) but not what was "
            f"acquired ({acq_key}), so the kind of each saved channel is unknown"
        )
    if len(subset) != n_saved:
        raise DataError(
            f"snsSaveChanSubset in the meta{where} lists {len(subset)} channels, but "
            f"nSavedChans={n_saved}"
        )
    acquired = _ranges(names, acq)
    if subset[-1] >= sum(acq):
        raise DataError(
            f"snsSaveChanSubset in the meta{where} names channel {subset[-1]}, past the "
            f"{sum(acq)} acquired ({acq_key}={meta[acq_key]!r})"
        )
    by_kind = tuple(sum(1 for index in subset if index in acquired[name]) for name in names)
    if sns is not None and by_kind != sns:
        raise DataError(
            f"snsSaveChanSubset in the meta{where} saves {by_kind} channels by kind, but "
            f"{sns_key}={meta[sns_key]!r}: the meta contradicts itself"
        )
    return StreamLayout(kind, _ranges(names, by_kind), acquired, tuple(subset))


def saved_columns(meta: dict[str, str], source: Path | str | None = None) -> dict[str, range]:
    """Which columns of the binary hold which kind of channel."""
    return stream_layout(meta, source).saved


def digital_word_column(
    meta: dict[str, str],
    source: Path | str | None = None,
    *,
    word: int = 0,
    name: str | None = None,
) -> int:
    """The file column of the ``word``-th *acquired* 16-bit word of kind
    ``name`` (default: ``dw`` on NI, ``sy`` on a probe). Refused when the
    recording saved none, or did not save that one."""
    where = f" for {source}" if source is not None else ""
    layout = stream_layout(meta, source)
    if name is None:
        name = "sy" if layout.kind == "imec" else "dw"
    if len(layout.saved[name]) == 0:
        raise DataError(
            f"the recording{where} saved no {'SY' if name == 'sy' else 'digital'} word "
            f"({_LAYOUT[layout.kind][0]}), so it carries no "
            f"{'sync wave' if name == 'sy' else 'sync lines'}. Its last channel is not "
            f"one, and is not read as a word"
        )
    words = layout.acquired[name]
    if not 0 <= word < len(words):
        raise DataError(
            f"digital word {word} asked of a recording{where} that acquired {len(words)} "
            f"(bits 0..{16 * len(words) - 1})"
        )
    column = layout.column_of(words[word])
    if column is None:
        raise DataError(
            f"digital word {word} (acquired channel {words[word]}) was not saved "
            f"(snsSaveChanSubset={meta.get('snsSaveChanSubset')!r}){where}"
        )
    return column


# The bit of a probe's or a OneBox's SY word that carries the sync wave
# ("bit 6: Synchronization waveform", SpikeGLX Metadata_Help).
SY_SYNC_BIT = 6
IMEC_SYNC_BIT = SY_SYNC_BIT


@dataclass(frozen=True)
class SyncSource:
    """Where a stream records the run's shared sync square wave: file
    ``column``, and either ``bit`` of that 16-bit word (``digital``) or a
    crossing of ``threshold`` counts (``analog``; ``threshold_v`` is the
    meta's own ``syncNiThresh``). ``period_s`` is the wave's set period."""

    kind: str
    column: int
    bit: int | None = None
    threshold: float | None = None
    threshold_v: float | None = None
    period_s: float | None = None


def _number(
    meta: dict[str, str], key: str, source: Path | str | None, why: str, *, integer: bool = False
) -> float:
    """A numeric field that must be there to go on; refused when it is
    absent or not a number, saying what it was needed for."""
    where = f" for {source}" if source is not None else ""
    if key not in meta:
        raise DataError(f"the meta{where} has no {key}, needed {why}")
    try:
        value = float(int(meta[key])) if integer else float(meta[key])
    except ValueError as error:
        raise DataError(f"{key}={meta[key]!r} in the meta{where} is not a number") from error
    if not math.isfinite(value):
        raise DataError(f"{key}={meta[key]!r} in the meta{where} is not a finite number")
    return value


def sync_source(meta: dict[str, str], source: Path | str | None = None) -> SyncSource:
    """Where this stream's sync wave is, read from its own meta: never a
    channel a caller remembers, and never a guess.

    - A probe or a OneBox: bit 6 of its SY word.
    - NI, ``syncNiChanType=0``: ``syncNiChan`` is a bit of the acquired
      digital lines: word ``syncNiChan // 16``, bit ``syncNiChan % 16``.
    - NI, ``syncNiChanType=1``: ``syncNiChan`` is a channel index in the
      *acquired* stream (an MA or XA channel), and the edge is a crossing
      of ``syncNiThresh`` volts, converted to counts as SpikeGLX does:
      ``V = i * niAiRangeMax / niMaxInt / gain``. Without the threshold, the
      range or the gain the wave is not read: the midpoint of the trace is
      not SpikeGLX's threshold.

    The indexing follows SpikeGLX's own use of these fields (Metadata_Help;
    Src-run/Sync.cpp, Src-params/ConfigCtl.cpp, CniCfg::vToInt16).
    """
    where = f" for {source}" if source is not None else ""
    period: float | None = None
    if "syncSourcePeriod" in meta:
        period = _number(meta, "syncSourcePeriod", source, "for the sync wave's period")
        if period <= 0:
            raise DataError(f"syncSourcePeriod={meta['syncSourcePeriod']!r}{where} is not positive")
    if "syncSourceIdx" in meta and _number(meta, "syncSourceIdx", source, "", integer=True) == 0:
        raise DataError(
            f"the meta{where} says syncSourceIdx=0: the run was recorded with no sync "
            f"wave, so its streams cannot be aligned by one"
        )
    layout = stream_layout(meta, source)
    if layout.kind in ("imec", "obx"):
        column = digital_word_column(meta, source, name="sy")
        return SyncSource(kind="digital", column=column, bit=SY_SYNC_BIT, period_s=period)
    why = "to say where the NI stream records the sync wave; no channel is guessed"
    chan_type = int(_number(meta, "syncNiChanType", source, why, integer=True))
    chan = int(_number(meta, "syncNiChan", source, why, integer=True))
    if chan < 0:
        raise DataError(f"syncNiChan={chan} in the meta{where} is negative")
    if chan_type == 0:
        column = digital_word_column(meta, source, word=chan // 16)
        return SyncSource(kind="digital", column=column, bit=chan % 16, period_s=period)
    if chan_type != 1:
        raise DataError(f"syncNiChanType={chan_type} in the meta{where} is neither 0 nor 1")
    acquired = layout.acquired
    if chan in acquired["ma"]:
        gain = _number(meta, "niMAGain", source, "to convert syncNiThresh on an MA channel")
    elif chan in acquired["xa"]:
        gain = 1.0
    else:
        raise DataError(
            f"syncNiChan={chan} in the meta{where} is not an auxiliary analog channel of "
            f"the acquired stream (MA {_span(acquired['ma'])}, XA {_span(acquired['xa'])})"
        )
    analog_column = layout.column_of(chan)
    if analog_column is None:
        raise DataError(
            f"acquired channel {chan} carries the sync wave and was not saved "
            f"(snsSaveChanSubset={meta.get('snsSaveChanSubset')!r}){where}"
        )
    why = "to place the analog sync threshold; the trace's midpoint is not used instead"
    volts = _number(meta, "syncNiThresh", source, why)
    v_max = _number(meta, "niAiRangeMax", source, why)
    i_max = _number(meta, "niMaxInt", source, why) if "niMaxInt" in meta else 32768.0
    if v_max <= 0 or gain <= 0 or i_max <= 0:
        raise DataError(
            f"niAiRangeMax={v_max}, gain={gain}, niMaxInt={i_max} in the meta{where}: "
            f"each must be positive to convert the sync threshold"
        )
    counts = volts * gain * i_max / v_max
    if not -i_max <= counts < i_max:
        raise DataError(
            f"syncNiThresh={volts} V is {counts:.0f} counts on channel {chan}, outside "
            f"the 16-bit range{where}: no sample could cross it"
        )
    return SyncSource(
        kind="analog",
        column=analog_column,
        threshold=counts,
        threshold_v=volts,
        period_s=period,
    )


def _span(channels: range) -> str:
    return f"{channels.start}..{channels.stop - 1}" if len(channels) else "none"


@dataclass(frozen=True)
class RecordingIdentity:
    """Which binary a set of times is in the seconds of.

    ``key`` is what is compared: a digest of this exact file as it is on
    this machine now (resolved path, device, inode, size, modification
    time), joined with the metadata that defines its sample clock. Nothing
    is read from the binary. ``name`` is the file's base name, for people;
    it is never compared, since two recordings can share it. No directory
    appears in either: artifacts must not carry a machine's paths.

    The key is the same only for the same unmodified file. A copy, a move
    or a rewrite is a different key, so a session fit and a probe map made
    from two copies of one recording do not chain: make both from the same
    file. That is the conservative direction; the other is spikes assigned
    to the wrong session.

    ``stated_sha1`` is the meta's ``fileSHA1``, when it has one. It is what
    the sidecar *says* the binary's checksum is, it is not checked here
    (that would read the whole binary), and it is no part of the key: a
    copied or stale meta beside a different binary of the same size states
    the same checksum.
    """

    name: str
    kind: str
    key: str
    stated_sha1: str | None = None


def recording_identity(bin_path: Path | str, meta_path: Path | str) -> RecordingIdentity:
    """The identity of one binary as a clock (see RecordingIdentity)."""
    bin_path = Path(bin_path)
    meta = parse_meta(meta_path)
    stat = bin_path.stat()
    clock = (
        f"{sample_rate_hz(meta)!r} Hz, {channel_count(meta, source=meta_path)} channels, "
        f"{n_samples(bin_path, meta)} samples, first sample "
        f"{meta.get('firstSample', 'not stated').strip()}"
    )
    fingerprint = hashlib.sha256(
        "\n".join(
            [
                str(bin_path.resolve()),
                str(stat.st_dev),
                str(stat.st_ino),
                str(stat.st_size),
                str(stat.st_mtime_ns),
            ]
        ).encode()
    ).hexdigest()
    sha1 = meta.get("fileSHA1", "").strip().upper()
    return RecordingIdentity(
        name=bin_path.name,
        kind="local-file",
        key=f"local-file:{fingerprint} ({clock})",
        stated_sha1=sha1 if re.fullmatch(r"[0-9A-F]{40}", sha1) else None,
    )


def recording_id(bin_path: Path | str, meta_path: Path | str) -> str:
    """The comparable identity of one binary as a clock: the ``key`` of its
    :class:`RecordingIdentity`. Never the file's name, which is a label."""
    return recording_identity(bin_path, meta_path).key


def n_samples(bin_path: Path | str, meta: dict[str, str]) -> int:
    """Sample count, from the file's size.

    A file that is not a whole number of frames is truncated, or the meta
    beside it belongs to a different recording. Either way the caller must
    hear about it before any of it is interpreted as data.

    Whole frames alone cannot show a copy that stopped exactly between two
    frames, so when the meta records ``fileSizeBytes`` (SpikeGLX writes it
    at the end of a recording) the file must be exactly that size too.
    """
    bin_path = Path(bin_path)
    if not bin_path.exists():
        raise DataError(f"SpikeGLX binary not found: {bin_path}")
    n_channels = channel_count(meta, source=bin_path)
    frame_bytes = n_channels * SAMPLE_DTYPE.itemsize
    file_bytes = bin_path.stat().st_size
    if "fileSizeBytes" in meta:
        try:
            expected_bytes = int(meta["fileSizeBytes"])
        except ValueError as error:
            raise DataError(
                f"fileSizeBytes={meta['fileSizeBytes']!r} in the meta for {bin_path} is not "
                f"a byte count"
            ) from error
        if file_bytes != expected_bytes:
            raise DataError(
                f"{bin_path} is {file_bytes} bytes but its meta records "
                f"fileSizeBytes={expected_bytes} — the file is truncated (or was appended "
                f"to), or this meta describes a different recording"
            )
    if file_bytes % frame_bytes != 0:
        raise DataError(
            f"{bin_path} is {file_bytes} bytes, not a whole number of {frame_bytes}-byte "
            f"frames ({n_channels} channels x {SAMPLE_DTYPE.itemsize} bytes) — "
            f"the file is truncated, or this meta describes a different recording"
        )
    return file_bytes // frame_bytes


def memmap_bin(bin_path: Path | str, meta: dict[str, str]) -> np.memmap:
    """A lazily-read ``(n_samples, n_channels)`` view of the binary."""
    return np.memmap(
        bin_path,
        mode="r",
        dtype=SAMPLE_DTYPE,
        shape=(n_samples(bin_path, meta), channel_count(meta, source=bin_path)),
    )


@dataclass(frozen=True)
class BitEdges:
    """Rising and falling edges of one bit of a 16-bit digital word.

    ``rises`` and ``falls`` are int64 sample indices relative to file start.
    ``widths`` has one entry per rise: the pulse width in samples, or ``-1``
    when the bit stayed high through the end of the file (an unterminated
    level). ``falls`` holds the paired falling sample for every terminated
    rise (so ``len(falls) == int(np.sum(widths >= 0))``).
    """

    bit: int
    rises: np.ndarray
    falls: np.ndarray
    widths: np.ndarray
    rate_hz: float

    @property
    def rise_times_s(self) -> np.ndarray:
        return self.rises.astype(float) / self.rate_hz

    @property
    def fall_times_s(self) -> np.ndarray:
        return self.falls.astype(float) / self.rate_hz

    @property
    def has_unterminated(self) -> bool:
        return bool(np.any(self.widths < 0))


def scan_digital_word(
    bin_path: Path | str,
    meta_path: Path | str,
    *,
    word: int = 0,
    word_channel: int | None = None,
    min_width_samples: int = 2,
    chunk_samples: int = DEFAULT_CHUNK_SAMPLES,
) -> dict[int, BitEdges]:
    """Scan every bit of one 16-bit digital word for rising/falling edges.

    Pulses narrower than ``min_width_samples`` samples are dropped as chatter;
    an unterminated level still high at the end of the file is kept with
    ``width == -1``. Only bits with at least one surviving rise appear in the
    returned dict, keyed by bit index ``0..15``.
    """
    if min_width_samples < 1:
        raise DataError(f"min_width_samples must be at least 1, got {min_width_samples}")
    if chunk_samples < 1:
        raise DataError(f"chunk_samples must be at least 1, got {chunk_samples}")

    meta = parse_meta(meta_path)
    rate = sample_rate_hz(meta)
    if word_channel is None:
        word_channel = digital_word_column(meta, meta_path, word=word)
    data = memmap_bin(bin_path, meta)
    if not 0 <= word_channel < data.shape[1]:
        raise DataError(
            f"word_channel {word_channel} is outside this recording's {data.shape[1]} channels"
        )

    n_frames = data.shape[0]
    rise_parts: list[list[np.ndarray]] = [[] for _ in range(16)]
    fall_parts: list[list[np.ndarray]] = [[] for _ in range(16)]
    prev = np.zeros(16, dtype=np.int8)

    for start in range(0, n_frames, chunk_samples):
        stop = min(start + chunk_samples, n_frames)
        raw_word = np.asarray(data[start:stop, word_channel]).astype(np.uint16)
        if raw_word.size == 0:
            continue
        for bit in range(16):
            state = ((raw_word >> bit) & 1).astype(np.int8)
            delta = np.diff(np.concatenate(([prev[bit]], state)))
            r = np.flatnonzero(delta > 0)
            f = np.flatnonzero(delta < 0)
            if r.size:
                rise_parts[bit].append(r + start)
            if f.size:
                fall_parts[bit].append(f + start)
            prev[bit] = state[-1]

    out: dict[int, BitEdges] = {}
    for bit in range(16):
        rises = (
            np.concatenate(rise_parts[bit]).astype(np.int64, copy=False)
            if rise_parts[bit]
            else np.empty(0, dtype=np.int64)
        )
        falls = (
            np.concatenate(fall_parts[bit]).astype(np.int64, copy=False)
            if fall_parts[bit]
            else np.empty(0, dtype=np.int64)
        )
        if rises.size == 0:
            continue
        idx = np.searchsorted(falls, rises, side="right")
        valid = idx < falls.size
        widths = np.full(rises.size, -1, dtype=np.int64)
        widths[valid] = falls[idx[valid]] - rises[valid]
        keep = (widths >= min_width_samples) | (widths < 0)
        kept_rises = rises[keep]
        if kept_rises.size == 0:
            continue
        kept_widths = widths[keep]
        terminated = kept_widths >= 0
        kept_falls = kept_rises[terminated] + kept_widths[terminated]
        out[bit] = BitEdges(
            bit=bit,
            rises=kept_rises,
            falls=kept_falls,
            widths=kept_widths,
            rate_hz=rate,
        )
    return out


def digital_word_edges(
    bin_path: Path | str,
    meta_path: Path | str,
    *,
    bit_index: int,
    edge: str = "rising",
    word_channel: int | None = None,
    chunk_samples: int = DEFAULT_CHUNK_SAMPLES,
    min_width_samples: int = 1,
) -> np.ndarray:
    """Times, in seconds from the recording's start, of transitions on one bit.

    ``bit_index`` is a physical DAQ line, derived from the run's own config
    (analysis/sync.py) rather than hardcoded anywhere. With
    ``min_width_samples > 1``, pulses narrower than that many samples are
    dropped as chatter.
    """
    if edge not in ("rising", "falling", "both"):
        raise DataError(f"edge must be 'rising', 'falling' or 'both', got {edge!r}")
    if min_width_samples < 1:
        raise DataError(f"min_width_samples must be at least 1, got {min_width_samples}")

    meta = parse_meta(meta_path)
    rate = sample_rate_hz(meta)
    if bit_index < 0:
        raise DataError(f"bit_index must be 0 or more, got {bit_index}")
    if word_channel is None:
        # From the counts of channels saved, never "the last channel": that
        # is an analog channel when the word was not saved. Bits 16 and up
        # are in the second word, when the recording saved one.
        word_channel = digital_word_column(meta, meta_path, word=bit_index // 16)
        bit_index %= 16
    elif bit_index > 15:
        raise DataError(f"bit_index must be 0..15 for a 16-bit word, got {bit_index}")

    if min_width_samples > 1:
        scanned = scan_digital_word(
            bin_path,
            meta_path,
            word_channel=word_channel,
            min_width_samples=min_width_samples,
            chunk_samples=chunk_samples,
        )
        found_bit = scanned.get(bit_index)
        if found_bit is None:
            return np.empty(0, dtype=float)
        if edge == "rising":
            return found_bit.rise_times_s
        if edge == "falling":
            return found_bit.fall_times_s
        return np.sort(np.concatenate([found_bit.rise_times_s, found_bit.fall_times_s]))

    data = memmap_bin(bin_path, meta)
    mask = np.uint16(1 << bit_index)
    found: list[np.ndarray] = []
    # The last sample of the previous chunk, so an edge that falls exactly on
    # a chunk boundary is still seen. Without it, one edge per boundary
    # silently disappears — and a dropped pulse is exactly what alignment
    # cannot recover from.
    carried: np.ndarray | None = None

    for start in range(0, data.shape[0], chunk_samples):
        stop = min(start + chunk_samples, data.shape[0])
        word = np.asarray(data[start:stop, word_channel]).astype(np.uint16)
        high = (word & mask) != 0
        if carried is None:
            series, offset = high, 0
        else:
            series, offset = np.concatenate([carried, high]), 1
        if edge in ("rising", "both"):
            # flatnonzero finds the LOW sample of each (low, high) pair; +1
            # reports the first HIGH sample, which is when the line went up.
            found.append(np.flatnonzero(~series[:-1] & series[1:]) + 1 - offset + start)
        if edge in ("falling", "both"):
            found.append(np.flatnonzero(series[:-1] & ~series[1:]) + 1 - offset + start)
        carried = high[-1:]

    if not found:
        return np.empty(0, dtype=float)
    indices = np.sort(np.concatenate(found))
    log.info("bit %d: %d %s edges over %.1f s", bit_index, len(indices), edge, data.shape[0] / rate)
    return indices.astype(float) / rate


def analog_rising_edges(
    bin_path: Path | str,
    meta_path: Path | str,
    *,
    column: int,
    threshold: float,
    chunk_samples: int = DEFAULT_CHUNK_SAMPLES,
) -> np.ndarray:
    """Times, in seconds from the recording's start, at which one saved
    column rises through ``threshold``, in the file's own counts. Read in
    chunks, so a long recording is never loaded whole."""
    meta = parse_meta(meta_path)
    rate = sample_rate_hz(meta)
    data = memmap_bin(bin_path, meta)
    if not 0 <= column < data.shape[1]:
        raise DataError(f"column {column} is outside this recording's {data.shape[1]} channels")
    starts = range(0, data.shape[0], chunk_samples)
    found: list[np.ndarray] = []
    carried: np.ndarray | None = None
    for start in starts:
        above = np.asarray(data[start : start + chunk_samples, column]) > threshold
        series, offset = (above, 0) if carried is None else (np.concatenate([carried, above]), 1)
        found.append(np.flatnonzero(~series[:-1] & series[1:]) + 1 - offset + start)
        carried = above[-1:]
    if not found:
        return np.empty(0, dtype=float)
    return np.concatenate(found).astype(float) / rate


def sync_wave_edges(bin_path: Path | str, meta_path: Path | str) -> np.ndarray:
    """Rising edges of the run's shared sync square wave as this stream
    recorded it, in this stream's own seconds. Where the wave is, and for an
    analog channel its threshold, come from the stream's meta
    (``sync_source``)."""
    source = sync_source(parse_meta(meta_path), meta_path)
    if source.kind == "digital":
        assert source.bit is not None
        return digital_word_edges(
            bin_path,
            meta_path,
            bit_index=source.bit,
            edge="rising",
            word_channel=source.column,
        )
    assert source.threshold is not None
    return analog_rising_edges(
        bin_path, meta_path, column=source.column, threshold=source.threshold
    )


def analog_channel(
    bin_path: Path | str, meta_path: Path | str, *, channel: int
) -> tuple[np.ndarray, float]:
    """One analog channel and its sample rate — the photodiode's trace.

    Returned as raw int16 counts rather than volts: the photodiode analysis
    only needs edges, and converting to volts would need a gain this module
    would have to guess.
    """
    meta = parse_meta(meta_path)
    data = memmap_bin(bin_path, meta)
    if not 0 <= channel < data.shape[1]:
        raise DataError(f"channel {channel} is outside this recording's {data.shape[1]} channels")
    return np.asarray(data[:, channel]), sample_rate_hz(meta)


def find_run_files(run_dir: Path | str) -> dict[str, Path]:
    """The ``.bin``/``.meta`` pair of the NI stream in a SpikeGLX run.

    The NI stream is the one carrying sync; a run also holds the much larger
    neural streams, which nothing here reads.
    """
    run_dir = Path(run_dir)
    binaries = sorted(run_dir.rglob("*.nidq.bin"))
    if not binaries:
        raise DataError(
            f"no *.nidq.bin under {run_dir} — sync pulses are recorded on the NI stream, "
            f"and this run has none"
        )
    if len(binaries) > 1:
        raise DataError(
            f"{run_dir} holds {len(binaries)} NI binaries ({[p.name for p in binaries]}); "
            f"point at the single run whose sync you want"
        )
    bin_path = binaries[0]
    meta_path = bin_path.with_suffix(".meta")
    if not meta_path.exists():
        raise DataError(f"{bin_path.name} has no matching .meta beside it")
    return {"bin_path": bin_path, "meta_path": meta_path}


# <run>_g<gate>_t<trigger>.<stream>...: the name SpikeGLX gives a file, and
# CatGT a concatenated one (t "cat").
_RUN_NAME = re.compile(r"^(?P<run>.+)_g(?P<gate>\d+)_t(?P<trigger>\d+|cat)\.")


def run_identity(path: Path | str) -> tuple[str, int, str] | None:
    """(run name, gate, trigger) from a SpikeGLX or CatGT file name; None
    when the name does not carry them."""
    match = _RUN_NAME.match(Path(path).name)
    if match is None:
        return None
    return match.group("run"), int(match.group("gate")), match.group("trigger")


def same_run(files: dict[str, Path], what: str) -> None:
    """Refuse files whose names say they are from different runs, gates or
    triggers. A name that says nothing is not evidence either way."""
    named = {name: run_identity(path) for name, path in files.items()}
    known = {name: identity for name, identity in named.items() if identity is not None}
    if len(set(known.values())) > 1:
        listed = "; ".join(
            f"{name}: run {identity[0]!r} g{identity[1]} t{identity[2]}"
            for name, identity in sorted(known.items())
        )
        raise DataError(
            f"{what} are not from one run, gate and trigger ({listed}). Streams of "
            f"different recordings share no sync wave, and are not aligned to each other"
        )


_STREAM_FILE = re.compile(r"\.(nidq|imec\d+\.ap|imec\d+\.lf|obx\d+\.obx)\.bin$")


def find_streams(run_dir: Path | str) -> dict[str, dict[str, Path]]:
    """Every stream of a SpikeGLX run: ``{"nidq": {...}, "imec0": {...}}``,
    each with its ``bin_path`` and ``meta_path``.

    A probe is represented by its AP file (the one spikes are sorted from),
    or its LF file when no AP was saved. Two files for one stream (two
    gates or triggers under one directory) are refused: which one is meant
    is not this function's to choose.
    """
    run_dir = Path(run_dir)
    found: dict[str, dict[str, Path]] = {}
    bands: dict[str, str] = {}
    for bin_path in sorted(run_dir.rglob("*.bin")):
        match = _STREAM_FILE.search(bin_path.name)
        if match is None:
            continue
        stream, _, band = match.group(1).partition(".")
        if stream in found:
            if bands[stream] == "ap" and band == "lf":
                continue
            if not (bands[stream] == "lf" and band == "ap"):
                raise DataError(
                    f"{run_dir} holds more than one {stream} recording "
                    f"({found[stream]['bin_path'].name}, {bin_path.name}); point at the "
                    f"single run to align"
                )
        meta_path = bin_path.with_suffix(".meta")
        if not meta_path.exists():
            raise DataError(f"{bin_path.name} has no matching .meta beside it")
        found[stream] = {"bin_path": bin_path, "meta_path": meta_path}
        bands[stream] = band
    if not found:
        raise DataError(f"no SpikeGLX stream (*.nidq.bin, *.imec*.ap.bin) under {run_dir}")
    same_run({name: files["bin_path"] for name, files in found.items()}, "the stream files")
    return found
