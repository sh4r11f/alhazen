"""Saccade onset from the recorded samples.

While a session runs, a gaze phase knows one thing about a response: the
frame on which the eye was first read outside the fixation window
(``StimulusResponse``'s ``rt_ms_window_exit_frame``). That is a window exit
time on the frame loop's clock. It is later than the saccade's onset by the
time the eye took to reach the window's edge, the tracker's delivery delay
and up to a frame of waiting, and it moves with the window's radius. It is a
control, not a latency.

The latency is measured here, afterwards, from the samples the tracker
recorded at its own rate:

- :func:`detect_saccades` is the velocity-threshold detector of Engbert and
  Kliegl (2003, Vision Research 43, 1035-1045): velocity from a moving
  window over the positions, a threshold of ``velocity_lambda`` median-based
  standard deviations on each axis, combined as an ellipse, and a minimum
  duration. It runs on the samples of either tracker.
- :func:`saccade_onsets` runs it around each occurrence of an event and
  reports the first saccade after it, per trial, as
  ``saccade_onset_ms_sample``: milliseconds from the event to the first
  sample over threshold, on the tracker's sample times.
- :func:`parser_onsets` reads the same thing from the EyeLink's own saccade
  events (``saccade_onset_ms_parser``), and :func:`eyelink_onsets` puts the
  two side by side, so the tracker's parser is checked against a detector
  whose parameters are on the page.
- :func:`viewpixx_onsets` is the detector on a TRACKPixx3 run, which has no
  parser of its own to compare with.
- :func:`compare_onsets` summarises the difference between any two onset
  columns, by condition; :func:`compare_with_window_exit` does it for a
  run's online window exit time against an offline onset.

**Time bases.** Every latency column names its own. ``_sample`` and
``_parser`` are differences between two times on the tracker's sample clock;
``_frame`` (the online columns) is a difference between two reads of the
frame loop's clock. The event a latency runs from is the event's own time
where the recording carries it (``event_time_base`` ``"event"``: the flip's
time for an event queued on a flip, which is when ``flip()`` returned on the
session clock, not when the panel lit) and the later time its message was
written where it does not (``"message"``). On a TRACKPixx3 the samples reach
the session clock through a fitted line, and the fit's worst residual is
reported with every onset.

**What is not decided here.** The detector's numbers are parameters
(:class:`SaccadeParams`). ``velocity_lambda`` and ``min_duration_s`` default
to the paper's; the velocity window defaults to the paper's five samples,
which is 16 ms at the paper's 250 Hz and 2 ms at 2000 Hz, so a fast
recording may want it wider. Blink padding has no value in the paper and no
default here. A latency is only as good as these choices, and every table
this module returns carries the parameters it was made with
(``DataFrame.attrs["saccade_params"]``).

**Gaps.** A missing sample is never interpolated and never differenced
across. Samples within ``blink_pad_s`` of a gap are set aside with it, since
the pupil is occluded on the way into and out of a blink and the measured
position slews. Every gap is reported, and an onset found after a gap in its
own trial says so (``after_gap``): an earlier movement may be hidden in it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import pandas as pd

from alhazen.errors import DataError

# ``saccade_onset_status``. These strings are data: added to, never renamed.
ONSET_DETECTED = "detected"  # a saccade, with every sample before it measured
ONSET_AFTER_GAP = "after_gap"  # a saccade, after samples that were not measured
ONSET_NONE = "none"  # no saccade, and nothing missing
ONSET_UNMEASURED = "unmeasured"  # no saccade found, and samples missing
ONSET_STATUSES: tuple[str, ...] = (ONSET_DETECTED, ONSET_AFTER_GAP, ONSET_NONE, ONSET_UNMEASURED)

# ``saccade_parser_status``, for the EyeLink's own events.
PARSER_SACCADE = "saccade"
PARSER_BLINK = "blink"  # the first parser saccade holds a blink: the eyelid
PARSER_NONE = "none"
PARSER_UNMEASURED = "unmeasured"  # the trial was set aside; see the reason
PARSER_STATUSES: tuple[str, ...] = (PARSER_SACCADE, PARSER_BLINK, PARSER_NONE, PARSER_UNMEASURED)

SAMPLE_ONSET_COLUMN = "saccade_onset_ms_sample"
PARSER_ONSET_COLUMN = "saccade_onset_ms_parser"
WINDOW_EXIT_COLUMN = "rt_ms_window_exit_frame"

# A step between samples longer than this many median steps is samples
# missing from the file, not a slow sample.
_JUMP_STEPS = 1.5

SACCADE_COLUMNS = (
    "onset_s",
    "offset_s",
    "duration_ms",
    "amplitude_deg",
    "peak_velocity_deg_s",
    "start_x_deg",
    "start_y_deg",
    "end_x_deg",
    "end_y_deg",
    "onset_at_gap",
)
GAP_COLUMNS = ("start_s", "end_s", "duration_ms", "n_samples", "kind")


@dataclass(frozen=True)
class SaccadeParams:
    """The detector's numbers. See the module docstring for which are the
    paper's and which are the caller's to choose.

    ``blink_pad_s``: how long before and after every gap the measured
    samples are set aside with it. Required: 0.0 says "none" on purpose.
    ``velocity_lambda``: the threshold, in median-based standard deviations
    of velocity on each axis (the paper's 6).
    ``min_duration_s``: the shortest run over threshold that is a saccade
    (the paper's three samples at 250 Hz, 12 ms).
    ``velocity_half_width_samples``: the velocity window reaches this many
    samples each side (the paper's 2, a five-sample window).
    ``min_amplitude_deg``: a saccade smaller than this is not reported (0:
    every one is; the paper's subject was microsaccades).
    """

    blink_pad_s: float
    velocity_lambda: float = 6.0
    min_duration_s: float = 0.012
    velocity_half_width_samples: int = 2
    min_amplitude_deg: float = 0.0

    def __post_init__(self) -> None:
        if not (np.isfinite(self.blink_pad_s) and self.blink_pad_s >= 0):
            raise ValueError(f"blink_pad_s must be >= 0 s, got {self.blink_pad_s!r}")
        if not (np.isfinite(self.velocity_lambda) and self.velocity_lambda > 0):
            raise ValueError(f"velocity_lambda must be > 0, got {self.velocity_lambda!r}")
        if not (np.isfinite(self.min_duration_s) and self.min_duration_s >= 0):
            raise ValueError(f"min_duration_s must be >= 0 s, got {self.min_duration_s!r}")
        if int(self.velocity_half_width_samples) != self.velocity_half_width_samples or (
            self.velocity_half_width_samples < 1
        ):
            raise ValueError(
                "velocity_half_width_samples must be a whole number >= 1, got "
                f"{self.velocity_half_width_samples!r}"
            )
        if not (np.isfinite(self.min_amplitude_deg) and self.min_amplitude_deg >= 0):
            raise ValueError(f"min_amplitude_deg must be >= 0, got {self.min_amplitude_deg!r}")


@dataclass(frozen=True)
class SaccadeDetection:
    """What :func:`detect_saccades` found in one stretch of samples.

    ``saccades``: one row each, times in the samples' own clock. ``onset_s``
    is the first sample over threshold; ``onset_at_gap`` is True where the
    sample before it had no velocity (a gap, its padding, or the start of
    the stretch), so the movement may have begun earlier than it reads.
    ``gaps``: every run of samples with no position (``missing``) and every
    step in time too long to be one sample period (``time_jump``), before
    padding. ``n_padded`` counts the measured samples the padding set
    aside. ``threshold_deg_s`` is the (x, y) threshold the stretch gave.
    """

    saccades: pd.DataFrame
    gaps: pd.DataFrame
    threshold_deg_s: tuple[float, float]
    sample_rate_hz: float
    n_samples: int
    n_valid: int
    n_padded: int
    params: SaccadeParams


def _runs(flags: np.ndarray) -> list[tuple[int, int]]:
    """``(start, stop)`` of every run of True, stop exclusive."""
    if not flags.size:
        return []
    edges = np.diff(np.concatenate(([0], flags.astype(np.int8), [0])))
    starts = np.flatnonzero(edges == 1).tolist()
    return list(zip(starts, np.flatnonzero(edges == -1).tolist(), strict=True))


def _check_times(t: np.ndarray) -> float:
    """The median sample period, refusing times that do not increase."""
    if t.size < 2:
        return float("nan")
    steps = np.diff(t)
    if not np.all(steps > 0):
        raise DataError(
            f"{int(np.sum(steps <= 0))} of {t.size} sample times do not increase. Two samples "
            "on one time stamp is what an EyeLink recording above 1000 Hz looks like when its "
            "EDF was converted with whole-millisecond times: convert it again with "
            "edf2asc -ftime (alhazen.analysis.io.eyelink.ensure_asc(edf, force=True))"
        )
    return float(np.median(steps))


def _median_sd(v: np.ndarray) -> float:
    """Engbert and Kliegl's median-based standard deviation of velocity."""
    v = v[np.isfinite(v)]
    if not v.size:
        return float("nan")
    return float(np.sqrt(max(np.median(v**2) - np.median(v) ** 2, 0.0)))


def detect_saccades(t_s: Any, x_deg: Any, y_deg: Any, params: SaccadeParams) -> SaccadeDetection:
    """Saccades in one stretch of samples, by Engbert and Kliegl (2003).

    ``t_s`` in seconds on any one clock, strictly increasing; positions in
    degrees, NaN where the eye was not measured. The threshold is computed
    over this stretch, so what is passed in decides it: a trial, as the
    paper did, or a window around an event (:func:`saccade_onsets`).

    Velocity at a sample is the paper's moving window,
    ``sum(x[n+j] - x[n-j] for j in 1..k) / (k (k + 1) dt)`` with
    ``k = velocity_half_width_samples`` (k = 2 is the paper's
    ``(x[n+2] + x[n+1] - x[n-1] - x[n-2]) / 6 dt``), and exists only where
    every sample of the window was measured and no time step in it is a
    jump. A saccade is a run of samples with
    ``(vx / eta_x)**2 + (vy / eta_y)**2 > 1`` lasting at least
    ``min_duration_s``.

    The window makes velocity at a sample depend on positions up to ``k``
    samples either side, so an onset is resolved to about ``k`` sample
    periods and no better: 8 ms at 250 Hz with the paper's window, 1 ms at
    2000 Hz.
    """
    t = np.asarray(t_s, dtype=float)
    x = np.asarray(x_deg, dtype=float)
    y = np.asarray(y_deg, dtype=float)
    if not (t.shape == x.shape == y.shape and t.ndim == 1):
        raise ValueError("t_s, x_deg and y_deg must be one-dimensional and the same length")
    dt = _check_times(t)
    n = t.size
    k = int(params.velocity_half_width_samples)
    measured = np.isfinite(x) & np.isfinite(y)

    # Gaps: samples with no position, and steps too long to be one period.
    gap_rows: list[tuple[float, float, float, int, str]] = []
    for start, stop in _runs(~measured):
        # To the next measured sample: the eye was unseen until then.
        end = t[stop] if stop < n else t[stop - 1] + (dt if np.isfinite(dt) else 0.0)
        gap_rows.append((t[start], end, (end - t[start]) * 1000.0, stop - start, "missing"))
    jump_after = np.zeros(n, dtype=bool)  # True at i when t[i+1] - t[i] is a jump
    if n > 1:
        jump_after[:-1] = np.diff(t) > _JUMP_STEPS * dt
    for index in np.flatnonzero(jump_after):
        missing = int(round((t[index + 1] - t[index]) / dt)) - 1
        gap_rows.append(
            (t[index], t[index + 1], (t[index + 1] - t[index]) * 1000.0, missing, "time_jump")
        )
    gaps = pd.DataFrame(sorted(gap_rows), columns=list(GAP_COLUMNS))

    # Padding: measured samples within blink_pad_s of any gap are set aside.
    usable = measured.copy()
    if params.blink_pad_s > 0 and len(gaps):
        for start_s, end_s in zip(gaps["start_s"], gaps["end_s"], strict=True):
            lo = np.searchsorted(t, start_s - params.blink_pad_s, side="left")
            hi = np.searchsorted(t, end_s + params.blink_pad_s, side="right")
            # A time jump's two edge samples are measured and stay; a
            # missing run's padding reaches from its first to past its last.
            usable[lo:hi] &= (t[lo:hi] < start_s - params.blink_pad_s) | (
                t[lo:hi] > end_s + params.blink_pad_s
            )
    n_padded = int(np.sum(measured & ~usable))

    # Velocity, only where the whole window is usable and contiguous.
    vx = np.full(n, np.nan)
    vy = np.full(n, np.nan)
    if n > 2 * k and np.isfinite(dt):
        whole = np.ones(n - 2 * k, dtype=bool)
        sum_x = np.zeros(n - 2 * k)
        sum_y = np.zeros(n - 2 * k)
        for j in range(-k, k + 1):
            whole &= usable[k + j : n - k + j]
            if j < k:
                whole &= ~jump_after[k + j : n - k + j]
        for j in range(1, k + 1):
            sum_x += x[k + j : n - k + j] - x[k - j : n - k - j]
            sum_y += y[k + j : n - k + j] - y[k - j : n - k - j]
        scale = k * (k + 1) * dt
        vx[k : n - k] = np.where(whole, sum_x / scale, np.nan)
        vy[k : n - k] = np.where(whole, sum_y / scale, np.nan)

    eta_x = params.velocity_lambda * _median_sd(vx)
    eta_y = params.velocity_lambda * _median_sd(vy)
    rows: list[tuple] = []
    if eta_x > 0 and eta_y > 0:
        with np.errstate(invalid="ignore"):
            over = ((vx / eta_x) ** 2 + (vy / eta_y) ** 2) > 1.0
        speed = np.hypot(vx, vy)
        for start, stop in _runs(over):
            last = stop - 1
            duration = t[last] - t[start] + dt
            if duration < params.min_duration_s:
                continue
            amplitude = float(np.hypot(x[last] - x[start], y[last] - y[start]))
            if amplitude < params.min_amplitude_deg:
                continue
            rows.append(
                (
                    t[start],
                    t[last],
                    duration * 1000.0,
                    amplitude,
                    float(np.nanmax(speed[start:stop])),
                    x[start],
                    y[start],
                    x[last],
                    y[last],
                    bool(start == 0 or not np.isfinite(vx[start - 1])),
                )
            )
    return SaccadeDetection(
        saccades=pd.DataFrame(rows, columns=list(SACCADE_COLUMNS)),
        gaps=gaps,
        threshold_deg_s=(eta_x, eta_y),
        sample_rate_hz=1.0 / dt if np.isfinite(dt) and dt > 0 else float("nan"),
        n_samples=n,
        n_valid=int(np.sum(measured)),
        n_padded=n_padded,
        params=params,
    )


def _check_events(events: pd.DataFrame, t_column: str) -> None:
    missing = [name for name in ("trial_index", t_column) if name not in events.columns]
    if missing:
        raise DataError(
            f"the events table has no {', '.join(missing)} column: it needs trial_index and "
            f"{t_column}, one row per occurrence of the event"
        )


def _check_span(span_s: tuple[float, float], after_s: float) -> None:
    if not (len(span_s) == 2 and span_s[0] < span_s[1]):
        raise ValueError(f"span_s must be (start, end) seconds with start < end, got {span_s!r}")
    if not span_s[0] <= after_s < span_s[1]:
        raise ValueError(f"after_s={after_s!r} must lie inside span_s={span_s!r}")


def saccade_onsets(
    t_s: Any,
    x_deg: Any,
    y_deg: Any,
    events: pd.DataFrame,
    *,
    params: SaccadeParams,
    span_s: tuple[float, float],
    after_s: float = 0.0,
    t_column: str = "t",
    set_aside: Sequence[str | None] | None = None,
) -> pd.DataFrame:
    """The first saccade after each occurrence of an event, per trial.

    ``events`` has ``trial_index`` and ``t_column``, the event's time on the
    samples' own clock. For each row the detector runs over the samples from
    ``span_s[0]`` to ``span_s[1]`` seconds around the event — that stretch
    sets the threshold, so it should hold some fixation before the event —
    and the first saccade whose onset is at least ``after_s`` after the
    event is the one reported. A saccade under way at ``after_s`` is not.

    One row per event row, in order:

    - ``saccade_onset_ms_sample``: ms from the event to that saccade's first
      sample over threshold, on the tracker's sample times; NaN with none.
    - ``saccade_onset_status``: ``detected``; ``after_gap`` (found, but
      samples between ``after_s`` and the onset were missing or padded, or
      the onset is the first sample after a gap); ``none``; ``unmeasured``
      (none found and samples missing: nothing can be said).
    - ``saccade_amplitude_deg``, ``saccade_peak_velocity_deg_s``,
      ``saccade_duration_ms`` of that saccade.
    - ``saccade_n_gaps`` and ``saccade_gap_total_ms``: the gaps in the whole
      stretch, before padding. ``saccade_gap_before_onset_ms``: time between
      ``after_s`` and the onset (or the stretch's end) with no usable
      sample, padding included.
    - ``saccade_threshold_x_deg_s`` / ``_y_deg_s`` and ``saccade_n_samples``.
    - ``saccade_onset_reason``: why a trial was set aside, in words; empty
      otherwise.

    ``set_aside`` has one entry per event row: None to measure it, or the
    reason its samples cannot be measured as one stretch (the EyeLink reader
    gives one for a trial that spans recording blocks of different rate or
    eye). Such a trial is ``unmeasured`` with that reason and the detector
    is not run on it; the others are measured as usual.
    """
    _check_events(events, t_column)
    _check_span(span_s, after_s)
    t = np.asarray(t_s, dtype=float)
    x = np.asarray(x_deg, dtype=float)
    y = np.asarray(y_deg, dtype=float)
    reasons = list(set_aside) if set_aside is not None else [None] * len(events)
    if len(reasons) != len(events):
        raise ValueError("set_aside must have one entry per row of events")
    rows = []
    for trial_index, t_event, reason in zip(
        events["trial_index"], events[t_column], reasons, strict=True
    ):
        if reason is not None:
            rows.append(
                {
                    "trial_index": trial_index,
                    SAMPLE_ONSET_COLUMN: np.nan,
                    "saccade_onset_status": ONSET_UNMEASURED,
                    "saccade_onset_reason": reason,
                }
            )
            continue
        lo = np.searchsorted(t, t_event + span_s[0], side="left")
        hi = np.searchsorted(t, t_event + span_s[1], side="left")
        found = detect_saccades(t[lo:hi], x[lo:hi], y[lo:hi], params)
        rows.append(
            {"trial_index": trial_index, **_first_onset(found, t[lo:hi], t_event, span_s, after_s)}
        )
    table = pd.DataFrame(rows, columns=["trial_index", *_ONSET_COLUMNS])
    table.attrs["saccade_params"] = asdict(params)
    table.attrs["span_s"] = tuple(span_s)
    table.attrs["after_s"] = after_s
    return table


_ONSET_COLUMNS = (
    SAMPLE_ONSET_COLUMN,
    "saccade_onset_status",
    "saccade_amplitude_deg",
    "saccade_peak_velocity_deg_s",
    "saccade_duration_ms",
    "saccade_n_gaps",
    "saccade_gap_total_ms",
    "saccade_gap_before_onset_ms",
    "saccade_threshold_x_deg_s",
    "saccade_threshold_y_deg_s",
    "saccade_n_samples",
    "saccade_onset_reason",
)


def _first_onset(
    found: SaccadeDetection,
    t: np.ndarray,
    t_event: float,
    span_s: tuple[float, float],
    after_s: float,
) -> dict[str, Any]:
    params = found.params
    start = t_event + after_s
    candidates = found.saccades[found.saccades["onset_s"] >= start]
    first = candidates.iloc[0] if len(candidates) else None
    until = float(first["onset_s"]) if first is not None else t_event + span_s[1]

    # Time between `start` and `until` covered by a gap or its padding, and
    # by the stretch having no samples at all at either end.
    unusable = 0.0
    for gap_start, gap_end in zip(found.gaps["start_s"], found.gaps["end_s"], strict=True):
        lo = max(gap_start - params.blink_pad_s, start)
        hi = min(gap_end + params.blink_pad_s, until)
        unusable += max(hi - lo, 0.0)
    dt = 1.0 / found.sample_rate_hz if np.isfinite(found.sample_rate_hz) else 0.0
    if t.size:
        unusable += max(min(t[0], until) - start - dt, 0.0)
        if first is None:
            unusable += max(until - max(t[-1], start) - 2 * dt, 0.0)
    else:
        unusable = max(until - start, 0.0)

    row: dict[str, Any] = {
        SAMPLE_ONSET_COLUMN: np.nan,
        "saccade_amplitude_deg": np.nan,
        "saccade_peak_velocity_deg_s": np.nan,
        "saccade_duration_ms": np.nan,
        "saccade_n_gaps": len(found.gaps),
        "saccade_gap_total_ms": float(found.gaps["duration_ms"].sum()),
        "saccade_gap_before_onset_ms": unusable * 1000.0,
        "saccade_threshold_x_deg_s": found.threshold_deg_s[0],
        "saccade_threshold_y_deg_s": found.threshold_deg_s[1],
        "saccade_n_samples": found.n_samples,
        "saccade_onset_reason": "",
    }
    if first is None:
        missing = unusable > 0 or found.n_valid < found.n_samples or not t.size
        row["saccade_onset_status"] = ONSET_UNMEASURED if missing else ONSET_NONE
        return row
    row[SAMPLE_ONSET_COLUMN] = (float(first["onset_s"]) - t_event) * 1000.0
    row["saccade_amplitude_deg"] = float(first["amplitude_deg"])
    row["saccade_peak_velocity_deg_s"] = float(first["peak_velocity_deg_s"])
    row["saccade_duration_ms"] = float(first["duration_ms"])
    hidden = unusable > 0 or bool(first["onset_at_gap"])
    row["saccade_onset_status"] = ONSET_AFTER_GAP if hidden else ONSET_DETECTED
    return row


def parser_onsets(
    saccades: pd.DataFrame,
    blinks: pd.DataFrame,
    events: pd.DataFrame,
    *,
    eye: str,
    span_s: tuple[float, float],
    after_s: float = 0.0,
    t_column: str = "t",
    set_aside: Sequence[str | None] | None = None,
) -> pd.DataFrame:
    """The first of the EyeLink parser's own saccades after each event.

    ``saccades`` and ``blinks`` are an ``EyeLinkRecording``'s tables (times
    in tracker ms); ``events`` has ``trial_index`` and ``t_column`` in
    seconds on the tracker clock. The first saccade of ``eye`` starting at
    least ``after_s`` after the event and before ``span_s[1]`` is reported:

    - ``saccade_onset_ms_parser``: ms from the event to the start the parser
      gave it, on the tracker's sample times; NaN unless the status is
      ``saccade``.
    - ``saccade_parser_status``: ``saccade``; ``blink`` (that saccade's span
      holds a blink: the parser wraps every blink in one, and it is the
      eyelid); ``none``; ``unmeasured`` for a trial ``set_aside`` names a
      reason for (:func:`saccade_onsets`).
    - ``saccade_parser_amplitude_deg`` and
      ``saccade_parser_peak_velocity_deg_s``, the parser's own figures.

    The parser's thresholds are the Host PC's (its saccade velocity,
    acceleration and motion settings), and are not in the ASC.
    """
    _check_events(events, t_column)
    _check_span(span_s, after_s)
    mine = saccades[saccades["eye"] == eye].sort_values("start_ms")
    starts = mine["start_ms"].to_numpy(dtype=float) / 1000.0
    eye_blinks = blinks[blinks["eye"] == eye]
    reasons = list(set_aside) if set_aside is not None else [None] * len(events)
    rows = []
    for trial_index, t_event, reason in zip(
        events["trial_index"], events[t_column], reasons, strict=True
    ):
        row = {
            "trial_index": trial_index,
            PARSER_ONSET_COLUMN: np.nan,
            "saccade_parser_status": PARSER_NONE,
            "saccade_parser_amplitude_deg": np.nan,
            "saccade_parser_peak_velocity_deg_s": np.nan,
        }
        index = np.searchsorted(starts, t_event + after_s, side="left")
        if reason is not None:
            row["saccade_parser_status"] = PARSER_UNMEASURED
        elif index < len(starts) and starts[index] < t_event + span_s[1]:
            saccade = mine.iloc[index]
            holds_blink = (
                (eye_blinks["start_ms"] <= saccade["end_ms"])
                & (eye_blinks["end_ms"] >= saccade["start_ms"])
            ).any()
            if holds_blink:
                row["saccade_parser_status"] = PARSER_BLINK
            else:
                row["saccade_parser_status"] = PARSER_SACCADE
                row[PARSER_ONSET_COLUMN] = (starts[index] - t_event) * 1000.0
                row["saccade_parser_amplitude_deg"] = float(saccade["amplitude_deg"])
                row["saccade_parser_peak_velocity_deg_s"] = float(saccade["peak_velocity_deg_s"])
        rows.append(row)
    return pd.DataFrame(
        rows,
        columns=[
            "trial_index",
            PARSER_ONSET_COLUMN,
            "saccade_parser_status",
            "saccade_parser_amplitude_deg",
            "saccade_parser_peak_velocity_deg_s",
        ],
    )


def eyelink_onsets(
    recording: Any,
    event: str,
    *,
    px_per_deg: float,
    params: SaccadeParams,
    span_s: tuple[float, float],
    eye: str | None = None,
    after_s: float = 0.0,
) -> pd.DataFrame:
    """Saccade onsets after ``event`` in an EyeLink recording
    (``alhazen.analysis.io.eyelink.read_asc``), by the detector and by the
    tracker's own parser, one row per occurrence of the event.

    The columns of :func:`saccade_onsets` and :func:`parser_onsets`, with
    ``parser_minus_sample_ms`` (the parser's onset less the detector's),
    ``eye``, ``event_index``, ``t_event_ms`` (tracker clock) and
    ``event_time_base`` (``EyeLinkRecording.event_times``: ``"event"`` when
    the latency runs from the event's own time, ``"message"`` when the
    recording has only the time its message was written).

    ``eye`` defaults to the first eye recorded. ``px_per_deg`` turns the
    recording's gaze px into degrees for the detector, about the screen's
    centre and linearly (the session's own ``Screen.px_per_deg``). The scale
    is always linear, whatever ``monitor.visual_angle`` the run used: it is
    a number the caller passes, and velocities and amplitudes come out in
    linear degrees. ``alhazen.analysis.visual_angle`` turns positions and
    separations in linear degrees into true visual angle.

    A recording whose blocks differ is measured trial by trial. A trial is
    ``unmeasured``, with the reason in ``saccade_onset_reason``, when the
    blocks its stretch spans differ in rate or eye, when ``eye`` was not
    recorded in them, when their samples are not gaze coordinates (only
    gaze px can be turned into degrees this way), or when they were
    recorded above 1000 Hz and converted to whole milliseconds. The other
    trials are measured. Only a recording with no measurable block at all
    is refused outright.
    """
    if not (np.isfinite(px_per_deg) and px_per_deg > 0):
        raise ValueError(f"px_per_deg must be > 0, got {px_per_deg!r}")
    if eye is None:
        eye = recording.eyes[0]
    if eye not in recording.eye_samples:
        raise DataError(f"this recording has no {eye!r} eye; it recorded {recording.eyes}")
    blocks = recording.blocks
    kinds = set(blocks["coordinates"]) if len(blocks) else {recording.coordinates}
    if not kinds & {None, "gaze"}:
        raise DataError(
            f"this recording's samples are {'/'.join(sorted(str(k).upper() for k in kinds))} "
            "coordinates, not gaze px: px_per_deg does not turn them into degrees. Record "
            "gaze, or convert the positions and call saccade_onsets with degrees"
        )
    coarse = [
        rate is not None and rate > 1000.0 and not fine
        for rate, fine in zip(blocks["sample_rate_hz"], blocks["float_time"], strict=True)
    ]
    if len(blocks) and all(coarse):
        raise DataError(
            "this recording was made above 1000 Hz and its ASC has whole-millisecond sample "
            "times, two samples to a stamp: convert the EDF again with edf2asc -ftime "
            "(alhazen.analysis.io.eyelink.ensure_asc(edf, force=True))"
        )
    occurrences = recording.event_times(event)
    events = pd.DataFrame(
        {"trial_index": occurrences["trial_index"], "t": occurrences["t_ms"] / 1000.0}
    )
    set_aside = [
        _block_reason(
            recording.blocks_between(t_ms + span_s[0] * 1000.0, t_ms + span_s[1] * 1000.0), eye
        )
        for t_ms in occurrences["t_ms"]
    ]
    samples = recording.eye_samples[eye]
    by_detector = saccade_onsets(
        recording.times_ms / 1000.0,
        samples.x / px_per_deg,
        samples.y / px_per_deg,
        events,
        params=params,
        span_s=span_s,
        after_s=after_s,
        set_aside=set_aside,
    )
    by_parser = parser_onsets(
        recording.saccades,
        recording.blinks,
        events,
        eye=eye,
        span_s=span_s,
        after_s=after_s,
        set_aside=set_aside,
    )
    table = pd.concat([by_detector, by_parser.drop(columns="trial_index")], axis=1)
    table["parser_minus_sample_ms"] = table[PARSER_ONSET_COLUMN] - table[SAMPLE_ONSET_COLUMN]
    table["eye"] = eye
    table["event_index"] = occurrences["event_index"].to_numpy()
    table["t_event_ms"] = occurrences["t_ms"].to_numpy()
    table["event_time_base"] = occurrences["time_base"].to_numpy()
    table.attrs.update(by_detector.attrs)
    return table


def _block_reason(spanned: pd.DataFrame, eye: str) -> str | None:
    """Why a trial whose stretch spans these recording blocks cannot be
    measured as one stretch of samples, or None when it can."""
    rates = sorted({rate for rate in spanned["sample_rate_hz"] if rate is not None})
    eyes = sorted(set(spanned["eyes"]))
    numbers = ", ".join(str(n) for n in spanned["block"])
    if len(rates) > 1:
        return f"spans blocks {numbers} recorded at different rates ({rates} Hz)"
    if len(eyes) > 1:
        return f"spans blocks {numbers} recording different eyes ({', '.join(eyes)})"
    if len(eyes) == 1 and eyes[0] != "unknown" and eye not in eyes[0].split("+"):
        return f"block {numbers} recorded the {eyes[0]} eye, not the {eye}"
    other = sorted({str(c) for c in spanned["coordinates"] if c not in (None, "gaze")})
    if other:
        return f"block {numbers} is in {'/'.join(other).upper()} coordinates, not gaze px"
    for rate, fine in zip(spanned["sample_rate_hz"], spanned["float_time"], strict=True):
        if rate is not None and rate > 1000.0 and not fine:
            return (
                f"block {numbers} was recorded at {rate:g} Hz with whole-millisecond sample "
                "times (convert with edf2asc -ftime)"
            )
    return None


def viewpixx_onsets(
    recording: Any,
    event: str,
    *,
    params: SaccadeParams,
    span_s: tuple[float, float],
    after_s: float = 0.0,
) -> pd.DataFrame:
    """Saccade onsets after ``event`` in a TRACKPixx3 run
    (``alhazen.analysis.io.viewpixx.read_run``), by the detector, one row
    per occurrence of the event.

    The columns of :func:`saccade_onsets`, with ``event_index``,
    ``t_event_s`` (session clock), ``event_time_base``
    (``viewpixx.event_times``) and ``clock_fit_max_residual_ms``. The
    samples are on the device's clock and the event on the session's; the
    reader's fitted line puts the samples on the session clock, and its
    worst residual bounds what that costs every latency here.

    A sample the device flagged as a blink or lost is a gap, as the reader
    made it.
    """
    from alhazen.analysis.io.viewpixx import event_times

    occurrences = event_times(recording.messages, event)
    events = pd.DataFrame(
        {"trial_index": occurrences["trial_index"], "t": occurrences["t_session"]}
    )
    samples = recording.samples
    tracked = samples["tracked"].to_numpy(dtype=bool)
    table = saccade_onsets(
        samples["t_session"].to_numpy(dtype=float),
        np.where(tracked, samples["x_dva"].to_numpy(dtype=float), np.nan),
        np.where(tracked, samples["y_dva"].to_numpy(dtype=float), np.nan),
        events,
        params=params,
        span_s=span_s,
        after_s=after_s,
    )
    table["event_index"] = occurrences["event_index"].to_numpy()
    table["t_event_s"] = occurrences["t_session"].to_numpy()
    table["event_time_base"] = occurrences["time_base"].to_numpy()
    table["clock_fit_max_residual_ms"] = recording.fit.max_residual_s * 1000.0
    return table


def compare_onsets(table: pd.DataFrame, a: str, b: str, *, by: Sequence[str] = ()) -> pd.DataFrame:
    """How two latency columns of one table differ: ``a`` minus ``b`` over
    the rows that have both, overall or for each value of the ``by`` columns.

    One row per group: ``n_trials``, ``n_both``, ``median_<a>`` and
    ``median_<b>`` (over the rows with both), ``median_difference_ms``,
    ``iqr_difference_ms`` and ``max_abs_difference_ms``. Nothing here says
    whether a difference is acceptable: that depends on the window, the
    tracker and the question.
    """
    for column in (a, b, *by):
        if column not in table.columns:
            raise DataError(f"the table has no {column!r} column to compare")

    def summarise(group: pd.DataFrame) -> dict[str, Any]:
        both = group[group[a].notna() & group[b].notna()]
        difference = (both[a] - both[b]).astype(float)
        quartiles = difference.quantile([0.25, 0.75]) if len(both) else pd.Series([np.nan, np.nan])
        return {
            "n_trials": len(group),
            "n_both": len(both),
            f"median_{a}": float(both[a].median()) if len(both) else np.nan,
            f"median_{b}": float(both[b].median()) if len(both) else np.nan,
            "median_difference_ms": float(difference.median()) if len(both) else np.nan,
            "iqr_difference_ms": float(quartiles.iloc[1] - quartiles.iloc[0]),
            "max_abs_difference_ms": float(difference.abs().max()) if len(both) else np.nan,
        }

    if not by:
        return pd.DataFrame([summarise(table)])
    rows = []
    for key, group in table.groupby(list(by), sort=True, dropna=False):
        values = key if isinstance(key, tuple) else (key,)
        rows.append({**dict(zip(by, values, strict=True)), **summarise(group)})
    return pd.DataFrame(rows)


def compare_with_window_exit(
    trials: pd.DataFrame,
    onsets: pd.DataFrame,
    *,
    window_exit_column: str = WINDOW_EXIT_COLUMN,
    onset_column: str = SAMPLE_ONSET_COLUMN,
    by: Sequence[str] = (),
) -> pd.DataFrame:
    """A run's online window exit time against its offline saccade onset:
    ``window_exit_column`` of ``trials`` (a run's trials table) minus
    ``onset_column`` of ``onsets`` (an onset table from this module), joined
    on ``trial_index`` and summarised by the ``by`` columns of ``trials``
    (:func:`compare_onsets`).

    A positive difference is the window exit read later than the onset,
    which is the expected direction. A run recorded before
    ``rt_ms_window_exit_frame`` existed holds the same figure as ``rt_ms``:
    pass ``window_exit_column="rt_ms"``. An event served more than once in a
    trial has more than one onset row; pass the occurrence wanted.
    """
    if window_exit_column not in trials.columns:
        raise DataError(
            f"the trials table has no {window_exit_column!r} column. A run recorded before it "
            "existed holds the window exit time as 'rt_ms' (StimulusResponse's rt_record_key): "
            "pass window_exit_column='rt_ms'"
        )
    if onsets["trial_index"].duplicated().any():
        raise DataError(
            "the onset table has more than one row for a trial (the event occurred more than "
            "once in it); keep the occurrence to compare before calling"
        )
    joined = trials.merge(onsets[["trial_index", onset_column]], on="trial_index", how="left")
    return compare_onsets(joined, window_exit_column, onset_column, by=by)
