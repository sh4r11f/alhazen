"""Frame QA: per-frame interval recording plus a dropped-frame *policy*.

Every run records every frame interval; dropped frames are detected online
against the measured refresh rate and handled per the configured policy —
including actually aborting, which is the part a hand-rolled frame check
usually leaves commented out. Analysis gets the full interval log either
way; the policy only decides how loudly the live session reacts.

Two things the monitor says about a trial, and where they go:

- **Per frame**, every drop is a DEBUG line. A session log that is 308 lines
  of "dropped frame" and two of anything else is not a record of the session
  (it was, on the rig, before this); the frame log already holds every
  interval.
- **Per trial**, ``end_trial()`` sums the trial up — how many frames, how many
  dropped, the worst — in one line, and under ``recycle_trial`` returns the
  verdict the engine turns into a ``DROPPED_FRAMES`` outcome.

The same module also holds ``FrameTimeline``: the other half of taking frames
seriously, where a stimulus schedule is written in frames rather than in
milliseconds that the display will round anyway.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from alhazen.config.models import FrameQAConfig
from alhazen.data.atomic import replace_atomically
from alhazen.data.journal import frames_csv_text
from alhazen.data.percents import compared_percents
from alhazen.errors import FrameQAError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FrameRecord:
    trial_index: int
    t: float
    interval_s: float
    dropped: bool


@dataclass(frozen=True)
class TrialFrameSummary:
    """What one trial's frames added up to, from :meth:`FrameMonitor.end_trial`.

    ``n_frames`` counts measured intervals: the first flip of a trial only
    sets the reference point, so a trial of N flips has N-1 of them.
    ``recycle`` is the ``recycle_trial`` policy's verdict — True when a
    COMPLETED trial's dropped fraction exceeded the budget — and ``reason``
    says so in words for the trial record. Both are False/None under every
    other policy, and for a trial that did not complete: a fixation break is
    already being re-served, and recycling it again would count twice.
    """

    trial_index: int
    n_frames: int
    n_dropped: int
    worst_interval_s: float
    recycle: bool = False
    reason: str | None = None
    # Refreshes that passed with no flip (see missed_refreshes), and the
    # refreshes the trial's measured intervals spanned: n_frames + n_missed.
    n_missed_refreshes: int = 0
    n_refreshes: int = 0
    # Which of the two the budgets were held against (FrameQAConfig.count).
    count: str = "missed_refreshes"

    @property
    def n_late_flips(self) -> int:
        """Intervals over the tolerance: what ``n_dropped`` has always held.
        One stall of five frames is one late flip and four missed refreshes."""
        return self.n_dropped

    @property
    def dropped_fraction(self) -> float:
        """The fraction the budgets are held against: missed refreshes of the
        refreshes the trial spanned, or late flips of its measured intervals
        (``FrameQAConfig.count``)."""
        if self.count == "late_flips":
            return self.n_dropped / self.n_frames if self.n_frames else 0.0
        return self.n_missed_refreshes / self.n_refreshes if self.n_refreshes else 0.0


def refreshes_spanned(interval_s: float, period_s: float) -> int:
    """How many refreshes a flip-to-flip interval took, to the nearest one
    and never fewer than one: an on-time frame is 1, a flip that came one
    refresh late is 2."""
    return max(1, math.floor(interval_s / period_s + 0.5))


def missed_refreshes(interval_s: float, period_s: float) -> int:
    """Refreshes that passed during an interval without a new frame: the
    refreshes it spanned, less the one that ended it."""
    return refreshes_spanned(interval_s, period_s) - 1


@dataclass(frozen=True)
class FramePeriod:
    """A frame period measured over a run of flips, with its spread.

    ``period_s`` is the span of the run divided by the refreshes it covered,
    so a missed refresh in the run is counted (``n_missed_refreshes``) and
    does not lengthen the estimate, and timestamp jitter on single flips
    averages out over the span. ``sd_s``, ``min_s`` and ``max_s`` describe
    the single flip-to-flip intervals; ``sd_s`` is taken over the intervals
    that spanned one refresh. All of it is the time ``flip()`` returned on the
    session clock: the regularity of the swap, not of the panel.
    """

    period_s: float
    n_intervals: int
    n_missed_refreshes: int
    sd_s: float
    min_s: float
    max_s: float
    median_s: float

    @property
    def rate_hz(self) -> float:
        return 1.0 / self.period_s

    def as_dict(self, time_base: str = "session clock at flip() return") -> dict[str, Any]:
        """As session.json records it (``display_timing.measured``).

        ``time_base`` names the clock the flips were read on. Never a panel
        onset: whichever clock, it was read when ``flip()`` returned.
        """
        return {
            "rate_hz": round(self.rate_hz, 4),
            "period_s": round(self.period_s, 9),
            "n_intervals": self.n_intervals,
            "n_missed_refreshes": self.n_missed_refreshes,
            "sd_s": round(self.sd_s, 9),
            "min_s": round(self.min_s, 9),
            "max_s": round(self.max_s, 9),
            "median_s": round(self.median_s, 9),
            "time_base": time_base,
        }


def frame_period_from_intervals(intervals: Any) -> FramePeriod:
    """The frame period a run of flip-to-flip intervals measures.

    The median interval says which refresh the run was locked to; each
    interval is then the whole number of those it spanned, and the period is
    the run's span over that total. Raises ValueError for fewer than two
    intervals or one that is not positive.
    """
    values = np.asarray(intervals, dtype=float)
    if values.size < 2:
        raise ValueError(
            f"a frame period needs at least two flip-to-flip intervals, got {values.size}"
        )
    if not np.all(np.isfinite(values)) or np.any(values <= 0):
        raise ValueError("flip-to-flip intervals must be finite and > 0")
    median = float(np.median(values))
    spans = np.maximum(1, np.floor(values / median + 0.5)).astype(int)
    period = float(values.sum() / spans.sum())
    single = values[spans == 1]
    return FramePeriod(
        period_s=period,
        n_intervals=int(values.size),
        n_missed_refreshes=int((spans - 1).sum()),
        sd_s=float(np.std(single)) if single.size else 0.0,
        min_s=float(values.min()),
        max_s=float(values.max()),
        median_s=median,
    )


def measure_frame_period(
    flip: Callable[[], None],
    now: Callable[[], float],
    *,
    n_flips: int,
    warmup_flips: int = 0,
) -> FramePeriod:
    """Flip ``n_flips`` times after ``warmup_flips`` unmeasured ones, stamp
    each as the engine does (the clock read right after ``flip()`` returns),
    and return the period with its spread."""
    if n_flips < 2:
        raise ValueError(f"measuring a frame period takes at least 2 flips, got {n_flips}")
    for _ in range(max(0, warmup_flips)):
        flip()
    flip()
    last = now()
    intervals = []
    for _ in range(n_flips):
        flip()
        t = now()
        intervals.append(t - last)
        last = t
    return frame_period_from_intervals(intervals)


# The clock a startup measurement reads: the session clock does not exist
# yet (it is zeroed once the window is up and measured), and is this same
# counter with an offset.
STARTUP_TIME_BASE = "host monotonic clock at flip() return"


def measure_display_timing(
    display: Any,
    *,
    nominal_hz: float,
    tolerance_hz: float,
    check_flips: int,
    n_flips: int,
    resolve: Callable[[float, float, float], float],
) -> tuple[float, dict[str, Any]]:
    """The refresh rate a session's frame math runs on, and what session.json
    says about where it came from (``display_timing``).

    First the short check every session has made (``measure_refresh_rate``
    over ``check_flips``), which refuses a display that cannot hold a rate at
    rest. Then, when ``n_flips`` > 0 and the display can time its own flips
    (``measure_frame_period``), the longer measurement: its period is the
    one used, and its spread is recorded. A display that cannot (the
    simulated one, which paces rather than measures) keeps the short check's
    rate and the record says so. ``resolve`` is ``config.resolve_refresh``:
    a rate that disagrees with the rig's nominal one is refused, here, before
    the session.
    """
    checked = float(display.measure_refresh_rate(check_flips))
    record: dict[str, Any] = {"source": "refresh_rate_check", "check_rate_hz": round(checked, 4)}
    rate = checked
    measure = getattr(display, "measure_frame_period", None)
    if n_flips > 0 and measure is not None:
        period: FramePeriod = measure(n_flips)
        rate = period.rate_hz
        record["source"] = "frame_period_measurement"
        record["measured"] = period.as_dict(
            getattr(display, "frame_period_time_base", STARTUP_TIME_BASE)
        )
        if period.n_missed_refreshes:
            log.warning(
                "the display missed %d refreshes in the %d-flip frame period measurement "
                "(longest interval %.1f ms against a %.2f ms period); the period is "
                "unaffected, the count is in session.json",
                period.n_missed_refreshes,
                period.n_intervals,
                period.max_s * 1000,
                period.period_s * 1000,
            )
    refresh_hz = resolve(nominal_hz, rate, tolerance_hz)
    record["refresh_rate_hz"] = round(refresh_hz, 4)
    record["frame_period_s"] = round(1.0 / refresh_hz, 9)
    return refresh_hz, record


class FrameMonitor:
    """Fed one timestamp per flip by the engine; keeps the log and applies
    the policy. The first flip of each trial only establishes the reference
    point — an inter-trial gap is not a dropped frame."""

    def __init__(self, cfg: FrameQAConfig, refresh_rate_hz: float) -> None:
        self._cfg = cfg
        self._expected = 1.0 / refresh_rate_hz
        self._threshold = self._expected * (1.0 + cfg.tolerance)
        self._records: list[FrameRecord] = []
        # The intervals alone, kept beside the records so the live monitor's
        # frame-timing panel can histogram a long session without copying
        # every record on every publish.
        self._intervals: list[float] = []
        self._n_dropped = 0
        self._last_t: float | None = None
        self._trial_index = 0
        self._frames_this_trial = 0
        self._dropped_this_trial = 0
        self._missed_this_trial = 0
        self._worst_this_trial = 0.0
        # Trials recycled back to back; reset by any trial that is not.
        self._consecutive_recycles = 0
        # The summary of the trial that ended last, kept for the rest of the
        # session rather than handed to the engine alone. The runner reads it
        # to say whether the display was failing while a subject's failures
        # piled up, without adding a column to the trial record.
        self.last_trial: TrialFrameSummary | None = None

    @property
    def records(self) -> list[FrameRecord]:
        return list(self._records)

    @property
    def expected_s(self) -> float:
        """One frame period at the measured refresh rate."""
        return self._expected

    @property
    def threshold_s(self) -> float:
        """The interval past which a frame counts as dropped."""
        return self._threshold

    @property
    def n_dropped(self) -> int:
        """Dropped frames over the whole session so far."""
        return self._n_dropped

    @property
    def has_measurements(self) -> bool:
        return bool(self._intervals)

    def intervals_s(self) -> np.ndarray:
        """Every measured flip-to-flip interval so far, in order, as an array."""
        return np.asarray(self._intervals, dtype=float)

    def start_trial(self, trial_index: int) -> None:
        self._trial_index = trial_index
        self._last_t = None
        self._frames_this_trial = 0
        self._dropped_this_trial = 0
        self._missed_this_trial = 0
        self._worst_this_trial = 0.0

    @property
    def missed_this_trial(self) -> int:
        """Refreshes missed so far in the trial being run."""
        return self._missed_this_trial

    @property
    def worst_this_trial_s(self) -> float:
        """The longest flip-to-flip interval so far in the trial being run."""
        return self._worst_this_trial

    def note_flip(self, t: float) -> bool:
        """Record one flip; return True if that frame was dropped. Raises
        FrameQAError under the abort_run policy once the per-trial budget is
        exceeded — after recording, so the log always holds the evidence."""
        if self._last_t is None:
            self._last_t = t
            return False
        interval = t - self._last_t
        self._last_t = t
        dropped = interval > self._threshold
        self._records.append(
            FrameRecord(trial_index=self._trial_index, t=t, interval_s=interval, dropped=dropped)
        )
        self._intervals.append(interval)
        self._frames_this_trial += 1
        self._worst_this_trial = max(self._worst_this_trial, interval)
        # Counted whether or not the flip was "late" by the tolerance: the
        # two agree at the shipped tolerance of half a frame.
        self._missed_this_trial += missed_refreshes(interval, self._expected)
        if not dropped:
            return False

        self._dropped_this_trial += 1
        self._n_dropped += 1
        # DEBUG whatever the policy: the per-trial line from end_trial() is
        # what the session log carries, and the frame log holds every interval.
        log.debug(
            "dropped frame on trial %d: %.1f ms (expected %.1f ms)",
            self._trial_index,
            interval * 1000,
            self._expected * 1000,
        )
        counted = (
            self._dropped_this_trial if self._cfg.count == "late_flips" else self._missed_this_trial
        )
        if self._cfg.policy == "abort_run" and counted > self._cfg.max_dropped_per_trial:
            what = "late flips" if self._cfg.count == "late_flips" else "missed refreshes"
            raise FrameQAError(
                f"{counted} {what} in trial {self._trial_index} "
                f"(budget {self._cfg.max_dropped_per_trial}, policy abort_run) — "
                f"the frame log holds the intervals"
            )
        return True

    def end_trial(self, *, completed: bool = True) -> TrialFrameSummary:
        """Sum the trial up: one log line if it dropped anything, and the
        ``recycle_trial`` verdict for the engine.

        The verdict is made here, at the end, rather than frame by frame:
        the budget is a fraction of the trial's frames, and a fraction is only
        known once the trial's length is. One early drop in a trial that goes
        on for 300 more frames is not a recycled trial.

        ``completed`` is the engine's answer to "did this trial reach a
        completed outcome", and it has to be asked because only a completed
        trial can be recycled: one that already ended in a fixation break, or
        in a pause, is being re-served for its own reason and the engine
        leaves it alone (core/engine.py). Counting those as recycles here —
        which is what this did — made a healthy display raise
        ``FrameQAError`` after a run of fixation breaks that dropped a frame
        each, with not one ``DROPPED_FRAMES`` row in the data to back the
        claim, and put "— trial recycled" in the log for trials nothing
        recycled.

        A non-completed trial therefore leaves the consecutive count where it
        was rather than resetting it: it is neither a recycle nor evidence
        that the display recovered. Its dropped frames are still logged — the
        evidence belongs in the log whatever the outcome was.

        Raises ``FrameQAError`` once ``max_consecutive_recycles`` trials in a
        row have been recycled — after logging the trial, so the log holds
        the evidence. A display that bad would otherwise be re-served the
        same conditions until somebody noticed the block never ends.

        The dropped fraction in the reason and in the log line is written on
        the side of the budget it is really on (``alhazen.data.percents``).
        With one fixed decimal, 21 of 209 frames against the shipped 10%
        budget read "(10.0%), over the 10% budget", and whole percents wrote
        a 7.5% budget as "8%". A number that contradicts its own verdict is
        a number nobody can trust.
        """
        n_intervals, late = self._frames_this_trial, self._dropped_this_trial
        missed = self._missed_this_trial
        n_refreshes = n_intervals + missed
        # What the budget is held against (FrameQAConfig.count): refreshes
        # missed, of the refreshes the trial spanned; or flips that came late,
        # of the trial's intervals, as before 3.x. One stall of five frames is
        # four of the first and one of the second.
        by_late = self._cfg.count == "late_flips"
        n, dropped = (n_intervals, late) if by_late else (n_refreshes, missed)
        said = "frames dropped" if by_late else "refreshes missed"
        # A trial with no measured interval dropped nothing, and has no
        # fraction to divide out.
        fraction = dropped / n if n else 0.0
        budget = self._cfg.max_dropped_fraction
        # Over the budget means MORE than it: a trial exactly at the budget is
        # within it. The runner's failure-streak pause (session/runner.py)
        # asks the same question of the same fraction, under every policy.
        over_budget = fraction > budget
        recycle = self._cfg.policy == "recycle_trial" and completed and over_budget
        reason = None
        if dropped:
            # Written from the comparison just made: a trial over the budget
            # gets as many decimals as it takes to read over it ("10.05%",
            # never "10.0%"), and one within it reads at or under it. At
            # least one decimal, as these lines have always had. The budget is
            # written exactly as configured ("7.5%", never "8%").
            shown_fraction, shown_budget = compared_percents(
                fraction, ">" if over_budget else "<=", budget, min_places=1
            )
            if recycle:
                reason = (
                    f"{dropped} of {n} {said} ({shown_fraction}), over the "
                    f"{shown_budget} budget (frame_qa.max_dropped_fraction)"
                )
            # One line per trial that dropped anything. WARNING under every
            # policy that asked to hear about drops; DEBUG under ``log``,
            # which asked not to. It shows the same fraction as the reason,
            # so this line can never read within a budget that the recycle,
            # or the runner's pause, says the trial went over.
            level = logging.DEBUG if self._cfg.policy == "log" else logging.WARNING
            log.log(
                level,
                "trial %d: %d of %d %s (%s), worst %.1f ms against %.1f ms expected%s",
                self._trial_index,
                dropped,
                n,
                said,
                shown_fraction,
                self._worst_this_trial * 1000,
                self._expected * 1000,
                " — trial recycled" if recycle else "",
            )
        if completed:
            self._consecutive_recycles = self._consecutive_recycles + 1 if recycle else 0
        summary = TrialFrameSummary(
            trial_index=self._trial_index,
            n_frames=n_intervals,
            n_dropped=late,
            worst_interval_s=self._worst_this_trial,
            recycle=recycle,
            reason=reason,
            n_missed_refreshes=missed,
            n_refreshes=n_refreshes,
            count=self._cfg.count,
        )
        # Stored before the check below can raise, so the trial that aborted a
        # run is still the one on record.
        self.last_trial = summary
        if self._consecutive_recycles >= self._cfg.max_consecutive_recycles:
            raise FrameQAError(
                f"{self._consecutive_recycles} trials in a row recycled for dropped frames "
                f"(frame_qa.max_consecutive_recycles), the last one trial {self._trial_index}: "
                f"{reason}. The display is not holding its {1.0 / self._expected:.0f} Hz "
                f"refresh — this is the panel, the video mode or another application, not "
                f"the subject. Close other applications, check the video mode and the "
                f"cable, and run --mode measure before the next session."
            )
        return summary

    @property
    def dropped_fraction_budget(self) -> float:
        """The fraction of a trial's frames that may drop before the trial has
        not shown what the config describes.

        The ``recycle_trial`` budget, readable under every policy so the rest
        of the session can say "over budget" in the same terms frame QA does.
        """
        return self._cfg.max_dropped_fraction

    @property
    def marks_trials(self) -> bool:
        """Whether the engine should count drops on the trial record — true
        for the policies where analysis is meant to see per-trial drops."""
        return self._cfg.policy in ("mark_trial", "recycle_trial", "abort_run")

    def records_since(self, offset: int) -> list[FrameRecord]:
        """Copy only the records appended since a consumer's last read."""
        return self._records[offset:]

    def save(self, path: Path) -> None:
        text = frames_csv_text((r.trial_index, r.t, r.interval_s, r.dropped) for r in self._records)
        replace_atomically(path, text, newline="")


@dataclass(frozen=True)
class Keyframe:
    """One scheduled change: at ``frame``, set ``attr`` of stimulus ``key``.

    ``ramp_to`` turns it into a linear ramp running until ``until_frame``,
    which is how a stimulus moves without a phase doing arithmetic every
    frame. Ramps interpolate floats and tuples of floats (a position).
    """

    frame: int
    key: str
    attr: str
    value: Any
    ramp_to: Any = None
    until_frame: int | None = None


class FrameTimeline:
    """A stimulus schedule indexed by frame, compiled once and then replayed.

    Frame-indexed rather than time-indexed on purpose: a display can only
    change on a flip, so "50 ms after onset" is a wish while "frame 3" is what
    actually happens. Compiling the wish into frames once, against the measured
    refresh rate, means every trial of the session shows the identical
    sequence — and that an analysis can say exactly which frame a stimulus
    moved on rather than inferring it from timestamps.

    Pure data: no stimuli, no window, no clock. ``FrameSequence`` (the phase)
    is what applies it.
    """

    def __init__(self, n_frames: int) -> None:
        if n_frames < 1:
            raise ValueError(f"a timeline needs at least one frame, got {n_frames}")
        self.n_frames = n_frames
        self._keyframes: list[Keyframe] = []
        self._visible: dict[str, list[tuple[int, bool]]] = {}
        self._events: dict[int, list[tuple[str, dict[str, Any] | None]]] = {}

    # -- building ------------------------------------------------------

    def at(self, frame: int, key: str, attr: str, value: Any) -> FrameTimeline:
        """Set an attribute on one frame. Returns self, so a timeline reads as
        a sequence of statements."""
        self._keyframes.append(Keyframe(self._check(frame), key, attr, value))
        return self

    def ramp(
        self, key: str, attr: str, start: Any, end: Any, from_frame: int, to_frame: int
    ) -> FrameTimeline:
        """Interpolate an attribute linearly between two frames."""
        if to_frame <= from_frame:
            raise ValueError(f"a ramp must end after it starts ({from_frame} -> {to_frame})")
        self._keyframes.append(
            Keyframe(
                self._check(from_frame),
                key,
                attr,
                start,
                ramp_to=end,
                until_frame=self._check(to_frame),
            )
        )
        return self

    def show(self, key: str, from_frame: int, to_frame: int | None = None) -> FrameTimeline:
        """Draw ``key`` from one frame until another (exclusive), or to the end."""
        end = self.n_frames if to_frame is None else self._check(to_frame)
        spans = self._visible.setdefault(key, [])
        spans.append((self._check(from_frame), True))
        spans.append((end, False))
        return self

    def event(self, frame: int, name: str, payload: dict[str, Any] | None = None) -> FrameTimeline:
        """Queue an event on a specific frame's flip, with an optional
        payload (the item a presentation shows, say), which is emitted with
        it."""
        entry = (name, dict(payload) if payload is not None else None)
        self._events.setdefault(self._check(frame), []).append(entry)
        return self

    def _check(self, frame: int) -> int:
        if not 0 <= frame <= self.n_frames:
            raise ValueError(f"frame {frame} is outside this timeline (0..{self.n_frames})")
        return frame

    # -- playback ------------------------------------------------------

    def settings_at(self, frame: int) -> list[tuple[str, str, Any]]:
        """``(stimulus key, attribute, value)`` for one frame: every keyframe
        that has taken effect by now, with ramps evaluated at this frame."""
        settings: list[tuple[str, str, Any]] = []
        for kf in self._keyframes:
            if frame < kf.frame:
                continue
            if kf.ramp_to is None or kf.until_frame is None:
                settings.append((kf.key, kf.attr, kf.value))
                continue
            span = kf.until_frame - kf.frame
            fraction = min(max((frame - kf.frame) / span, 0.0), 1.0)
            settings.append((kf.key, kf.attr, _interpolate(kf.value, kf.ramp_to, fraction)))
        return settings

    def visible_at(self, frame: int) -> list[str]:
        """Which stimuli are drawn on this frame, in the order they were
        first shown — so a timeline's draw order is its declaration order."""
        drawn = []
        for key, spans in self._visible.items():
            state = False
            for at_frame, visible in sorted(spans):
                if frame >= at_frame:
                    state = visible
            if state:
                drawn.append(key)
        return drawn

    def events_at(self, frame: int) -> list[str]:
        return [name for name, _payload in self._events.get(frame, ())]

    def event_payloads_at(self, frame: int) -> list[tuple[str, dict[str, Any] | None]]:
        """``(name, payload)`` for each event on this frame's flip, in the
        order they were queued; the payload is None for an event given
        none."""
        return [
            (name, dict(payload) if payload is not None else None)
            for name, payload in self._events.get(frame, ())
        ]


def _interpolate(start: Any, end: Any, fraction: float) -> Any:
    if isinstance(start, tuple):
        return tuple(s + (e - s) * fraction for s, e in zip(start, end, strict=True))
    return start + (end - start) * fraction
