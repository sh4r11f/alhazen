"""Synthetic SpikeGLX recording writer for deterministic, hardware-free tests.

Writes real SpikeGLX-shaped ``.nidq.bin``/``.meta`` and optional
``.imecN.ap.bin``/``.meta`` files with exact interleaved int16 layouts,
authentic ``.meta`` key names, arbitrary digital-word pulses and levels,
and a shared 1 Hz sync square wave with configurable inter-clock offset
and drift (ppm).

Kept independent of ``alhazen.analysis`` so ``alhazen.testing`` satisfies
the package layering contract.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SAMPLE_DTYPE = np.dtype("<i2")
SY_SYNC_BIT = 6
DEFAULT_NI_RATE_HZ = 25000.0
DEFAULT_IMEC_RATE_HZ = 30000.0


@dataclass(frozen=True)
class DigitalEvent:
    """One digital-word event on a single bit (0..15).

    - Pulse: set ``duration_s`` (seconds) or ``duration_samples`` (exact
      NI sample count, taking precedence over ``duration_s``).
    - Level spanning file end: leave both ``duration_s=None`` and
      ``duration_samples=None``.
    """

    bit: int
    start_s: float
    duration_s: float | None = 0.005
    duration_samples: int | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.bit <= 15:
            raise ValueError(f"bit must be 0..15, got {self.bit}")
        if self.duration_samples is not None and self.duration_samples <= 0:
            raise ValueError(f"duration_samples must be positive, got {self.duration_samples}")
        if self.duration_s is not None and self.duration_s <= 0:
            raise ValueError(f"duration_s must be positive, got {self.duration_s}")


@dataclass(frozen=True)
class ClockModel:
    """Affine clock relationships between host, NI, and imec streams.

    - ``t_ni = host_to_ni_offset_s + (1 + host_to_ni_drift_ppm * 1e-6) * t_host``
    - ``t_imec = ni_to_imec_offset_s + (1 + ni_to_imec_drift_ppm * 1e-6) * t_ni``
    """

    host_to_ni_offset_s: float = 0.0
    host_to_ni_drift_ppm: float = 0.0
    ni_to_imec_offset_s: float = 0.0
    ni_to_imec_drift_ppm: float = 0.0

    @property
    def host_to_ni_scale(self) -> float:
        return 1.0 + self.host_to_ni_drift_ppm * 1e-6

    @property
    def ni_to_imec_scale(self) -> float:
        return 1.0 + self.ni_to_imec_drift_ppm * 1e-6

    def host_to_ni(self, t_host_s: float) -> float:
        return self.host_to_ni_offset_s + self.host_to_ni_scale * t_host_s

    def ni_to_imec(self, t_ni_s: float) -> float:
        return self.ni_to_imec_offset_s + self.ni_to_imec_scale * t_ni_s


@dataclass(frozen=True)
class SyntheticSpikeGLXRun:
    """Paths and ground-truth sample positions of a synthetic SpikeGLX run."""

    run_dir: Path
    run_name: str
    gate: int
    trigger: int
    ni_bin: Path
    ni_meta: Path
    ni_rate_hz: float
    ni_n_samples: int
    clock: ClockModel
    imec_streams: dict[str, dict[str, Path]] = field(default_factory=dict)
    imec_rate_hz: float | None = None
    planted_ni_rises: dict[int, list[int]] = field(default_factory=dict)
    planted_ni_falls: dict[int, list[int | None]] = field(default_factory=dict)
    ni_sync_edges_s: list[float] = field(default_factory=list)
    imec_sync_edges_s: dict[str, list[float]] = field(default_factory=dict)

    @property
    def file_base(self) -> str:
        return f"{self.run_name}_g{self.gate}_t{self.trigger}"


def _write_meta(path: Path, entries: dict[str, str]) -> None:
    lines = [f"{key}={value}" for key, value in entries.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _sync_edge_times(duration_s: float, period_s: float, start_s: float) -> list[float]:
    if period_s <= 0:
        raise ValueError(f"sync_period_s must be positive, got {period_s}")
    edges: list[float] = []
    t = start_s
    while t < duration_s:
        edges.append(t)
        t += period_s
    return edges


def write_synthetic_spikeglx_run(
    run_dir: Path | str,
    *,
    duration_s: float,
    events: Sequence[DigitalEvent] = (),
    host_events: Sequence[DigitalEvent] = (),
    run_name: str = "synth",
    gate: int = 0,
    trigger: int = 0,
    ni_rate_hz: float = DEFAULT_NI_RATE_HZ,
    ni_analog_channels: int = 2,
    ni_first_sample: int = 0,
    clock: ClockModel | None = None,
    include_imec: bool = False,
    imec_probes: Sequence[int] = (0,),
    imec_rate_hz: float = DEFAULT_IMEC_RATE_HZ,
    imec_ap_channels: int = 4,
    imec_first_sample: int = 0,
    sync_period_s: float = 1.0,
    sync_start_s: float = 0.5,
    ni_sync_kind: str = "digital",
    ni_sync_chan: int | None = None,
    ni_sync_thresh_v: float = 1.1,
    ni_ai_range_max_v: float = 5.0,
    ni_max_int: int = 32768,
    save_digital_word: bool = True,
    extra_ni_meta: dict[str, str] | None = None,
    extra_imec_meta: dict[str, str] | None = None,
) -> SyntheticSpikeGLXRun:
    """Write a synthetic SpikeGLX run directory (NI stream + optional imec AP streams).

    ``events`` are specified in NI seconds; ``host_events`` are specified in
    host seconds and mapped to NI seconds through ``clock.host_to_ni``.
    """
    if duration_s <= 0:
        raise ValueError(f"duration_s must be positive, got {duration_s}")
    if ni_sync_kind not in ("digital", "analog", "none"):
        raise ValueError(
            f"ni_sync_kind must be 'digital', 'analog' or 'none', got {ni_sync_kind!r}"
        )
    if ni_sync_chan is None:
        ni_sync_chan = 15 if ni_sync_kind == "digital" else 0
    if ni_sync_kind == "digital" and not 0 <= ni_sync_chan <= 15:
        raise ValueError(f"digital ni_sync_chan must be 0..15, got {ni_sync_chan}")
    if ni_sync_kind == "analog" and not 0 <= ni_sync_chan < ni_analog_channels:
        raise ValueError(
            f"analog ni_sync_chan must be 0..{ni_analog_channels - 1}, got {ni_sync_chan}"
        )

    model = clock or ClockModel()
    out_dir = Path(run_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    file_base = f"{run_name}_g{gate}_t{trigger}"

    ni_n_samples = int(round(duration_s * ni_rate_hz))
    n_ni_chans = ni_analog_channels + (1 if save_digital_word else 0)
    ni_data = np.zeros((ni_n_samples, n_ni_chans), dtype=SAMPLE_DTYPE)
    ni_word = np.zeros(ni_n_samples, dtype=np.uint16)

    # Combine NI-timed and host-timed digital events.
    all_events: list[DigitalEvent] = list(events)
    for event in host_events:
        all_events.append(
            DigitalEvent(
                bit=event.bit,
                start_s=model.host_to_ni(event.start_s),
                duration_s=(
                    None if event.duration_s is None else event.duration_s * model.host_to_ni_scale
                ),
                duration_samples=event.duration_samples,
            )
        )

    planted_rises: dict[int, list[int]] = {}
    planted_falls: dict[int, list[int | None]] = {}

    for event in all_events:
        if ni_sync_kind == "digital" and event.bit == ni_sync_chan:
            raise ValueError(
                f"digital event on bit {event.bit} collides with NI sync bit {ni_sync_chan}"
            )
        start_idx = int(round(event.start_s * ni_rate_hz))
        if start_idx < 0 or start_idx >= ni_n_samples:
            raise ValueError(
                f"event on bit {event.bit} at {event.start_s:.6f} s (sample {start_idx}) "
                f"falls outside [0, {ni_n_samples})"
            )
        mask = np.uint16(1 << event.bit)
        if event.duration_samples is not None:
            stop_idx = start_idx + event.duration_samples
        elif event.duration_s is not None:
            stop_idx = start_idx + max(int(round(event.duration_s * ni_rate_hz)), 1)
        else:
            stop_idx = ni_n_samples

        if stop_idx >= ni_n_samples:
            ni_word[start_idx:ni_n_samples] |= mask
            fall_idx: int | None = None
        else:
            ni_word[start_idx:stop_idx] |= mask
            fall_idx = stop_idx

        planted_rises.setdefault(event.bit, []).append(start_idx)
        planted_falls.setdefault(event.bit, []).append(fall_idx)

    # Shared sync square wave on NI.
    ni_sync_edges: list[float] = []
    if ni_sync_kind != "none":
        ni_sync_edges = _sync_edge_times(duration_s, sync_period_s, sync_start_s)
        half_samples = max(int(round(0.5 * sync_period_s * ni_rate_hz)), 1)
        if ni_sync_kind == "digital":
            sync_mask = np.uint16(1 << ni_sync_chan)
            for edge_s in ni_sync_edges:
                idx = int(round(edge_s * ni_rate_hz))
                ni_word[idx : min(idx + half_samples, ni_n_samples)] |= sync_mask
        else:
            high_counts = int(round(3.3 * ni_max_int / ni_ai_range_max_v))
            for edge_s in ni_sync_edges:
                idx = int(round(edge_s * ni_rate_hz))
                ni_data[idx : min(idx + half_samples, ni_n_samples), ni_sync_chan] = high_counts

    if save_digital_word:
        ni_data[:, -1] = ni_word.view(np.int16)

    ni_bin = out_dir / f"{file_base}.nidq.bin"
    ni_data.tofile(ni_bin)
    ni_meta = out_dir / f"{file_base}.nidq.meta"

    ni_meta_entries: dict[str, str] = {
        "typeThis": "nidq",
        "niSampRate": f"{ni_rate_hz:.6f}",
        "nSavedChans": str(n_ni_chans),
        "acqMnMaXaDw": f"0,0,{ni_analog_channels},1",
        "snsMnMaXaDw": f"0,0,{ni_analog_channels},{1 if save_digital_word else 0}",
        "snsSaveChanSubset": "all" if save_digital_word else f"0:{ni_analog_channels - 1}",
        "fileTimeSecs": f"{ni_n_samples / ni_rate_hz:.6f}",
        "fileSizeBytes": str(ni_bin.stat().st_size),
        "firstSample": str(ni_first_sample),
        "niAiRangeMax": str(ni_ai_range_max_v),
        "niMaxInt": str(ni_max_int),
    }
    if ni_sync_kind == "none":
        ni_meta_entries["syncSourceIdx"] = "0"
    else:
        ni_meta_entries["syncSourceIdx"] = "1"
        ni_meta_entries["syncSourcePeriod"] = f"{sync_period_s:g}"
        ni_meta_entries["syncNiChanType"] = "0" if ni_sync_kind == "digital" else "1"
        ni_meta_entries["syncNiChan"] = str(ni_sync_chan)
        if ni_sync_kind == "analog":
            ni_meta_entries["syncNiThresh"] = str(ni_sync_thresh_v)
    if extra_ni_meta:
        ni_meta_entries.update(extra_ni_meta)
    _write_meta(ni_meta, ni_meta_entries)

    imec_streams: dict[str, dict[str, Path]] = {}
    imec_sync_edges: dict[str, list[float]] = {}
    if include_imec:
        im_duration_s = max(duration_s, model.ni_to_imec(duration_s))
        im_n_samples = int(round(im_duration_s * imec_rate_hz))
        im_half_samples = max(
            int(round(0.5 * sync_period_s * model.ni_to_imec_scale * imec_rate_hz)), 1
        )
        im_chans = imec_ap_channels + 1
        im_sync_mask = np.uint16(1 << SY_SYNC_BIT)

        for probe in imec_probes:
            stream_name = f"imec{probe}"
            probe_dir = out_dir / f"{run_name}_g{gate}_{stream_name}"
            probe_dir.mkdir(parents=True, exist_ok=True)
            im_data = np.zeros((im_n_samples, im_chans), dtype=SAMPLE_DTYPE)
            im_sy = np.zeros(im_n_samples, dtype=np.uint16)
            probe_edges: list[float] = []
            for ni_edge_s in ni_sync_edges:
                im_edge_s = model.ni_to_imec(ni_edge_s)
                idx = int(round(im_edge_s * imec_rate_hz))
                if 0 <= idx < im_n_samples:
                    im_sy[idx : min(idx + im_half_samples, im_n_samples)] |= im_sync_mask
                    probe_edges.append(idx / imec_rate_hz)
            im_data[:, -1] = im_sy.view(np.int16)

            im_bin = probe_dir / f"{file_base}.{stream_name}.ap.bin"
            im_data.tofile(im_bin)
            im_meta = probe_dir / f"{file_base}.{stream_name}.ap.meta"
            im_meta_entries: dict[str, str] = {
                "typeThis": "imec",
                "imSampRate": f"{imec_rate_hz:.6f}",
                "nSavedChans": str(im_chans),
                "acqApLfSy": f"{imec_ap_channels},0,1",
                "snsApLfSy": f"{imec_ap_channels},0,1",
                "snsSaveChanSubset": "all",
                "fileTimeSecs": f"{im_n_samples / imec_rate_hz:.6f}",
                "fileSizeBytes": str(im_bin.stat().st_size),
                "firstSample": str(imec_first_sample),
                "syncSourceIdx": "0" if ni_sync_kind == "none" else "1",
                "syncSourcePeriod": f"{sync_period_s:g}",
            }
            if extra_imec_meta:
                im_meta_entries.update(extra_imec_meta)
            _write_meta(im_meta, im_meta_entries)
            imec_streams[stream_name] = {"bin_path": im_bin, "meta_path": im_meta}
            imec_sync_edges[stream_name] = probe_edges

    return SyntheticSpikeGLXRun(
        run_dir=out_dir,
        run_name=run_name,
        gate=gate,
        trigger=trigger,
        ni_bin=ni_bin,
        ni_meta=ni_meta,
        ni_rate_hz=ni_rate_hz,
        ni_n_samples=ni_n_samples,
        clock=model,
        imec_streams=imec_streams,
        imec_rate_hz=imec_rate_hz if include_imec else None,
        planted_ni_rises=planted_rises,
        planted_ni_falls=planted_falls,
        ni_sync_edges_s=ni_sync_edges,
        imec_sync_edges_s=imec_sync_edges,
    )
