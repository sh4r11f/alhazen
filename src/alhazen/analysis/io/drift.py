"""The drift corrections a session had in force, for an offline reader.

A drift correction (devices/eyetracker/procedures.py) shifts every gaze
position the session uses from then on: fixation windows, gaze contingency
and the frame record all see the shifted position. The tracker's own
recording does not: a TRACKPixx3's ``_gaze.csv`` and an EyeLink's EDF hold
the positions the device reported. Read as they are, they disagree with what
the session acted on by the correction, for the rest of the session.

``correction_timeline`` rebuilds the correction from the run's own events:

- an applied ``DRIFT_CORRECTION`` sets the correction. From review 2.3 on
  the event states it (``correction_px``, the whole correction in force,
  and ``t_result``, the session time it took effect). An earlier run's
  event has the one measured ``offset_px`` and its own time: the offsets
  are added up, as the session added them, from the event's time, which is
  later than the moment it took effect by the event's own bookkeeping
  (under a frame).
- a ``CALIBRATION`` that replaced the gaze model drops it. From 2.3 on the
  event says so (``correction_reset``); an earlier run's is taken to have
  reset when it reports ``ok``. (A TRACKPixx3 calibration aborted after it
  cleared the device also reset the correction, and an earlier run's event
  cannot say so: there is no calibration after it either, so no gaze to
  correct.)

Offsets are in the session's frame: pixels from the screen centre, y up,
*added* to the tracker's position, as ``GazeCorrection.apply`` adds them.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from alhazen.errors import DataError

TIMELINE_COLUMNS = ("t", "dx_px", "dy_px", "cause", "stated", "event", "ordinal", "t_event")


def _payload(raw: Any, name: str, t: Any) -> dict[str, Any]:
    if raw is None or (isinstance(raw, float) and np.isnan(raw)):
        return {}
    try:
        payload = json.loads(str(raw))
    except json.JSONDecodeError as error:
        raise DataError(f"event {name!r} at t={t} has an unreadable payload: {error}") from error
    return payload if isinstance(payload, dict) else {}


def correction_timeline(events: pd.DataFrame | None) -> pd.DataFrame:
    """Every change of the drift correction in a run, in time order.

    ``t`` is the session time the change took effect, ``dx_px``/``dy_px``
    the correction in force from then until the next row, ``cause``
    ``"drift_correction"`` or ``"calibration"``, and ``stated`` whether the
    event itself stated the correction and its time (2.3 on) or they were
    rebuilt from an earlier run's events. ``event``, ``ordinal`` (from 0,
    among the run's events of that name) and ``t_event`` say which event a
    row came from, for a reader on another clock (the EyeLink's). Before the first row the
    correction is zero. Empty for a run with no events table.
    """
    rows: list[tuple[float, float, float, str, bool, str, int, float]] = []
    seen: dict[str, int] = {}
    if events is None or events.empty or "event" not in events:
        return pd.DataFrame(rows, columns=list(TIMELINE_COLUMNS))
    wanted = events.loc[events["event"].isin(("DRIFT_CORRECTION", "CALIBRATION"))]
    dx = dy = 0.0
    for name, t, raw in zip(
        wanted["event"],
        wanted.get("t", pd.Series(np.nan, index=wanted.index)),
        wanted.get("payload_json", pd.Series(None, index=wanted.index)),
        strict=True,
    ):
        payload = _payload(raw, name, t)
        ordinal = seen.get(name, 0)
        seen[name] = ordinal + 1
        source = (str(name), ordinal, float(t))
        t_result = payload.get("t_result")
        stated = t_result is not None
        when = float(t) if t_result is None else float(t_result)
        if name == "CALIBRATION":
            reset = payload.get("correction_reset")
            if reset is None:
                reset = payload.get("ok") is True
            if not reset:
                continue
            dx = dy = 0.0
            rows.append((when, dx, dy, "calibration", "correction_reset" in payload, *source))
            continue
        if not payload.get("applied"):
            continue
        total = payload.get("correction_px")
        if total is not None:
            dx, dy = float(total[0]), float(total[1])
        else:
            offset = payload.get("offset_px")
            if offset is None:
                continue
            dx, dy = dx + float(offset[0]), dy + float(offset[1])
        rows.append((when, dx, dy, "drift_correction", total is not None and stated, *source))
    frame = pd.DataFrame(rows, columns=list(TIMELINE_COLUMNS))
    return frame.sort_values("t", kind="stable", ignore_index=True)


def correction_at(
    timeline: pd.DataFrame, t: np.ndarray | pd.Series
) -> tuple[np.ndarray, np.ndarray]:
    """The correction in force at each time ``t`` (same clock as the
    timeline's): (dx_px, dy_px), zero before the first change."""
    times = np.asarray(t, dtype=float)
    dx = np.zeros(times.shape)
    dy = np.zeros(times.shape)
    if len(timeline):
        index = np.searchsorted(timeline["t"].to_numpy(dtype=float), times, side="right") - 1
        inside = index >= 0
        dx[inside] = timeline["dx_px"].to_numpy(dtype=float)[index[inside]]
        dy[inside] = timeline["dy_px"].to_numpy(dtype=float)[index[inside]]
    return dx, dy
