"""Synthetic device files, with known contents.

Every reader and the alignment are tested against files this module wrote, so
a test can say exactly what should come out: "the pulses are at these times,
recover them" rather than "it parsed without crashing". A real recording
could only ever support the second kind of claim.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from alhazen.analysis.io.spikeglx import SAMPLE_DTYPE

# A plausible NI-DAQ stream: a few analog channels plus the packed digital
# word SpikeGLX writes last.
DEFAULT_RATE_HZ = 25000.0
DEFAULT_ANALOG_CHANNELS = 2


def write_nidq(
    run_dir: Path,
    pulses: dict[int, list[float]],
    duration_s: float = 10.0,
    rate_hz: float = DEFAULT_RATE_HZ,
    pulse_width_s: float = 0.002,
    analog_channels: int = DEFAULT_ANALOG_CHANNELS,
    analog_edges: list[float] | None = None,
    analog_high_s: float = 0.01,
    name: str = "sim_g0_t0",
    save_digital_word: bool = True,
    saved_counts: bool = False,
    extra_meta: list[str] | None = None,
) -> dict[str, Path]:
    """Write a ``.nidq.bin``/``.meta`` pair with pulses at known times.

    ``save_digital_word=False`` is a recording that acquired the word and
    saved only its analog channels, so the last column is analog.
    ``saved_counts`` writes ``snsMnMaXaDw`` as SpikeGLX itself does.

    ``pulses`` maps a digital-word bit to the times, in seconds, at which
    that line goes high. ``analog_edges`` optionally plants square pulses on
    analog channel 0 — a stand-in photodiode, so a planted display latency
    can be recovered.
    """
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_s * rate_hz)
    n_channels = analog_channels + (1 if save_digital_word else 0)

    data = np.zeros((n_samples, n_channels), dtype=SAMPLE_DTYPE)

    # -- the digital word ------------------------------------------------
    word = np.zeros(n_samples, dtype=np.uint16)
    width = max(int(pulse_width_s * rate_hz), 1)
    for bit, times in pulses.items():
        mask = np.uint16(1 << bit)
        for time in times:
            start = int(round(time * rate_hz))
            word[start : start + width] |= mask
    # The word is stored in the same int16 samples as everything else, so a
    # bit-15 pulse would read as a negative number; view rather than cast so
    # the bits survive the trip.
    if save_digital_word:
        data[:, -1] = word.view(np.int16)

    # -- an optional photodiode trace -----------------------------------
    if analog_edges:
        high_samples = max(int(analog_high_s * rate_hz), 1)
        for time in analog_edges:
            start = int(round(time * rate_hz))
            data[start : start + high_samples, 0] = 20000  # a bright patch

    bin_path = run_dir / f"{name}.nidq.bin"
    data.tofile(bin_path)

    meta_path = run_dir / f"{name}.nidq.meta"
    meta_path.write_text(
        "\n".join(
            [
                f"niSampRate={rate_hz}",
                f"nSavedChans={n_channels}",
                # multiplexed-neural, multiplexed-aux, analog, digital-word.
                f"acqMnMaXaDw=0,0,{analog_channels},1",
                f"fileTimeSecs={duration_s}",
                "typeThis=nidq",
                *(
                    [
                        f"snsMnMaXaDw=0,0,{analog_channels},{1 if save_digital_word else 0}",
                        "snsSaveChanSubset="
                        + ("all" if save_digital_word else f"0:{analog_channels - 1}"),
                    ]
                    if saved_counts
                    else []
                ),
                *(extra_meta or []),
            ]
        )
        + "\n"
    )
    return {"bin_path": bin_path, "meta_path": meta_path}


IMEC_RATE_HZ = 30000.0


def write_stream(
    bin_path: Path, columns: list[np.ndarray], meta: list[str], rate_key: str, rate_hz: float
) -> dict[str, Path]:
    """Write a binary from explicit columns (int16 samples, or uint16 words)
    and exactly these meta lines: for layouts the other writers do not make."""
    bin_path = Path(bin_path)
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    data = np.zeros((len(columns[0]), len(columns)), dtype=SAMPLE_DTYPE)
    for index, column in enumerate(columns):
        column = np.asarray(column)
        data[:, index] = column.view(np.int16) if column.dtype == np.uint16 else column
    data.tofile(bin_path)
    meta_path = bin_path.with_suffix(".meta")
    lines = [f"{rate_key}={rate_hz}", f"nSavedChans={len(columns)}", *meta]
    meta_path.write_text("\n".join(lines) + "\n")
    return {"bin_path": bin_path, "meta_path": meta_path}


def word_with(n_samples: int, rate_hz: float, pulses: dict[int, list[float]], high_s: float):
    """A 16-bit word whose bits go high for ``high_s`` at the given times."""
    word = np.zeros(n_samples, dtype=np.uint16)
    width = max(int(high_s * rate_hz), 1)
    for bit, times in pulses.items():
        for time in times:
            start = int(round(time * rate_hz))
            word[start : start + width] |= np.uint16(1 << bit)
    return word


def analog_with(n_samples: int, rate_hz: float, pulses: list[tuple[float, int]], high_s: float):
    """An analog trace that sits at ``counts`` for ``high_s`` at each time."""
    trace = np.zeros(n_samples, dtype=SAMPLE_DTYPE)
    width = max(int(high_s * rate_hz), 1)
    for time, counts in pulses:
        start = int(round(time * rate_hz))
        trace[start : start + width] = counts
    return trace


def write_imec(
    run_dir: Path,
    sync_edges: list[float],
    probe: int = 0,
    duration_s: float = 10.0,
    rate_hz: float = IMEC_RATE_HZ,
    high_s: float = 0.5,
    ap_channels: int = 3,
    name: str = "sim_g0_t0",
    save_sync: bool = True,
) -> dict[str, Path]:
    """Write a probe's ``.imecN.ap.bin``/``.meta`` whose SY word (bit 6)
    goes high at ``sync_edges``, in the probe's own seconds."""
    probe_dir = Path(run_dir) / f"{name.rsplit('_t', 1)[0]}_imec{probe}"
    probe_dir.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_s * rate_hz)
    n_channels = ap_channels + (1 if save_sync else 0)
    data = np.zeros((n_samples, n_channels), dtype=SAMPLE_DTYPE)
    if save_sync:
        word = np.zeros(n_samples, dtype=np.uint16)
        width = max(int(high_s * rate_hz), 1)
        for time in sync_edges:
            start = int(round(time * rate_hz))
            word[start : start + width] |= np.uint16(1 << 6)
        data[:, -1] = word.view(np.int16)
    bin_path = probe_dir / f"{name}.imec{probe}.ap.bin"
    data.tofile(bin_path)
    meta_path = probe_dir / f"{name}.imec{probe}.ap.meta"
    meta_path.write_text(
        "\n".join(
            [
                f"imSampRate={rate_hz}",
                f"nSavedChans={n_channels}",
                f"snsApLfSy={ap_channels},0,{1 if save_sync else 0}",
                f"fileTimeSecs={duration_s}",
                "typeThis=imec",
                "syncSourceIdx=1",
                "syncSourcePeriod=1",
            ]
        )
        + "\n"
    )
    return {"bin_path": bin_path, "meta_path": meta_path}


def write_kilosort(
    sort_dir: Path,
    spikes: dict[int, list[float]],
    rate_hz: float = 30000.0,
    good_units: set[int] | None = None,
) -> Path:
    """Write a Kilosort output directory with known spike times per unit."""
    sort_dir = Path(sort_dir)
    sort_dir.mkdir(parents=True, exist_ok=True)

    times: list[int] = []
    clusters: list[int] = []
    for unit, unit_times in sorted(spikes.items()):
        for time in unit_times:
            times.append(int(round(time * rate_hz)))
            clusters.append(unit)
    order = np.argsort(times)  # Kilosort writes spikes in time order
    np.save(sort_dir / "spike_times.npy", np.asarray(times)[order].reshape(-1, 1))
    np.save(sort_dir / "spike_clusters.npy", np.asarray(clusters)[order])

    if good_units is not None:
        lines = ["cluster_id\tgroup"]
        for unit in sorted(spikes):
            lines.append(f"{unit}\t{'good' if unit in good_units else 'mua'}")
        (sort_dir / "cluster_group.tsv").write_text("\n".join(lines) + "\n")
    return sort_dir


def write_asc(
    path: Path,
    samples: list[tuple[float, float, float]],
    messages: list[tuple[float, str]],
    blinks_at: set[float] | None = None,
) -> Path:
    """Write an EyeLink ASC file with known samples and messages.

    ``blinks_at`` writes the "no eye" marker for those sample times, which is
    what a real blink looks like in an ASC.
    """
    path = Path(path)
    blinks_at = blinks_at or set()
    lines = ["** CONVERTED FROM a synthetic fixture **", "START\t1\tRIGHT\tSAMPLES\tEVENTS"]
    for time, text in messages:
        lines.append(f"MSG\t{time:.0f}\t{text}")
    for time, x, y in samples:
        if time in blinks_at:
            lines.append(f"{time:.0f}\t   .\t   .\t    0.0\t...")
        else:
            lines.append(f"{time:.0f}\t{x:.1f}\t{y:.1f}\t{1000.0:.1f}\t...")
    lines.append("END\t1\tSAMPLES\tEVENTS")
    path.write_text("\n".join(lines) + "\n")
    return path
