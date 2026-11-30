"""The TRACKPixx3's sample time on the session clock, while a session runs.

The gaze call returns the device's own timestamp for the position it hands
back, on the DATAPixx3's clock. The session's clock is another oscillator, so
that timestamp says when the sample was taken only once the two clocks are
tied together. :class:`RunningClockFit` ties them, from what every gaze read
already does: it refreshes the device's register cache, which latches the
device's clock, and the session clock is read just before and just after.
The latch happened somewhere between those two reads.

What that gives, and what it does not:

- The pair's session time is taken to be the middle of the bracket. The
  device does not say where in the USB round trip it latched its clock, so
  the middle is an assumption, wrong by at most half the round trip. Only the
  quickest read of each short stretch is kept (a slow read is a wide
  bracket), and the round trip of the pairs used is reported, so the bound is
  a number in the run's record and not a hope.
- The timestamp is the device's own for the sample. Whether that is the
  camera's exposure or the moment its image was processed is VPixx's to say;
  nothing here measures it.

Nothing in this module touches a device or a thread: the reader feeds it and
the tests drive it with plain numbers.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import numpy as np

# The fit's window and its grain. One pair is kept per BIN_S of device time,
# the one with the shortest round trip, over the last WINDOW_S: long enough
# to average a few hundred pairs, short enough to follow two oscillators
# drifting apart as the room warms.
WINDOW_S = 60.0
BIN_S = 0.25
# Pairs before any mapping is offered, and the span of device time before a
# slope is fitted. Under that span the clocks are taken to run at one rate
# and only their offset is estimated: a slope fitted over a second of
# sub-millisecond brackets is noise.
MIN_PAIRS = 1
MIN_LINE_PAIRS = 8
MIN_LINE_SPAN_S = 5.0
# The pairs an offset-only estimate is the median of.
OFFSET_PAIRS = 40
# How far from one the fitted rate may be. Free-running crystal oscillators
# differ by tens of parts per million, a few hundred at worst; a thousand is
# not two clocks drifting, it is a fit gone wrong, and the offset-only
# estimate is used instead (and counted).
MAX_SKEW = 1e-3
# How often the line is fitted again, in device time.
REFIT_EVERY_S = 1.0
# A pair whose round trip is this many times the window's median is left
# out of the fit: its bracket is too wide to say when the latch was.
SLOW_PAIR_FACTOR = 3.0


@dataclass(frozen=True)
class ClockState:
    """The fit as it stands: ``session = slope * device + intercept``.

    ``mode`` is ``"line"`` when the rate was fitted and ``"offset"`` when the
    clocks were taken to run at one rate. ``round_trip_s`` is the median
    round trip of the pairs used; half of it bounds what the middle-of-the-
    bracket assumption can be wrong by. ``residual_rms_s`` and
    ``residual_max_s`` are how far those pairs sit from the line.
    """

    slope: float
    intercept: float
    mode: str
    n_pairs: int
    span_s: float
    round_trip_s: float
    residual_rms_s: float
    residual_max_s: float

    def to_session(self, device_t: float) -> float:
        return self.slope * device_t + self.intercept


class RunningClockFit:
    """The device clock to session clock map, kept current as pairs arrive.

    ``add`` takes one pair: the device time a register refresh latched and
    the session clock just before and just after that refresh. ``to_session``
    maps a device time with the fit as it stands, or returns None while
    there are too few pairs to say anything.

    One thread adds (the gaze reader); any thread may map. The state is one
    immutable object replaced whole, so a reader never sees half a fit.
    """

    def __init__(
        self,
        *,
        window_s: float = WINDOW_S,
        bin_s: float = BIN_S,
        refit_every_s: float = REFIT_EVERY_S,
    ) -> None:
        self._window_s = window_s
        self._bin_s = bin_s
        self._refit_every_s = refit_every_s
        # (bin, device time, middle of the bracket, round trip), oldest first.
        self._pairs: deque[tuple[int, float, float, float]] = deque()
        self._state: ClockState | None = None
        self._fitted_at: float | None = None
        self.n_added = 0
        self.n_rejected = 0
        self.n_resets = 0
        self.n_skew_refused = 0

    @property
    def state(self) -> ClockState | None:
        return self._state

    def add(self, device_t: float, before: float, after: float) -> None:
        """One pair. A pair that cannot be one (no device time, a bracket
        that runs backwards) is counted and left out."""
        if not (
            math.isfinite(device_t)
            and math.isfinite(before)
            and math.isfinite(after)
            and device_t > 0
            and after >= before
        ):
            self.n_rejected += 1
            return
        self.n_added += 1
        pairs = self._pairs
        if pairs and device_t < pairs[-1][1] - self._bin_s:
            # The device's clock went back: it was power cycled or re-clocked.
            # Nothing from before describes it now.
            pairs.clear()
            self._state = None
            self._fitted_at = None
            self.n_resets += 1
        key = int(device_t // self._bin_s)
        entry = (key, device_t, 0.5 * (before + after), after - before)
        if pairs and pairs[-1][0] == key:
            if entry[3] >= pairs[-1][3]:
                return  # this stretch already has a quicker read
            pairs[-1] = entry
        else:
            pairs.append(entry)
        while pairs and device_t - pairs[0][1] > self._window_s:
            pairs.popleft()
        due = (
            self._fitted_at is None
            or self._state is None
            or len(pairs) < MIN_LINE_PAIRS
            or device_t - self._fitted_at >= self._refit_every_s
        )
        if due and len(pairs) >= MIN_PAIRS:
            self._fit()
            self._fitted_at = device_t

    def to_session(self, device_t: float) -> float | None:
        state = self._state
        return None if state is None else state.to_session(device_t)

    def _fit(self) -> None:
        pairs = np.asarray([entry[1:] for entry in self._pairs], dtype=float)
        device, middle, round_trip = pairs[:, 0], pairs[:, 1], pairs[:, 2]
        quick = round_trip <= SLOW_PAIR_FACTOR * float(np.median(round_trip)) + 1e-4
        if int(quick.sum()) >= MIN_PAIRS:
            device, middle, round_trip = device[quick], middle[quick], round_trip[quick]
        span = float(device.max() - device.min())
        slope, mode = 1.0, "offset"
        intercept = float(np.median((middle - device)[-OFFSET_PAIRS:]))
        if len(device) >= MIN_LINE_PAIRS and span >= MIN_LINE_SPAN_S:
            centre = float(device.mean())
            fitted, level = np.polyfit(device - centre, middle, 1)
            if abs(float(fitted) - 1.0) <= MAX_SKEW:
                slope, mode = float(fitted), "line"
                intercept = float(level) - slope * centre
            else:
                self.n_skew_refused += 1
        residuals = middle - (slope * device + intercept)
        self._state = ClockState(
            slope=slope,
            intercept=intercept,
            mode=mode,
            n_pairs=len(device),
            span_s=span,
            round_trip_s=float(np.median(round_trip)),
            residual_rms_s=float(np.sqrt(np.mean(residuals**2))),
            residual_max_s=float(np.max(np.abs(residuals))),
        )

    def summary(self) -> dict[str, Any]:
        """The fit and its bookkeeping, for the run's record."""
        state = self._state
        return {
            "pairs_offered": self.n_added,
            "pairs_rejected": self.n_rejected,
            "clock_resets": self.n_resets,
            "rate_fits_refused": self.n_skew_refused,
            "pair_session_time": "middle of the bracket around the register refresh",
            "fit": None
            if state is None
            else {
                "mode": state.mode,
                "slope": state.slope,
                "intercept_s": state.intercept,
                "pairs": state.n_pairs,
                "span_s": state.span_s,
                "round_trip_ms": state.round_trip_s * 1000,
                "latch_uncertainty_ms": state.round_trip_s * 500,
                "residual_rms_ms": state.residual_rms_s * 1000,
                "residual_max_ms": state.residual_max_s * 1000,
            },
        }


# The sample-age histogram: one bin per millisecond up to this, and one for
# everything past it.
AGE_BIN_S = 0.001
AGE_BINS = 250
# How far into the future a mapped sample time may sit before the timestamp
# is taken not to be on the clock the fit is of. A sample cannot be newer
# than the read that returned it; a few milliseconds is the fit's own error.
FUTURE_TOLERANCE_S = 0.005


class SampleAgeLog:
    """How old each new sample was when it was read, and what happened to
    the ones that had no usable time.

    Age is the session clock just after the read less the sample's mapped
    time. A histogram and a few counts, so a session of any length costs the
    same memory, and the distribution the rig check asks for is in every
    run's record.
    """

    def __init__(self) -> None:
        self._counts = np.zeros(AGE_BINS + 1, dtype=np.int64)
        self._n = 0
        self._sum = 0.0
        self._max = 0.0
        self.n_read_time = 0
        self.n_no_stamp = 0
        self.n_no_fit = 0
        self.n_future = 0
        self.n_held_in_order = 0
        self.n_missing_by_age = 0

    def note(self, age_s: float) -> None:
        self._counts[min(max(int(age_s / AGE_BIN_S), 0), AGE_BINS)] += 1
        self._n += 1
        self._sum += age_s
        self._max = max(self._max, age_s)

    def _quantile_ms(self, q: float) -> float | None:
        if not self._n:
            return None
        index = int(np.searchsorted(np.cumsum(self._counts), q * self._n))
        return float(min(index, AGE_BINS) + 1) * AGE_BIN_S * 1000

    def summary(self) -> dict[str, Any]:
        return {
            "samples_on_device_time": self._n,
            "samples_on_read_time": self.n_read_time,
            "read_time_because_no_timestamp": self.n_no_stamp,
            "read_time_because_no_fit": self.n_no_fit,
            "read_time_because_timestamp_in_the_future": self.n_future,
            "held_in_order": self.n_held_in_order,
            "reads_missing_by_age": self.n_missing_by_age,
            "age_ms": None
            if not self._n
            else {
                "mean": self._sum / self._n * 1000,
                "max": self._max * 1000,
                "p50_upper": self._quantile_ms(0.5),
                "p95_upper": self._quantile_ms(0.95),
                "p99_upper": self._quantile_ms(0.99),
                "bin_ms": AGE_BIN_S * 1000,
                "histogram": self._counts.tolist(),
            },
        }
