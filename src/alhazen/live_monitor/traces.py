"""Each trial's gaze, kept for the live monitor's eye-trace panel.

The Trial view draws the gaze of the trial that is running and forgets it at
the next trial (live_monitor/gaze.py). The eye-trace panel answers a different
question: across the recent trials, which way did the eye go, and how? It
needs every recent trial's path, so it keeps them here.

Nothing here runs in the frame loop. The frames are already recorded, one
``FrameInputRecord`` per displayed frame, by the session's frame-input buffer
(session/database.py), with the gaze the phases were handed: centred px,
y up, drift correction applied. Between trials, when the session publishes
the live monitor, ``TraceStore.update`` reads only the frames added since the
last call (a cursor, so a 3000-trial session never rescans its history),
converts them to degrees with the session's own conversion (the one the
record's ``*_x_dva`` columns use) and files them by trial.

Memory stays bounded: each trial is three ``array('d')`` columns (time, x, y,
NaN for a frame with no gaze sample), and only the most recent ``keep``
trials are kept. A trial's drawable path (windowed, split at gaps, thinned to
``MAX_TRACE_POINTS``) is computed once and cached, since a completed trial's
frames never change.

    frames ─(between trials)─▶ update() ─▶ {trial: (t[], x[], y[])}
                                               │ trace(trial, start, end)
                                               ▼
                           panels._traces ─▶ the "traces" payload
"""

from __future__ import annotations

import math
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, Sequence
from typing import Any, Protocol

# How many recent trials keep their gaze. A traces panel draws the most recent
# 100 by default; a task asking for more than this gets this many, and the
# panel says so.
KEEP_TRIALS = 500
# The most points one trial's path is drawn with. A 500 Hz tracker read once a
# frame on a 120 Hz display gives about 120 a second; a saccade and its
# landing are a few hundred milliseconds, so this keeps their shape while a
# hundred overlaid traces stay a small payload.
MAX_TRACE_POINTS = 150
# Coordinates travel with this many decimals: a thousandth of a degree is far
# below any tracker's resolution, and the payload is a third the size.
DECIMALS = 3
# How many windowed paths stay cached (several panels can window one trial
# differently).
_CACHE_SIZE = 4 * KEEP_TRIALS

Segment = list[list[float]]


class TraceSource(Protocol):
    """What the eye-trace panel reads: a trial's path, and where it starts."""

    def onset_event(self, trial_index: int) -> str | None:
        """The event the trial's gaze response is timed from, or None."""

    def trace(
        self, trial_index: int, start: float | None, end: float | None
    ) -> dict[str, Any] | None:
        """The trial's gaze between two flip times (None: its first or last
        frame), as ``{"segments", "start", "end", "samples"}``; None when no
        frame of that trial is kept."""


class _Trial:
    __slots__ = ("t", "x", "y")

    def __init__(self) -> None:
        self.t = array("d")
        self.x = array("d")
        self.y = array("d")


class TraceStore:
    """The recent trials' gaze, in degrees; see the module."""

    def __init__(
        self,
        records: Sequence[Any],
        px2deg: Callable[[float], float],
        *,
        keep: int = KEEP_TRIALS,
        max_points: int = MAX_TRACE_POINTS,
    ) -> None:
        if keep < 1 or max_points < 2:
            raise ValueError("keep must be >= 1 and max_points >= 2")
        # The frame-input buffer's own list, read in place and never copied.
        self._records = records
        self._px2deg = px2deg
        self._keep = keep
        self._max_points = max_points
        self._cursor = 0
        self._trials: OrderedDict[int, _Trial] = OrderedDict()
        self._onsets: OrderedDict[int, str] = OrderedDict()
        self._cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        # Frames read by update(), all told; for a test (and a debugger) to
        # check that publishing never rescans the session.
        self.frames_read = 0

    @property
    def keep(self) -> int:
        return self._keep

    def note_onset(self, trial_index: int, event: str | None) -> None:
        """The event the trial's gaze response is timed from (its gaze-response
        phase's ``onset_event``), noted as the trial is about to run."""
        if not event:
            return
        self._onsets[trial_index] = str(event)
        while len(self._onsets) > self._keep:
            self._onsets.popitem(last=False)

    def onset_event(self, trial_index: int) -> str | None:
        return self._onsets.get(trial_index)

    def update(self) -> int:
        """File the frames recorded since the last call; returns how many."""
        records = self._records
        end = len(records)
        if end < self._cursor:
            # The buffer was replaced by a shorter one: start again.
            self._cursor = 0
        start = self._cursor
        convert = self._px2deg
        nan = math.nan
        current_index: int | None = None
        current: _Trial | None = None
        for i in range(start, end):
            record = records[i]
            index = int(record.trial_index)
            if index != current_index:
                current_index = index
                current = self._trials.get(index)
                if current is None:
                    current = _Trial()
                    self._trials[index] = current
                    while len(self._trials) > self._keep:
                        self._trials.popitem(last=False)
                # A trial that gains frames gets new paths.
                self._forget(index)
            assert current is not None
            x_px = record.gaze_x_centered_px
            y_px = record.gaze_y_centered_px
            current.t.append(float(record.t))
            if x_px is None or y_px is None or not (math.isfinite(x_px) and math.isfinite(y_px)):
                current.x.append(nan)
                current.y.append(nan)
            else:
                current.x.append(convert(float(x_px)))
                current.y.append(convert(float(y_px)))
        self._cursor = end
        self.frames_read += end - start
        return end - start

    def _forget(self, trial_index: int) -> None:
        for key in [key for key in self._cache if key[0] == trial_index]:
            del self._cache[key]

    def trace(
        self, trial_index: int, start: float | None, end: float | None
    ) -> dict[str, Any] | None:
        trial = self._trials.get(trial_index)
        if trial is None or not len(trial.t):
            return None
        key = (trial_index, start, end, len(trial.t))
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        lo = 0 if start is None else bisect_left(trial.t, start)
        hi = len(trial.t) if end is None else bisect_right(trial.t, end)
        result = {
            "segments": _segments(trial, lo, hi, self._max_points),
            "start": trial.t[lo] if lo < hi else (start if start is not None else trial.t[0]),
            "end": trial.t[hi - 1] if lo < hi else (end if end is not None else trial.t[-1]),
            "samples": sum(1 for i in range(lo, hi) if trial.x[i] == trial.x[i]),
        }
        self._cache[key] = result
        while len(self._cache) > _CACHE_SIZE:
            self._cache.popitem(last=False)
        return result


def _segments(trial: _Trial, lo: int, hi: int, max_points: int) -> list[Segment]:
    """The path between two frame indices: split where there was no sample
    (a blink, a lost eye: never joined across), thinned evenly to at most
    about ``max_points`` while every segment keeps its first and last point."""
    runs: list[tuple[int, int]] = []
    run_start: int | None = None
    for i in range(lo, hi):
        missing = trial.x[i] != trial.x[i]  # NaN
        if missing:
            if run_start is not None:
                runs.append((run_start, i))
                run_start = None
        elif run_start is None:
            run_start = i
    if run_start is not None:
        runs.append((run_start, hi))
    total = sum(b - a for a, b in runs)
    step = max(1, math.ceil(total / max_points))
    segments: list[Segment] = []
    for a, b in runs:
        keep = list(range(a, b, step))
        if keep[-1] != b - 1:
            keep.append(b - 1)
        segments.append([[round(trial.x[i], DECIMALS), round(trial.y[i], DECIMALS)] for i in keep])
    return segments
