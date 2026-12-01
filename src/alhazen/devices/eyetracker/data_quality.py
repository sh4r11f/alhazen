"""Eye-tracking data quality: accuracy in two angles, precision, data loss.

What a validation can say about the gaze signal beyond "how far off":

- **Accuracy, twice.** ``error_deg`` is the nominal angle, pixels over the
  screen's ``px_per_deg`` — the linear model that placed every stimulus
  (display/screen.py), and the one the rig's limits are held to. The
  *physical* angle is the one between the two lines of sight, from an eye on
  the screen's normal through its centre at the viewing distance
  (:func:`physical_angle_deg`). They agree at the centre and part with
  eccentricity; both are reported, neither replaces the other. On a rig
  that asked for ``monitor.visual_angle: tangent`` the model that placed
  the stimuli *is* the physical one, so the two are the same number, and
  ``rms_s2s_deg``/``sd_deg`` below are angles between lines of sight too.
- **Precision.** RMS of the sample-to-sample distances (``rms_s2s_deg``) and
  the spread about the mean (``sd_deg``: sqrt of the x and y variances
  summed, population variance), over one target's measurement window.
- **Data loss.** Of the samples the tracker should have delivered in that
  window, the fraction that never arrived or carried no position.

Precision and loss are properties of the sample stream, so they say which
stream they were computed from (``sample_source``): the tracker's own
samples at its native rate where the backend can hand them over (the
optional ``native_samples`` capability, protocol.py — the TRACKPixx3's
schedule recording), else the walk's once-per-frame reads
(``frame_reads``). A sample-to-sample RMS at 120 Hz is not one at 2 kHz, and
the record never passes the first off as the second.

Pure functions and plain data: nothing here touches a device or a display.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from alhazen.display.screen import Screen

_TAN_ONE_DEG = math.tan(math.radians(1.0))

SOURCE_FRAME_READS = "frame_reads"
SUMMARY_SCHEMA = 1

# The validation layout that shares no point with HV5, HV9 or HV13: four
# points at half eccentricity on the axes and four at three quarters on the
# diagonals, as fractions of the calibrated half-width and half-height. All
# inside the calibrated field, so it measures the fit between its own points.
HELD_OUT_FRACTIONS: tuple[tuple[float, float], ...] = (
    (0.5, 0.0),
    (-0.5, 0.0),
    (0.0, 0.5),
    (0.0, -0.5),
    (0.75, 0.75),
    (-0.75, 0.75),
    (0.75, -0.75),
    (-0.75, -0.75),
)


def held_out_targets(screen: Screen, area: float) -> list[tuple[float, float]]:
    """The ``held_out`` validation points, centered px (y up)."""
    w = (screen.width_px / 2.0) * area
    h = (screen.height_px / 2.0) * area
    return [(fx * w, fy * h) for fx, fy in HELD_OUT_FRACTIONS]


def physical_angle_deg(
    a_px: tuple[float, float], b_px: tuple[float, float], screen: Screen
) -> float:
    """The angle at the eye between two screen points (centered px), for an
    eye on the screen's normal through its centre at the viewing distance.

    ``px_per_deg`` is ``px_per_cm * distance_cm * tan(1 deg)`` (screen.py),
    so a point's offset over the viewing distance is its px times
    ``tan(1 deg) / px_per_deg``: the geometry is recovered from the Screen
    alone. A flat screen and a centred eye are assumed; a rig whose eye sits
    off that axis has a physical angle this does not know.
    """
    k = _TAN_ONE_DEG / screen.px_per_deg
    ax, ay, bx, by = a_px[0] * k, a_px[1] * k, b_px[0] * k, b_px[1] * k
    dot = ax * bx + ay * by + 1.0
    norm = math.sqrt(ax * ax + ay * ay + 1.0) * math.sqrt(bx * bx + by * by + 1.0)
    return math.degrees(math.acos(max(-1.0, min(1.0, dot / norm))))


@dataclass(frozen=True)
class NativeSamples:
    """A stretch of the tracker's own samples, at its native rate.

    ``t`` is each sample's time on the session clock and ``time_base`` what
    kind of time that is (protocol.py TIME_BASE_*); ``x``/``y`` are centered
    px (y up), NaN where the sample carried no position (a blink, a lost
    eye). ``rate_hz`` is the stream's rate where the backend knows it, so
    samples that never arrived can be counted.
    """

    t: np.ndarray
    x: np.ndarray
    y: np.ndarray
    rate_hz: float | None
    time_base: str
    source: str


def measure_quality(
    x: Sequence[float] | np.ndarray,
    y: Sequence[float] | np.ndarray,
    screen: Screen,
    *,
    source: str,
    rate_hz: float | None = None,
    span_s: float | None = None,
    time_base: str | None = None,
) -> dict[str, Any]:
    """Precision and data loss of one window of samples, in stream order.

    ``x``/``y`` are centered px, NaN for a sample with no position. A
    sample-to-sample step counts only between two neighbours that both hold
    a position. With ``rate_hz`` and ``span_s`` (first to last sample) the
    samples expected are counted from them, so ones that never arrived are
    loss too; without, loss is the delivered samples with no position.
    """
    xs = np.asarray(x, dtype=float)
    ys = np.asarray(y, dtype=float)
    valid = np.isfinite(xs) & np.isfinite(ys)
    n, n_valid = int(len(xs)), int(valid.sum())
    expected = n
    if rate_hz and span_s is not None and n:
        expected = max(n, int(round(span_s * rate_hz)) + 1)
    rms = rms_physical = sd = None
    pairs = valid[1:] & valid[:-1] if n > 1 else np.zeros(0, dtype=bool)
    n_pairs = int(pairs.sum())
    if n_pairs:
        dx, dy = np.diff(xs)[pairs], np.diff(ys)[pairs]
        rms = screen.px2deg(float(np.sqrt(np.mean(dx * dx + dy * dy))))
        k = _TAN_ONE_DEG / screen.px_per_deg
        ax, ay = xs[:-1][pairs] * k, ys[:-1][pairs] * k
        bx, by = xs[1:][pairs] * k, ys[1:][pairs] * k
        # The angle between neighbouring lines of sight, from the cross
        # product: a step of a hundredth of a degree is lost in an arccos.
        cx, cy, cz = ay - by, bx - ax, ax * by - ay * bx
        cross = np.sqrt(cx * cx + cy * cy + cz * cz)
        dot = ax * bx + ay * by + 1.0
        steps = np.degrees(np.arctan2(cross, dot))
        rms_physical = float(np.sqrt(np.mean(steps * steps)))
        if screen.model != "linear":
            rms = rms_physical
    if n_valid >= 2:
        if screen.model == "linear":
            sd = screen.px2deg(float(np.sqrt(np.var(xs[valid]) + np.var(ys[valid]))))
        else:
            centre = (float(np.mean(xs[valid])), float(np.mean(ys[valid])))
            away = [
                screen.separation_deg((float(px), float(py)), centre)
                for px, py in zip(xs[valid], ys[valid], strict=True)
            ]
            sd = float(np.sqrt(np.mean(np.square(away))))
    return {
        "sample_source": source,
        "sample_time_base": time_base,
        "rate_hz": rate_hz,
        "n_samples": n,
        "n_valid": n_valid,
        "n_expected": expected,
        "n_pairs": n_pairs,
        "rms_s2s_deg": rms,
        "rms_s2s_physical_deg": rms_physical,
        "sd_deg": sd,
        "data_loss": (1.0 - n_valid / expected) if expected else None,
    }


def native_quality(
    samples: NativeSamples, t_start: float, t_end: float, screen: Screen
) -> dict[str, Any] | None:
    """:func:`measure_quality` over the native samples in a window; None
    when the window holds none (nothing to say, not a loss of all of it)."""
    inside = (samples.t >= t_start) & (samples.t <= t_end)
    if not inside.any():
        return None
    return {
        **measure_quality(
            samples.x[inside],
            samples.y[inside],
            screen,
            source=samples.source,
            rate_hz=samples.rate_hz,
            span_s=t_end - t_start,
            time_base=samples.time_base,
        ),
        "window_t": [t_start, t_end],
    }


def _median(values: Sequence[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return statistics.median(kept) if kept else None


def validation_quality(payload: Mapping[str, Any]) -> dict[str, Any]:
    """One validation's line in the session summary, from its event payload."""
    targets = payload.get("targets", [])
    qualities = [t["quality"] for t in targets if t.get("quality")]
    physical = [t["physical_error_deg"] for t in targets if t.get("physical_error_deg") is not None]
    valid = sum(q["n_valid"] for q in qualities)
    expected = sum(q["n_expected"] for q in qualities)
    return {
        "t": payload.get("t"),
        "accepted": payload.get("accepted"),
        "aborted": payload.get("aborted"),
        "fault": payload.get("fault"),
        "target_set": payload.get("target_set"),
        "n_targets": payload.get("n_targets"),
        "n_missed": payload.get("n_missed"),
        "n_in_calibration": sum(1 for t in targets if t.get("in_calibration") is True),
        "n_not_in_calibration": sum(1 for t in targets if t.get("in_calibration") is False),
        "mean_error_deg": payload.get("mean_error_deg"),
        "max_error_deg": payload.get("max_error_deg"),
        "mean_physical_error_deg": sum(physical) / len(physical) if physical else None,
        "max_physical_error_deg": max(physical) if physical else None,
        "mean_threshold_deg": payload.get("mean_threshold_deg"),
        "worst_threshold_deg": payload.get("worst_threshold_deg"),
        "limit_rule": payload.get("limit_rule"),
        "sample_sources": sorted({q["sample_source"] for q in qualities}),
        "median_rms_s2s_deg": _median([q["rms_s2s_deg"] for q in qualities]),
        "median_sd_deg": _median([q["sd_deg"] for q in qualities]),
        "data_loss": (1.0 - valid / expected) if expected else None,
        "targets": [
            {
                "target_px": t.get("target_px"),
                "source": t.get("source"),
                "in_calibration": t.get("in_calibration"),
                "error_deg": t.get("error_deg"),
                "physical_error_deg": t.get("physical_error_deg"),
                "miss_reason": t.get("miss_reason"),
                "quality": t.get("quality"),
            }
            for t in targets
        ],
    }


def session_summary(
    validations: Sequence[Mapping[str, Any]], *, tracker: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The per-session data-quality record: every validation the session
    ran, in order, with the last one that reached a verdict named."""
    lines = [validation_quality(payload) for payload in validations]
    judged = [i for i, line in enumerate(lines) if not line["aborted"]]
    return {
        "schema": SUMMARY_SCHEMA,
        "angles": {
            "error_deg": (
                "nominal: the model that placed the stimuli (px / px_per_deg unless "
                "the rig's monitor.visual_angle is tangent, then the physical angle)"
            ),
            "physical_error_deg": (
                "angle between the lines of sight to target and gaze, eye on the "
                "screen normal through its centre"
            ),
        },
        "tracker": dict(tracker) if tracker is not None else None,
        "n_validations": len(lines),
        "last_judged_validation": judged[-1] if judged else None,
        "validations": lines,
    }


__all__ = [
    "HELD_OUT_FRACTIONS",
    "SOURCE_FRAME_READS",
    "SUMMARY_SCHEMA",
    "NativeSamples",
    "held_out_targets",
    "measure_quality",
    "native_quality",
    "physical_angle_deg",
    "session_summary",
    "validation_quality",
]
