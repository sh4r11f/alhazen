"""Aligning each stream of a recording to its NI stream.

A SpikeGLX run is several recordings, each on its own clock: the NI stream
that carries the session's TTLs, and one stream per probe. ``analysis.sync``
maps session time to NI time. Spike times are in a probe's time, so a second
map is needed per probe, and it comes from the one signal every stream
records: the run's shared sync square wave.

Three ways to get that map, all giving a :class:`StreamMap`:

- **edges**: read the wave's rising edges from both binaries (where the wave
  is comes from each stream's meta) and pair them one to one;
- **catgt**: the same pairing, on the edge files CatGT already extracted;
- **tprime**: take TPrime's own conversion, from a file of times in the
  probe's clock and TPrime's output for it.

The map is piecewise linear through the paired edges, as TPrime's is: within
a period the two clocks are taken to run at a constant ratio. The linear fit
over all pairs is reported beside it, because its residuals and its slope
are what say whether the pairing is believable.

What this cannot see: a pairing shifted by whole periods. The wave is
periodic, so edges are paired on the assumption that the streams of one run
started within a quarter period of each other, which SpikeGLX arranges. Two
files from different runs can pair cleanly and be wrong by seconds. Files
whose names say they are from different runs, gates or triggers are refused,
and every map carries that remaining ambiguity in words (``not_detectable``),
however good its fit.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from alhazen.analysis.io import spikeglx
from alhazen.analysis.sync import AcceptanceLimits, AlignmentFit, advisories
from alhazen.data.manifest import add_to_manifest
from alhazen.errors import DataError

log = logging.getLogger(__name__)

REFERENCE_STREAM = "nidq"
# The nominal period of SpikeGLX's sync wave, used only when neither meta
# nor the edges themselves say.
DEFAULT_SYNC_PERIOD_S = 1.0
# Fewer pairs than this is not a wave that ran through the recording.
MIN_PAIRS = 3


@dataclass(frozen=True)
class Clock:
    """Which binary's seconds a set of times is in, and whether that was
    shown or only supposed. ``recording`` is the binary's identity key
    (spikeglx.RecordingIdentity: fingerprint and sample clock), compared;
    ``name`` its base name, displayed. Unverified, ``recording`` is None."""

    recording: str | None = None
    name: str | None = None
    note: str = "nothing says which recording's clock these times are in"

    @property
    def verified(self) -> bool:
        return self.recording is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "recording_name": self.name,
            "recording": self.recording,
            "note": self.note,
        }


def clock_of(files: dict[str, Path], note: str) -> Clock:
    """The clock of one binary, for times read from it or checked against it."""
    identity = spikeglx.recording_identity(files["bin_path"], files["meta_path"])
    return Clock(recording=identity.key, name=identity.name, note=note)


@dataclass(frozen=True)
class StreamMap:
    """A map from one stream's seconds to the reference stream's seconds."""

    stream: str
    reference: str
    method: str  # "edges", "catgt" or "tprime"
    from_s: np.ndarray = field(repr=False)
    to_s: np.ndarray = field(repr=False)
    n_from: int
    n_to: int
    # The straight line through every pair: to = offset + scale * from.
    offset_s: float
    scale: float
    residual_rms_ms: float
    residual_max_ms: float
    limits: AcceptanceLimits | None = None
    warnings: tuple[str, ...] = ()
    # The wave's period: the one the meta set, else the median spacing of
    # the reference's edges. None for a TPrime import, which pairs nothing.
    period_s: float | None = None
    # What said these edges are the sync wave (the stream's meta, CatGT's
    # fyi file, the caller).
    evidence: str = ""
    # Each side of the map names the binary whose seconds it is in, or
    # says that nothing shows which. ``reference``: the clock ``to_s`` is
    # in (the raw NI binary); ``input``: the clock ``from_s`` is in (the
    # raw probe binary). A side is known only when its times were read from
    # that binary, or checked edge for edge against it: CatGT and TPrime
    # files are NOT assumed to keep a raw file's time origin, even for the
    # same run. The two sides are checked separately; one says nothing of
    # the other. Identities are spikeglx.RecordingIdentity keys.
    reference_clock: Clock = field(default_factory=lambda: Clock())
    input_clock: Clock = field(default_factory=lambda: Clock())

    @property
    def reference_recording(self) -> str | None:
        return self.reference_clock.recording

    @property
    def reference_verified(self) -> bool:
        return self.reference_clock.verified

    @property
    def reference_note(self) -> str:
        return self.reference_clock.note

    def require_same_clock(self, fit: AlignmentFit) -> None:
        """Refuse to chain this map with a session fit unless both are
        known to be on one NI recording's clock.

        This is about the reference side only. Whether the times being
        mapped (spike times) are in this map's input clock is a separate
        matter, stated in ``input_clock`` and not checked here.
        """
        clock = self.reference_clock
        if not clock.verified:
            raise DataError(
                f"the map of {self.stream} is not chained with the session fit: its "
                f"reference clock is unverified ({clock.note}). Spikes mapped "
                f"through it could land in the wrong session"
            )
        if fit.recording is None:
            raise DataError(
                f"the map of {self.stream} is not chained with this session fit: the fit "
                f"does not say which recording it was made against (it was fitted from "
                f"arrays; pass recording=...)"
            )
        if fit.recording != clock.recording:
            raise DataError(
                f"the map of {self.stream} refers to {clock.name or 'a recording'} "
                f"[{clock.recording}] and the session fit to "
                f"{fit.recording_name or 'a recording'} [{fit.recording}]: two different "
                f"clocks, whatever the files are called, and not chained"
            )

    @property
    def not_detectable(self) -> str:
        """What no residual of this map can show, said on every map."""
        if self.method == "tprime":
            return (
                "whether TPrime paired the right sync edges: a conversion off by whole "
                "sync periods maps as smoothly as a correct one"
            )
        period = "" if self.period_s is None else f" ({self.period_s:g} s)"
        return (
            f"a pairing shifted by a whole number of sync periods{period}: the wave is "
            f"periodic, so edges are paired on the assumption that both streams started "
            f"within a quarter period of each other"
        )

    @property
    def n_matched(self) -> int:
        return int(len(self.from_s))

    @property
    def drift_ppm(self) -> float:
        return (self.scale - 1.0) * 1e6

    # -- using it ------------------------------------------------------

    def to_reference(self, times_s: Any) -> np.ndarray:
        """This stream's seconds → the reference stream's seconds."""
        return _piecewise(np.asarray(times_s, dtype=float), self.from_s, self.to_s)

    def from_reference(self, times_s: Any) -> np.ndarray:
        """The reference stream's seconds → this stream's seconds."""
        return _piecewise(np.asarray(times_s, dtype=float), self.to_s, self.from_s)

    def reference_samples_to_stream_samples(
        self,
        reference_samples: Any,
        *,
        reference_rate_hz: float,
        stream_rate_hz: float,
    ) -> np.ndarray:
        """Reference (NI) sample indices → this stream's sample indices,
        through the observed sync-wave edge map (never a nominal rate ratio)."""
        if reference_rate_hz <= 0 or stream_rate_hz <= 0:
            raise DataError(
                f"sample rates must be positive (got reference={reference_rate_hz!r}, "
                f"stream={stream_rate_hz!r})"
            )
        ref_times_s = np.asarray(reference_samples, dtype=float) / float(reference_rate_hz)
        stream_times_s = self.from_reference(ref_times_s)
        return np.rint(stream_times_s * float(stream_rate_hz)).astype(np.int64)

    def session_to_stream(self, fit: AlignmentFit, session_times_s: Any) -> np.ndarray:
        """Session-clock seconds → this stream's seconds, through the
        session's fit to the reference stream. Refused unless this map's
        reference is verified to be the recording the fit was made against."""
        self.require_same_clock(fit)
        return self.from_reference(fit.to_neural(session_times_s))

    def stream_to_session(self, fit: AlignmentFit, stream_times_s: Any) -> np.ndarray:
        """This stream's seconds (spike times) → session-clock seconds.
        Refused unless this map's reference is verified to be the recording
        the fit was made against."""
        self.require_same_clock(fit)
        return fit.to_behavior(self.to_reference(stream_times_s))

    # -- keeping it ----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "written": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "stream": self.stream,
            "reference": self.reference,
            "method": self.method,
            "map": "piecewise linear through the paired edges",
            "n_from": int(self.n_from),
            "n_to": int(self.n_to),
            "n_matched": self.n_matched,
            "linear_offset_s": float(self.offset_s),
            "linear_scale": float(self.scale),
            "drift_ppm": float(self.drift_ppm),
            "residual_rms_ms": float(self.residual_rms_ms),
            "residual_max_ms": float(self.residual_max_ms),
            "limits": self.limits.to_dict() if self.limits is not None else None,
            "warnings": list(self.warnings),
            "sync_period_s": None if self.period_s is None else float(self.period_s),
            "evidence": self.evidence,
            "reference_clock": self.reference_clock.to_dict(),
            "input_clock": self.input_clock.to_dict(),
            "not_detectable": self.not_detectable,
        }

    def save(self, run_dir: Path | str, system: str = "spikeglx") -> Path:
        """Write the map beside the data: ``alignment_<system>_<stream>.yaml``
        and the paired times it is made of, ``..._edges.csv``. The pairs are
        the map; the yaml alone could not reproduce it."""
        run_dir = Path(run_dir)
        path = run_dir / f"alignment_{system}_{self.stream}.yaml"
        edges = run_dir / f"alignment_{system}_{self.stream}_edges.csv"
        data = self.to_dict()
        data["edges_file"] = edges.name
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        rows = [f"{self.stream}_s,{self.reference}_s"]
        rows.extend(
            f"{a!r},{b!r}" for a, b in zip(self.from_s.tolist(), self.to_s.tolist(), strict=True)
        )
        edges.write_text("\n".join(rows) + "\n", encoding="utf-8")
        add_to_manifest(run_dir, run_dir / "manifest.yaml", [path, edges])
        return path


def raw_ni_files(neural_run_dir: Path | str | None) -> dict[str, Path] | None:
    """The one raw NI binary under a recording directory, with its meta;
    None when there is not exactly one."""
    if neural_run_dir is None:
        return None
    bins = sorted(Path(neural_run_dir).rglob("*.nidq.bin"))
    if len(bins) != 1 or not bins[0].with_suffix(".meta").exists():
        return None
    return {"bin_path": bins[0], "meta_path": bins[0].with_suffix(".meta")}


def verify_reference(reference_edges_s: Any, raw: dict[str, Path] | None, what: str) -> Clock:
    """Whether a file of sync edges (CatGT's, TPrime's input, or the one
    TPrime was given as ``-tostream``) is in a raw binary's own seconds.

    It is when it holds the very edges the binary does: the same number,
    each within two samples of its counterpart. Concatenating, trimming or
    re-extracting changes the count or moves the edges, and then the two are
    different clocks however alike their names. The count matters: a file
    that starts a whole period late has every edge on top of a raw edge and
    one edge fewer.
    """
    if raw is None:
        return Clock(note=f"{what}: no single raw binary was given to check them against")
    name = raw["bin_path"].name
    try:
        own = spikeglx.sync_wave_edges(raw["bin_path"], raw["meta_path"])
        rate = spikeglx.sample_rate_hz(spikeglx.parse_meta(raw["meta_path"]))
    except DataError as error:
        return Clock(note=f"{what}: the sync wave of {name} is unreadable ({error})")
    edges = np.sort(np.asarray(reference_edges_s, dtype=float))
    if len(edges) != len(own):
        return Clock(
            note=(
                f"{what} hold {len(edges)} sync edges and {name} holds {len(own)}: not "
                f"the same span of one recording, so not the same time origin"
            )
        )
    tolerance_s = 2.0 / rate + 1e-6
    worst_s = float(np.max(np.abs(edges - own))) if len(own) else 0.0
    if len(own) < MIN_PAIRS or worst_s > tolerance_s:
        return Clock(
            note=(
                f"{what} differ from the sync edges of {name} by up to "
                f"{worst_s * 1000.0:.3f} ms ({len(own)} edges): a different time origin"
            )
        )
    return clock_of(
        raw,
        f"{what} are the sync edges of {name}: all {len(own)} within {tolerance_s * 1000.0:.3f} ms",
    )


def raw_stream_files(neural_run_dir: Path | str | None, stream: str) -> dict[str, Path] | None:
    """The one raw binary of a probe or OneBox stream under a recording
    directory; None when there is not exactly one to read."""
    if neural_run_dir is None:
        return None
    try:
        return spikeglx.find_streams(neural_run_dir).get(stream)
    except DataError:
        return None


def _same_run_and_gate(raw_bin: Path, others: dict[str, Path], what: str) -> None:
    """Refuse files that name a different run or gate than the raw NI
    binary. The trigger is not compared: CatGT's is ``cat``."""
    raw = spikeglx.run_identity(raw_bin)
    if raw is None:
        return
    for name, path in sorted(others.items()):
        identity = spikeglx.run_identity(path)
        if identity is not None and identity[:2] != raw[:2]:
            raise DataError(
                f"{what} for {name} ({path.name}) is from run {identity[0]!r} g{identity[1]}, "
                f"and the NI recording the session is fitted against ({raw_bin.name}) is "
                f"run {raw[0]!r} g{raw[1]}: different recordings are not combined"
            )


def _piecewise(times: np.ndarray, source: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Linear interpolation through the pairs; outside them, the nearest
    segment's own slope carried on (np.interp would hold the end value)."""
    result = np.interp(times, source, target)
    head = (target[1] - target[0]) / (source[1] - source[0])
    tail = (target[-1] - target[-2]) / (source[-1] - source[-2])
    before, after = times < source[0], times > source[-1]
    result = np.where(before, target[0] + head * (times - source[0]), result)
    return np.where(after, target[-1] + tail * (times - source[-1]), result)


def pair_sync_edges(
    from_edges_s: Any, to_edges_s: Any, period_s: float | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """Pair two streams' records of one square wave, one to one.

    Each edge is paired with the nearest edge of the other stream, and only
    when they are within a quarter period: nearer than that there is one
    candidate, further and the edge has no partner (a stream that started
    late or stopped early). An edge claimed twice is refused.
    """
    a = np.sort(np.asarray(from_edges_s, dtype=float))
    b = np.sort(np.asarray(to_edges_s, dtype=float))
    if len(a) < MIN_PAIRS or len(b) < MIN_PAIRS:
        raise DataError(
            f"a sync wave needs at least {MIN_PAIRS} edges in each stream: got {len(a)} "
            f"and {len(b)}"
        )
    if period_s is None:
        period_s = float(np.median(np.diff(b)))
    if not period_s > 0:
        raise DataError(f"the sync wave's period is {period_s!r}; it must be positive")
    insertion = np.searchsorted(b, a)
    right = np.minimum(insertion, len(b) - 1)
    left = np.maximum(insertion - 1, 0)
    nearest = np.where(np.abs(b[left] - a) < np.abs(b[right] - a), left, right)
    keep = np.abs(b[nearest] - a) <= period_s / 4.0
    chosen = nearest[keep]
    if len(np.unique(chosen)) != len(chosen):
        raise DataError(
            "two edges of one stream are nearest the same edge of the other: these are "
            "not two records of one square wave (a noisy channel, or the wrong one)"
        )
    return a[keep], b[chosen]


def map_from_edges(
    stream: str,
    from_edges_s: Any,
    to_edges_s: Any,
    *,
    reference: str = REFERENCE_STREAM,
    method: str = "edges",
    period_s: float | None = None,
    limits: AcceptanceLimits | None = None,
    paired: bool = False,
    evidence: str = "",
    clock: Clock | None = None,
    input_clock: Clock | None = None,
) -> StreamMap:
    """Build a stream's map from its edges and the reference's.

    ``paired``: the two arrays are already pair for pair (TPrime's input and
    output), so nothing is matched.
    """
    clock = clock or Clock()
    if paired:
        a = np.asarray(from_edges_s, dtype=float)
        b = np.asarray(to_edges_s, dtype=float)
        if len(a) != len(b):
            raise DataError(
                f"{stream}: {len(a)} times in and {len(b)} out; a converted file has one "
                f"output per input"
            )
        order = np.argsort(a)
        a, b = a[order], b[order]
        n_from, n_to = len(a), len(b)
    else:
        n_from, n_to = len(np.asarray(from_edges_s)), len(np.asarray(to_edges_s))
        if period_s is None and n_to >= 2:
            period_s = float(np.median(np.diff(np.sort(np.asarray(to_edges_s, dtype=float)))))
        a, b = pair_sync_edges(from_edges_s, to_edges_s, period_s)
    if len(a) < MIN_PAIRS:
        raise DataError(
            f"{stream}: only {len(a)} of {n_from} sync edges found a partner among the "
            f"{n_to} of {reference}; the two do not record the same wave"
        )
    if np.any(np.diff(a) <= 0) or np.any(np.diff(b) <= 0):
        raise DataError(f"{stream}: the paired times are not strictly increasing")
    design = np.column_stack([np.ones_like(a), a - a[0]])
    (intercept, scale), *_ = np.linalg.lstsq(design, b, rcond=None)
    residuals_ms = (b - (intercept + scale * (a - a[0]))) * 1000.0
    rms_ms = float(np.sqrt(np.mean(residuals_ms**2)))
    max_ms = float(np.max(np.abs(residuals_ms)))
    drift_ppm = (float(scale) - 1.0) * 1e6
    if limits is not None:
        limits.check(f"the map of {stream} to {reference}", rms_ms, max_ms, drift_ppm)
    notes = advisories(rms_ms, drift_ppm) if limits is None else ()
    for note in notes:
        log.warning("%s to %s: %s", stream, reference, note)
    log.info(
        "%s to %s (%s): %d of %d edges paired, %.4f ms rms, %.1f ppm",
        stream,
        reference,
        method,
        len(a),
        n_from,
        rms_ms,
        drift_ppm,
    )
    return StreamMap(
        stream=stream,
        reference=reference,
        method=method,
        from_s=a,
        to_s=b,
        n_from=n_from,
        n_to=n_to,
        offset_s=float(intercept - scale * a[0]),
        scale=float(scale),
        residual_rms_ms=rms_ms,
        residual_max_ms=max_ms,
        limits=limits,
        warnings=notes,
        period_s=None if paired else period_s,
        evidence=evidence,
        reference_clock=clock,
        input_clock=input_clock or Clock(),
    )


def align_streams(
    neural_run_dir: Path | str | None = None,
    *,
    catgt_dir: Path | str | None = None,
    catgt_files: dict[str, Path | str] | None = None,
    limits: AcceptanceLimits | None = None,
) -> dict[str, StreamMap]:
    """A map to the NI stream for every probe of a run.

    With ``catgt_dir``, the edges are the ones CatGT extracted there (see
    :func:`catgt_sync_files` for how each stream's file is chosen;
    ``catgt_files`` is the caller choosing); otherwise they are read from
    the binaries, each stream's wave located by its own meta.
    """
    period: float | None = None
    raw_ni = raw_ni_files(neural_run_dir)
    if catgt_dir is not None or catgt_files:
        if raw_ni is not None:
            named = {name: Path(path) for name, path in (catgt_files or {}).items()}
            if catgt_dir is not None:
                named.update({one.path.name: one.path for one in _extractions(Path(catgt_dir))})
            _same_run_and_gate(raw_ni["bin_path"], named, "the CatGT edge file")
        ni_meta = _ni_meta(neural_run_dir, catgt_dir)
        chosen = catgt_sync_files(
            catgt_dir,
            ni_meta=ni_meta,
            files=catgt_files,
            stream_metas=_stream_metas(neural_run_dir, catgt_dir),
        )
        edges = {name: read_times(path) for name, (path, _) in chosen.items()}
        evidence = {name: f"{path.name}: {said}" for name, (path, said) in chosen.items()}
        method = "catgt"
        if ni_meta is not None and "syncSourcePeriod" in ni_meta:
            period = spikeglx.sync_source(ni_meta).period_s
        # CatGT's NI edges are a reference of their own until shown to be
        # the raw NI binary's: tcat output is not assumed to keep its origin.
        clock = (
            verify_reference(
                edges[REFERENCE_STREAM],
                raw_ni,
                f"CatGT's NI edges ({chosen[REFERENCE_STREAM][0].name})",
            )
            if REFERENCE_STREAM in edges
            else Clock()
        )
        # Likewise each probe's CatGT edges against that probe's raw binary.
        input_clocks = {
            name: verify_reference(
                edges[name],
                raw_stream_files(neural_run_dir, name),
                f"CatGT's {name} edges ({chosen[name][0].name})",
            )
            for name in edges
            if name != REFERENCE_STREAM
        }
    else:
        if neural_run_dir is None:
            raise DataError("no recording directory and no CatGT directory to read edges from")
        streams = spikeglx.find_streams(neural_run_dir)
        edges = {
            name: spikeglx.sync_wave_edges(files["bin_path"], files["meta_path"])
            for name, files in streams.items()
        }
        evidence = {name: f"{files['meta_path'].name}" for name, files in streams.items()}
        method = "edges"
        periods = {
            name: spikeglx.sync_source(spikeglx.parse_meta(files["meta_path"])).period_s
            for name, files in streams.items()
        }
        stated = {value for value in periods.values() if value is not None}
        if len(stated) > 1:
            raise DataError(
                f"the streams' metas give different sync periods ({periods}); they do "
                f"not describe one shared wave"
            )
        period = stated.pop() if stated else None
        clock = Clock()
        if REFERENCE_STREAM in streams:
            ni = streams[REFERENCE_STREAM]
            clock = clock_of(ni, f"the reference edges were read from {ni['bin_path'].name} itself")
        input_clocks = {
            name: clock_of(files, f"the edges were read from {files['bin_path'].name} itself")
            for name, files in streams.items()
            if name != REFERENCE_STREAM
        }
    if REFERENCE_STREAM not in edges:
        raise DataError(
            f"no {REFERENCE_STREAM} sync edges found; the session's TTLs are on the NI "
            f"stream, so that is what each probe is mapped to"
        )
    others = sorted(name for name in edges if name != REFERENCE_STREAM)
    if not others:
        raise DataError("the recording holds no stream but the NI one: no probe to align")
    return {
        name: map_from_edges(
            name,
            edges[name],
            edges[REFERENCE_STREAM],
            method=method,
            period_s=period,
            limits=limits,
            evidence=f"{evidence[name]}; {evidence[REFERENCE_STREAM]}",
            clock=clock,
            input_clock=input_clocks[name],
        )
        for name in others
    }


def _ni_meta(
    neural_run_dir: Path | str | None, catgt_dir: Path | str | None
) -> dict[str, str] | None:
    """The NI stream's meta, to say which CatGT extraction is the sync
    wave: the recording's own, else the one CatGT wrote beside its output.
    None when there is not exactly one to read."""
    for directory in (neural_run_dir, catgt_dir):
        if directory is None:
            continue
        metas = sorted(Path(directory).rglob("*.nidq.meta"))
        if len(metas) == 1:
            return spikeglx.parse_meta(metas[0])
    return None


def _stream_metas(*directories: Path | str | None) -> dict[str, dict[str, str]]:
    """Each probe's or OneBox's meta, to say which word of its file is SY:
    the recording's own, else the one CatGT wrote. A stream with more than
    one meta in a directory gets none."""
    found: dict[str, dict[str, str]] = {}
    for directory in directories:
        if directory is None:
            continue
        here: dict[str, list[Path]] = {}
        for path in sorted(Path(directory).rglob("*.meta")):
            match = re.search(r"\.(imec\d+|obx\d+)\.(ap|lf|obx)\.meta$", path.name)
            if match is not None:
                here.setdefault(match.group(1), []).append(path)
        for stream, paths in here.items():
            # The AP and LF files of one probe share its SY word.
            ap = [path for path in paths if ".ap." in path.name] or paths
            if stream not in found and len(ap) == 1:
                found[stream] = spikeglx.parse_meta(ap[0])
    return found


# CatGT names an extraction after its parameters (CatGT ReadMe, Extractors):
# -xd=2,0,384,6,500 -> <run>_g0_tcat.imec0.ap.xd_384_6_500.txt (word, bit,
# ms); an -xa file carries the word and the ms only. A trailing field is the
# tolerance, when one was given. ms is half the sync period for the wave.
_CATGT_FILE = re.compile(
    r"\.(?P<stream>nidq|imec\d+|obx\d+)(?:\.(?:ap|lf|obx))?"
    r"\.(?P<kind>xd|xa)_(?P<fields>\d+(?:_\d+)*)\.txt$"
)
# "sync_imec3=path/run_name_g0_tcat.imec3.ap.xd_384_6_500.txt" in CatGT's
# <run>_g<N>_fyi.txt: CatGT's own statement of which file is a stream's sync.
_FYI_SYNC = re.compile(r"^sync_(?P<stream>nidq|ni|imec\d+|obx\d+)=(?P<path>.+)$")


@dataclass(frozen=True)
class _Extraction:
    path: Path
    stream: str
    kind: str  # "xd" or "xa"
    word: int
    bit: int | None
    span_ms: int


def _extractions(catgt_dir: Path) -> list[_Extraction]:
    found = []
    for path in sorted(catgt_dir.rglob("*.txt")):
        match = _CATGT_FILE.search(path.name)
        if match is None:
            continue
        fields = [int(value) for value in match.group("fields").split("_")]
        kind = match.group("kind")
        if kind == "xd" and len(fields) >= 3:
            word, bit, span = fields[0], fields[1], fields[2]
        elif kind == "xa" and len(fields) >= 2:
            word, bit, span = fields[0], None, fields[1]
        else:
            continue
        found.append(_Extraction(path, match.group("stream"), kind, word, bit, span))
    return found


def _fyi_sync(catgt_dir: Path) -> dict[str, str]:
    """Stream → file name, from the ``sync_...=`` lines of CatGT's fyi
    file. Only the file's name is kept: the path is the machine's that ran
    CatGT."""
    named: dict[str, str] = {}
    for fyi in sorted(catgt_dir.rglob("*_fyi.txt")):
        for line in fyi.read_text(encoding="utf-8", errors="replace").splitlines():
            match = _FYI_SYNC.match(line.strip())
            if match is None:
                continue
            stream = "nidq" if match.group("stream") == "ni" else match.group("stream")
            name = re.split(r"[\\/]", match.group("path").strip())[-1]
            if named.setdefault(stream, name) != name:
                raise DataError(
                    f"CatGT's fyi files under {catgt_dir} name two sync files for "
                    f"{stream} ({named[stream]}, {name})"
                )
    return named


def catgt_sync_files(
    catgt_dir: Path | str | None,
    *,
    ni_meta: dict[str, str] | None = None,
    files: dict[str, Path | str] | None = None,
    stream_metas: dict[str, dict[str, str]] | None = None,
) -> dict[str, tuple[Path, str]]:
    """Which CatGT file holds each stream's sync-wave edges, and what said
    so. A pulse width alone is not evidence: any line that happens to pulse
    for half a second would qualify. Per stream, in order:

    1. the caller's own choice (``files``);
    2. CatGT's fyi file (``sync_imec0=...``);
    3. the extraction's parameters, read from its name, matching where the
       stream's own meta puts the wave: bit 6 of the SY word, whose column
       comes from the probe's or OneBox's meta (``stream_metas``), and for
       NI the word and bit, or analog channel, that ``ni_meta`` names. Bit
       6 of some word is not evidence: without the meta nothing says the
       word is SY.

    A stream with extractions and none of these is refused, as are two
    candidates for one stream, files from different runs or gates, and a
    pulse width that is not half the sync period.
    """
    chosen: dict[str, tuple[Path, str]] = {}
    for stream, path in (files or {}).items():
        path = Path(path)
        if not path.exists():
            raise DataError(f"the CatGT edge file given for {stream} does not exist: {path}")
        chosen[stream] = (path, "chosen by the caller")
    if catgt_dir is not None:
        catgt_dir = Path(catgt_dir)
        extractions = _extractions(catgt_dir)
        if not extractions and not chosen:
            raise DataError(
                f"no CatGT edge file (*.xd_<word>_<bit>_<ms>.txt, *.xa_<word>_<ms>.txt) "
                f"under {catgt_dir}"
            )
        fyi = _fyi_sync(catgt_dir)
        ni_source = spikeglx.sync_source(ni_meta) if ni_meta is not None else None
        for stream in sorted({one.stream for one in extractions} - set(chosen)):
            mine = [one for one in extractions if one.stream == stream]
            if stream in fyi:
                named = [one for one in mine if one.path.name == fyi[stream]]
                if len(named) != 1:
                    raise DataError(
                        f"CatGT's fyi file names {fyi[stream]} as the sync edges of "
                        f"{stream}, and {len(named)} such file(s) are under {catgt_dir}"
                    )
                chosen[stream] = (named[0].path, "named in CatGT's fyi file")
                continue
            if stream == "nidq":
                if ni_source is None:
                    raise DataError(
                        f"{len(mine)} CatGT extraction(s) for the NI stream under "
                        f"{catgt_dir}, and nothing says which is the sync wave: no fyi "
                        f"entry and no single nidq meta to read syncNiChan from. Name "
                        f"the file (--catgt-edges nidq=FILE)"
                    )
                if ni_source.kind == "digital":
                    matching = [
                        one
                        for one in mine
                        if one.kind == "xd"
                        and (one.word, one.bit) == (ni_source.column, ni_source.bit)
                    ]
                    said = f"word {ni_source.column} bit {ni_source.bit}, as the NI meta says"
                else:
                    matching = [
                        one for one in mine if one.kind == "xa" and one.word == ni_source.column
                    ]
                    said = f"analog channel {ni_source.column}, as the NI meta says"
            else:
                if stream not in (stream_metas or {}):
                    raise DataError(
                        f"{len(mine)} CatGT extraction(s) for {stream} under {catgt_dir}, "
                        f"and nothing says which word of that stream is SY: no fyi entry "
                        f"and no single {stream} meta. Name the file "
                        f"(--catgt-edges {stream}=FILE)"
                    )
                sy = spikeglx.sync_source((stream_metas or {})[stream])
                matching = [
                    one
                    for one in mine
                    if one.kind == "xd" and (one.word, one.bit) == (sy.column, sy.bit)
                ]
                said = f"word {sy.column} bit {sy.bit}: the SY word, as the {stream} meta says"
            if len(matching) != 1:
                raise DataError(
                    f"{len(matching)} CatGT extraction(s) for {stream} are on the sync "
                    f"wave's channel ({said}) among "
                    f"{', '.join(one.path.name for one in mine)}. Name the file "
                    f"(--catgt-edges {stream}=FILE)"
                )
            chosen[stream] = (matching[0].path, said)
    if not chosen:
        raise DataError("no CatGT edge file was found or given")
    spikeglx.same_run({name: path for name, (path, _) in chosen.items()}, "the CatGT edge files")
    spans = {}
    for name, (path, _) in chosen.items():
        match = _CATGT_FILE.search(path.name)
        if match is not None:
            spans[name] = int(
                match.group("fields").split("_")[2 if match.group("kind") == "xd" else 1]
            )
    if len(set(spans.values())) > 1:
        raise DataError(
            f"the chosen CatGT edge files were extracted with different pulse widths "
            f"({spans} ms): they are not one shared wave"
        )
    if ni_meta is not None and spans and "syncSourcePeriod" in ni_meta:
        half_ms = float(ni_meta["syncSourcePeriod"]) * 500.0
        span = next(iter(spans.values()))
        if abs(span - half_ms) > 0.2 * half_ms:
            raise DataError(
                f"the chosen CatGT edge files hold {span} ms pulses, and half the sync "
                f"period (syncSourcePeriod={ni_meta['syncSourcePeriod']}) is "
                f"{half_ms:g} ms: these are not the sync wave"
            )
    return chosen


def catgt_sync_edges(
    catgt_dir: Path | str,
    *,
    ni_meta: dict[str, str] | None = None,
    files: dict[str, Path | str] | None = None,
) -> dict[str, np.ndarray]:
    """The sync-wave edge times CatGT wrote, per stream, in seconds."""
    chosen = catgt_sync_files(catgt_dir, ni_meta=ni_meta, files=files)
    return {stream: read_times(path) for stream, (path, _) in chosen.items()}


def read_times(path: Path | str) -> np.ndarray:
    """A CatGT or TPrime file of times in seconds: one per line, or .npy."""
    path = Path(path)
    if not path.exists():
        raise DataError(f"times file not found: {path}")
    times: np.ndarray
    try:
        if path.suffix == ".npy":
            times = np.asarray(np.load(path), dtype=float).ravel()
        else:
            text = path.read_text(encoding="utf-8").split()
            times = np.asarray([float(value) for value in text], dtype=float)
    except ValueError as error:
        raise DataError(f"{path} is not a file of times in seconds: {error}") from error
    if not np.all(np.isfinite(times)):
        raise DataError(f"{path} holds a time that is not a finite number")
    return times


def map_from_tprime(
    stream: str,
    in_path: Path | str,
    out_path: Path | str,
    *,
    reference: str = REFERENCE_STREAM,
    limits: AcceptanceLimits | None = None,
    tostream_path: Path | str | None = None,
    neural_run_dir: Path | str | None = None,
) -> StreamMap:
    """TPrime's own conversion, as a map: ``in_path`` holds times in the
    stream's clock (what was given to ``-events``), ``out_path`` what TPrime
    wrote for them in the reference clock. Between those times the map
    interpolates, so give it a file that spans the recording (the probe's
    own sync edges are the natural one).

    Which clock TPrime converted *to* is whatever edge file it was given as
    ``-tostream``; the output does not say. With ``tostream_path`` (that
    file) and ``neural_run_dir`` the reference is checked against the raw
    NI binary (:func:`verify_reference`). Otherwise the map stands alone
    and is not chained with a session fit. The check shows the named file
    is the raw NI clock; that TPrime was run with it is the caller's word.
    """
    raw_ni = raw_ni_files(neural_run_dir)
    files = {"the TPrime input": Path(in_path), "the TPrime output": Path(out_path)}
    if tostream_path is not None:
        files["the TPrime -tostream file"] = Path(tostream_path)
    if raw_ni is not None:
        for what, path in files.items():
            _same_run_and_gate(raw_ni["bin_path"], {stream: path}, what)
    if tostream_path is None:
        clock = Clock(
            note="a TPrime conversion, and the edge file it was given as -tostream was not named"
        )
    else:
        clock = verify_reference(
            read_times(tostream_path),
            raw_ni,
            f"TPrime's -tostream edges ({Path(tostream_path).name})",
        )
    return map_from_edges(
        stream,
        read_times(in_path),
        read_times(out_path),
        reference=reference,
        method="tprime",
        limits=limits,
        paired=True,
        evidence=f"{Path(in_path).name} -> {Path(out_path).name}",
        clock=clock,
        # Known only when the input happens to be the probe's own sync
        # edges, which can be checked; any other file's origin is not.
        input_clock=verify_reference(
            read_times(in_path),
            raw_stream_files(neural_run_dir, stream),
            f"TPrime's input times ({Path(in_path).name})",
        ),
    )


def disagreement_ms(first: StreamMap, second: StreamMap, times_s: Any | None = None) -> float:
    """The most two maps of one stream differ, in ms, over ``times_s`` (by
    default the first map's own paired times): how far an edge map is from
    TPrime's answer for the same probe.

    Refused unless the two are maps of the same stream and BOTH sides of
    both are shown to be the same binaries' clocks. A verified NI reference
    says nothing about where the input times start: an edge map reads the
    raw probe binary, a TPrime or CatGT map takes a file whose origin may
    differ, and across two origins the difference means nothing.
    """
    if first.stream != second.stream:
        raise DataError(
            f"maps of two different streams ({first.stream}, {second.stream}) are not compared"
        )
    for side, clocks in (
        ("reference", (first.reference_clock, second.reference_clock)),
        ("input", (first.input_clock, second.input_clock)),
    ):
        for one, clock in zip((first, second), clocks, strict=True):
            if not clock.verified:
                raise DataError(
                    f"the {one.method} map of {one.stream} is not compared: its {side} "
                    f"clock is unverified ({clock.note})"
                )
        if clocks[0].recording != clocks[1].recording:
            raise DataError(
                f"the maps of {first.stream} have different {side} clocks "
                f"({clocks[0].name} [{clocks[0].recording}], {clocks[1].name} "
                f"[{clocks[1].recording}]): not compared"
            )
    times = first.from_s if times_s is None else np.asarray(times_s, dtype=float)
    return float(np.max(np.abs(first.to_reference(times) - second.to_reference(times))) * 1000.0)
