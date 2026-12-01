"""What the photodiode says about when the screen actually changed.

Every visual event's timestamp is taken right after ``flip()`` returns — a
claim about when photons changed, not a measurement of it. The photodiode
patch turns white on exactly the frame whose flip carries the
event, so a diode over that corner records the truth. This is where the two
are compared.

The number that comes out is display latency: how long after the software
said "now" the screen actually changed. It is a property of the rig — the
graphics stack, the panel's own processing — and it is a constant an analysis
can subtract, once measured. What it must not be is assumed.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from alhazen.analysis.io import spikeglx
from alhazen.analysis.sync import AlignmentFit
from alhazen.errors import DataError

log = logging.getLogger(__name__)

# The patch flashes once per armed event, so the diode channel should carry
# about one rising edge per armed event. This much slack absorbs a stray edge
# or a panel that overshoots on a bright frame; anything past it is not a
# noisy measurement of the right signal, it is a different signal.
#
# The failure this refuses is quiet and confident: an unconnected analog
# channel is noise, its own min/max sets the auto threshold near the middle of
# that noise, and thousands of crossings land an edge just after every event.
# The result is a plausible-looking near-zero display latency that an analysis
# would then subtract from every timestamp.
MAX_EDGES_PER_EVENT = 3.0


@dataclass(frozen=True)
class PhotodiodeReport:
    """Display latency, as measured rather than assumed."""

    n_events: int
    n_edges: int
    n_matched: int
    median_latency_ms: float
    jitter_ms: float  # median absolute deviation: robust to a stray edge
    min_latency_ms: float
    max_latency_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "n_events": int(self.n_events),
            "n_edges": int(self.n_edges),
            "n_matched": int(self.n_matched),
            "median_latency_ms": float(self.median_latency_ms),
            "jitter_ms": float(self.jitter_ms),
            "min_latency_ms": float(self.min_latency_ms),
            "max_latency_ms": float(self.max_latency_ms),
        }


def find_edges(
    trace: np.ndarray, sample_rate_hz: float, threshold: float | None = None
) -> np.ndarray:
    """Times of the trace's upward crossings, in recording seconds.

    The threshold defaults to halfway between the trace's low and high — the
    patch is a two-level signal by construction, so its own range is the
    honest place to put the threshold, rather than a fixed voltage that
    depends on the diode, the gain and the panel's brightness.
    """
    trace = np.asarray(trace, dtype=float)
    if trace.size < 2:
        raise DataError("a photodiode trace needs at least two samples")
    if threshold is None:
        low, high = float(np.min(trace)), float(np.max(trace))
        if high - low <= 0:
            raise DataError(
                "the photodiode trace never changes — check that the diode is over the "
                "patch and that the rig config armed some events"
            )
        threshold = low + (high - low) / 2.0
    above = trace > threshold
    # The LOW sample of each (low, high) pair, +1 for the first HIGH sample:
    # the instant the screen went bright.
    rising = np.flatnonzero(~above[:-1] & above[1:]) + 1
    return rising.astype(float) / sample_rate_hz


def measure_latency(
    event_times_s: Any,
    edge_times_s: Any,
    alignment: AlignmentFit,
    max_latency_ms: float = 100.0,
) -> PhotodiodeReport:
    """Compare when events were stamped with when the screen changed.

    Each event's software time is mapped into recording time through the
    alignment, then paired with the first diode edge at or after it. Edges
    before an event are never matched backwards: the screen cannot change
    before the flip that changed it, and allowing that would let a stray
    edge produce a negative latency that looks like a clock error.

    One to one: an edge is given to the earliest event that can claim it and
    to no other. Two armed events on neighbouring flips light the patch
    once, and the second event measured against the first one's edge would
    read a latency a frame too short.
    """
    events = np.sort(np.asarray(event_times_s, dtype=float))
    edges = np.sort(np.asarray(edge_times_s, dtype=float))
    if events.size == 0 or edges.size == 0:
        raise DataError(
            f"nothing to compare: {events.size} armed events and {edges.size} photodiode edges"
        )

    expected = alignment.to_neural(events)
    latencies_ms: list[float] = []
    claimed = -1  # the last edge an earlier event took
    for moment in expected:
        # The first edge at or after the flip. searchsorted gives exactly
        # that index without scanning.
        index = int(np.searchsorted(edges, moment, side="left"))
        if index >= len(edges):
            continue
        if index <= claimed:
            # An earlier event's edge: this event has none of its own.
            continue
        latency_ms = (edges[index] - moment) * 1000.0
        # An edge implausibly far after its event is a different event's
        # edge; counting it would inflate the estimate rather than say the
        # match failed.
        if 0.0 <= latency_ms <= max_latency_ms:
            latencies_ms.append(latency_ms)
            claimed = index

    if not latencies_ms:
        raise DataError(
            f"no photodiode edge fell within {max_latency_ms:.0f} ms after any armed "
            f"event — the diode, the patch corner or the alignment is wrong"
        )

    values = np.asarray(latencies_ms)
    median = float(np.median(values))
    return PhotodiodeReport(
        n_events=int(events.size),
        n_edges=int(edges.size),
        n_matched=int(values.size),
        median_latency_ms=median,
        # Median absolute deviation, not standard deviation: one mismatched
        # edge should not double the reported jitter.
        jitter_ms=float(np.median(np.abs(values - median))),
        min_latency_ms=float(np.min(values)),
        max_latency_ms=float(np.max(values)),
    )


def measure_from_recording(
    run: Any,
    neural_run_dir: Any,
    alignment: AlignmentFit,
    analog_channel: int = 0,
) -> PhotodiodeReport:
    """The whole loop: read the diode channel, find its edges, compare.

    The armed event names come from the run's own snapshot, so this cannot be
    pointed at the wrong events by a caller who misremembers which ones the
    rig was marking.
    """
    armed = run.photodiode_events
    if not armed:
        raise DataError(
            f"{run.run_dir} ran with no photodiode events armed, so there is nothing its "
            f"diode trace could be compared against"
        )
    files = spikeglx.find_run_files(neural_run_dir)
    trace, rate = spikeglx.analog_channel(
        files["bin_path"], files["meta_path"], channel=analog_channel
    )
    edges = find_edges(trace, rate)
    events: list[float] = []
    for name in armed:
        events.extend(run.event_times(name))
    log.info("photodiode: %d armed events, %d edges", len(events), len(edges))
    if events and len(edges) > MAX_EDGES_PER_EVENT * len(events):
        raise DataError(
            f"analog channel {analog_channel} has {len(edges)} rising edges for "
            f"{len(events)} armed events ({len(edges) / len(events):.0f}x, limit "
            f"{MAX_EDGES_PER_EVENT:.0f}x) — the patch flashes once per event, so this "
            f"channel is not carrying the photodiode. An unconnected channel is noise, "
            f"and measuring it would return a confident near-zero display latency. "
            f"Check --analog-channel and the diode's cabling."
        )
    return measure_latency(events, edges, alignment)


@dataclass(frozen=True)
class EdgePairing:
    """Photodiode edges against TTL edges of one recording, one to one.

    ``lag_ms`` is diode minus TTL for every pair, in the TTL's order: signed,
    so a diode edge *before* its TTL (a trigger that came late) is a negative
    number and not a missing match. Both edge trains come from one stream, so
    no clock alignment is in these numbers.
    """

    lag_ms: tuple[float, ...]
    n_ttl: int
    n_diode: int
    unmatched_ttl: int
    unmatched_diode: int
    # Pairs for which another edge was also within the bound: the pairing
    # took the nearest, and a different rule could have paired otherwise.
    ambiguous: int
    max_abs_ms: float

    @property
    def n_matched(self) -> int:
        return len(self.lag_ms)

    def to_dict(self) -> dict[str, Any]:
        lags = np.asarray(self.lag_ms, dtype=float)
        measured = lags.size > 0
        median = float(np.median(lags)) if measured else None
        return {
            "n_ttl": self.n_ttl,
            "n_diode": self.n_diode,
            "n_matched": self.n_matched,
            "unmatched_ttl": self.unmatched_ttl,
            "unmatched_diode": self.unmatched_diode,
            "ambiguous": self.ambiguous,
            "max_abs_ms": self.max_abs_ms,
            "median_ms": median,
            "mad_ms": float(np.median(np.abs(lags - median))) if measured else None,
            "min_ms": float(lags.min()) if measured else None,
            "max_ms": float(lags.max()) if measured else None,
        }


def pair_edges(
    ttl_times_s: np.ndarray, diode_times_s: np.ndarray, *, max_abs_ms: float = 50.0
) -> EdgePairing:
    """Pair each TTL edge with at most one photodiode edge, and each diode
    edge with at most one TTL: nearest first, either sign, and never further
    apart than ``max_abs_ms``. An edge with no partner inside the bound stays
    unmatched and is counted, never paired with a far one.
    """
    if not math.isfinite(max_abs_ms) or max_abs_ms <= 0:
        raise ValueError(f"max_abs_ms must be a positive number, got {max_abs_ms!r}")
    ttl = np.sort(np.asarray(ttl_times_s, dtype=float))
    diode = np.sort(np.asarray(diode_times_s, dtype=float))
    bound_s = max_abs_ms / 1000.0
    candidates: list[tuple[float, int, int]] = []
    crowded: set[int] = set()
    for i, t in enumerate(ttl):
        lo = int(np.searchsorted(diode, t - bound_s, side="left"))
        hi = int(np.searchsorted(diode, t + bound_s, side="right"))
        if hi - lo > 1:
            crowded.add(i)
        candidates.extend((abs(float(diode[j] - t)), i, j) for j in range(lo, hi))
    for d in diode:
        lo = int(np.searchsorted(ttl, d - bound_s, side="left"))
        hi = int(np.searchsorted(ttl, d + bound_s, side="right"))
        if hi - lo > 1:
            crowded.update(range(lo, hi))
    candidates.sort()
    pairs: dict[int, int] = {}
    used: set[int] = set()
    for _, i, j in candidates:
        if i not in pairs and j not in used:
            pairs[i] = j
            used.add(j)
    lags = tuple(float(diode[pairs[i]] - ttl[i]) * 1000.0 for i in sorted(pairs))
    return EdgePairing(
        lag_ms=lags,
        n_ttl=int(ttl.size),
        n_diode=int(diode.size),
        unmatched_ttl=int(ttl.size) - len(pairs),
        unmatched_diode=int(diode.size) - len(pairs),
        ambiguous=sum(1 for i in pairs if i in crowded),
        max_abs_ms=float(max_abs_ms),
    )


def diode_against_ttl(
    run: Any,
    neural_run_dir: Path | str,
    bits: dict[str, int],
    *,
    analog_channel: int = 0,
    max_abs_ms: float = 50.0,
) -> dict[str, EdgePairing]:
    """Diode minus TTL for every armed event whose TTL the recording holds.

    ``bits`` is event → digital-word bit (``sync.recorded_bit_map``). Both
    edge trains are read from the NI stream, so the numbers hold no clock
    fit and no software time: signed, bounded and one to one (``pair_edges``).
    An armed event with no recorded bit is left out, since there is no TTL
    to compare with.

    Every armed event flashes the same patch, so the diode edges of the
    other armed events are unmatched here by construction; ``unmatched_diode``
    counts them and is not a fault.
    """
    files = spikeglx.find_run_files(neural_run_dir)
    trace, rate = spikeglx.analog_channel(
        files["bin_path"], files["meta_path"], channel=analog_channel
    )
    diode = find_edges(trace, rate)
    pairings: dict[str, EdgePairing] = {}
    for name in run.photodiode_events:
        if name not in bits:
            continue
        ttl = spikeglx.digital_word_edges(
            files["bin_path"], files["meta_path"], bit_index=bits[name]
        )
        pairings[name] = pair_edges(ttl, diode, max_abs_ms=max_abs_ms)
    return pairings


def photon_timing_from_recording(
    neural_run_dir: Path | str,
    *,
    diode_channel: int,
    ttl_bit: int,
    max_abs_ms: float = 50.0,
) -> EdgePairing:
    """Diode minus TTL from a SpikeGLX run's NI stream: the patch's rising
    edges on analog channel ``diode_channel`` against the rising edges of
    digital-word bit ``ttl_bit``. One stream, one clock."""
    files = spikeglx.find_run_files(neural_run_dir)
    trace, rate = spikeglx.analog_channel(
        files["bin_path"], files["meta_path"], channel=diode_channel
    )
    ttl = spikeglx.digital_word_edges(files["bin_path"], files["meta_path"], bit_index=ttl_bit)
    return pair_edges(ttl, find_edges(trace, rate), max_abs_ms=max_abs_ms)
