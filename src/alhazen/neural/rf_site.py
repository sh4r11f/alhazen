"""A site's centre from an RF-map result file.

An RF-map result is the accumulator of a mapping session written down: the
probe grid, how often each cell was flashed, the spike counts per channel
and cell, and the counting window (``write_rfmap_result``). The centre a
site takes from it is ``RFAccumulator.centroid_dva``: of one channel's map
when a channel is named, else of all channels pooled. The size is not
estimated here; the operator gives it.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np

from alhazen._atomic import replace_atomically
from alhazen.config.site import Site, SiteSource
from alhazen.errors import DataError
from alhazen.neural.rfmap import ProbeGrid, RFAccumulator

RFMAP_RESULT_SCHEMA = "alhazen.rfmap-result/1"


def rfmap_result(accumulator: RFAccumulator) -> dict[str, Any]:
    """``accumulator`` as an RF-map result record."""
    grid = accumulator.grid
    return {
        "schema": RFMAP_RESULT_SCHEMA,
        "grid": {
            "cols": grid.cols,
            "rows": grid.rows,
            "center_x_dva": grid.center_x_dva,
            "center_y_dva": grid.center_y_dva,
            "spacing_x_dva": grid.spacing_x_dva,
            "spacing_y_dva": grid.spacing_y_dva,
        },
        "window_s": accumulator.window_s,
        # flashes[row][col] and counts[channel][row][col]; row 0 is the lowest.
        "flashes": accumulator.flashes.tolist(),
        "counts": accumulator.counts.tolist(),
    }


def write_rfmap_result(accumulator: RFAccumulator, path: Path | str) -> Path:
    """Write ``accumulator`` as an RF-map result file (JSON)."""
    path = Path(path)
    replace_atomically(path, json.dumps(rfmap_result(accumulator)) + "\n")
    return path


def read_rfmap_result(path: Path | str) -> tuple[RFAccumulator, str]:
    """The accumulator an RF-map result file holds, and the file's SHA-256."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise DataError(f"cannot read the RF-map result {path}: {e}") from e
    try:
        record = json.loads(raw.decode("utf-8"))
        if not isinstance(record, dict) or record.get("schema") != RFMAP_RESULT_SCHEMA:
            raise ValueError(f"its schema is not {RFMAP_RESULT_SCHEMA}")
        grid = ProbeGrid(**record["grid"])
        counts = np.asarray(record["counts"], dtype=np.int64)
        flashes = np.asarray(record["flashes"], dtype=np.int64)
        if counts.ndim != 3 or counts.shape[1:] != (grid.rows, grid.cols):
            raise ValueError("counts are not channels x rows x cols of its grid")
        if flashes.shape != (grid.rows, grid.cols):
            raise ValueError("flashes are not rows x cols of its grid")
        if counts.min(initial=0) < 0 or flashes.min(initial=0) < 0:
            raise ValueError("a count is negative")
        accumulator = RFAccumulator(grid, counts.shape[0], float(record["window_s"]))
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        raise DataError(f"{path} is not an RF-map result: {e}") from e
    accumulator.counts[:] = counts
    accumulator.flashes[:] = flashes
    return accumulator, hashlib.sha256(raw).hexdigest()


def rf_center_dva(accumulator: RFAccumulator, channel: int | None = None) -> tuple[float, float]:
    """The receptive-field centre estimate: ``centroid_dva`` of ``channel``'s
    map, or of every channel's spikes pooled when no channel is named."""
    if channel is not None:
        if not 0 <= channel < accumulator.n_channels:
            raise DataError(
                f"channel {channel} is outside the RF map's 0..{accumulator.n_channels - 1}"
            )
        center = accumulator.centroid_dva(channel)
    else:
        pooled = RFAccumulator(accumulator.grid, 1, accumulator.window_s)
        pooled.counts[0] = accumulator.counts.sum(axis=0)
        pooled.flashes[:] = accumulator.flashes
        center = pooled.centroid_dva(0)
    if center is None:
        which = f"channel {channel}" if channel is not None else "the pooled map"
        raise DataError(
            f"the RF map has no centre to estimate for {which}: nothing was probed, or no "
            f"spike was counted"
        )
    return center


def site_from_rfmap(
    path: Path | str,
    *,
    rf_size_dva: float,
    channel: int | None = None,
    area: str = "",
    note: str = "",
) -> Site:
    """A site whose centre is the RF-map result's estimate. Its ``source``
    records the file's path as given and its checksum."""
    accumulator, digest = read_rfmap_result(path)
    center = rf_center_dva(accumulator, channel)
    try:
        return Site(
            rf_center_dva=center,
            rf_size_dva=rf_size_dva,
            area=area,
            note=note,
            source=SiteSource(kind="rfmap", path=str(path), sha256=digest, channel=channel),
        )
    except ValueError as e:
        raise DataError(f"the site from {path} is not valid: {e}") from e
