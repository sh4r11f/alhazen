"""Gaze-driven phases: acquire fixation, hold it, respond, land.

Between them these are the state machine of every fixation-and-saccade
experiment, and they are what a ported task should be able to compose without
writing a phase of its own.

Two rules run through all of them:

- **The blink rule.** ``ctx.regions[...].contains(None)`` is False, so an
  unverifiable gaze sample is outside every region. Fixation is never credited
  when it cannot be verified, and a blink on the final frame of a hold is a
  break, not a lucky pass — which is why the gaze check comes before the
  completion check, not after.
- **Plain values in, no config.** Constructors take seconds, region names,
  stimulus keys and Outcomes. Resolving a ``Duration`` against the measured
  refresh rate is the task's job, done once in ``build_trial``.

And one about time: every duration, timeout and dwell here is asked about
with ``ctx.time_up`` before the phase draws, and ends the phase through
``ctx.end_undrawn``, so a phase of d seconds is on screen for d — to the
nearest frame, never one frame more (docs/architecture.md §2.3). What a
phase measures from its inputs (a break, a departure, a landing) is looked
at first, on that frame too: the time-up frame's inputs still count.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from alhazen.config.models import Foreperiod, whole_frames
from alhazen.core.trial import CircleRegion, Outcome, PhaseAction, TrialContext
from alhazen.task.phases._draw import draw_stimuli
from alhazen.task.phases._record import column_name, column_prefix, record_once

# ---------------------------------------------------------------------------
# What the phases write about a response, a hold and an endpoint
# ---------------------------------------------------------------------------
#
# These strings are data: they are written to trials.csv, so they are added
# to and never renamed (tests/unit/test_gaze_outcomes.py pins them).

# ``<rt_record_key>_status``, written by StimulusResponse when it ends.
RESPONSE_DEPARTED = "departed"  # a measured sample outside the window
# The legacy rule only (no ``on_track_lost``): the phase ended on a frame
# with no gaze sample. The recorded reaction time is that frame's, and
# whether the eye moved is not known.
RESPONSE_SAMPLE_MISSING = "sample_missing"
RESPONSE_ANTICIPATION = "anticipation"  # departed sooner than min_latency_s
RESPONSE_LATE = "late"  # departed later than max_latency_s
RESPONSE_TRACK_LOST = "track_lost"  # no sample for longer than the grace
RESPONSE_NONE = "no_response"  # the eye was seen in the window to the timeout
RESPONSE_STATUSES: tuple[str, ...] = (
    RESPONSE_DEPARTED,
    RESPONSE_SAMPLE_MISSING,
    RESPONSE_ANTICIPATION,
    RESPONSE_LATE,
    RESPONSE_TRACK_LOST,
    RESPONSE_NONE,
)

# ``<prefix>_status``, written by HoldFixation when it ends.
HOLD_HELD = "held"
HOLD_GAZE_LEFT = "gaze_left"  # a measured sample outside the window
HOLD_TRACK_LOST = "track_lost"  # no sample for longer than the grace
HOLD_STATUSES: tuple[str, ...] = (HOLD_HELD, HOLD_GAZE_LEFT, HOLD_TRACK_LOST)

# ``<prefix>_rule``, written by LandingCheck: which sample its endpoint is.
ENDPOINT_FIRST_IN_WINDOW = "first_in_window"  # the crossing, mid-flight
ENDPOINT_AFTER_DWELL = "after_dwell"  # the last sample endpoint_dwell_s later
ENDPOINT_RULES: tuple[str, ...] = (ENDPOINT_FIRST_IN_WINDOW, ENDPOINT_AFTER_DWELL)

_GAP_SUFFIXES = ("n_gaps", "gap_max_ms", "gap_total_ms")

# The default grace, in frame periods. A gap is timed from the first frame
# read without a sample, so the second such frame is one period in and the
# third is two: 1.5 waits out two frames and ends on the third, with half a
# frame of margin against a clock that is not exact.
_DEFAULT_GRACE_FRAMES = 1.5

# Every column each landing phase writes under its record_prefix.
_ENDPOINT_SUFFIXES = ("in_target", "measured", "x_dva", "y_dva", "error_dva")
_LANDING_CHECK_SUFFIXES = (
    *_GAP_SUFFIXES,
    *_ENDPOINT_SUFFIXES,
    "rule",
    "entry_x_dva",
    "entry_y_dva",
    "dwell_samples",
)
_LANDING_SAMPLE_SUFFIXES = (
    *_GAP_SUFFIXES,
    *_ENDPOINT_SUFFIXES,
    "reference_x_dva",
    "reference_y_dva",
    "settled",
    "latency_ms",
)


def _grace_s(ctx: TrialContext, phase: str, missing_grace_s: float | None) -> float:
    """The grace in seconds: the one given, or about two frames."""
    if missing_grace_s is not None:
        return missing_grace_s
    period = ctx.frame_period_s
    if period is None:
        raise ValueError(
            f"{phase}'s default missing_grace_s is counted in frames, and this context has no "
            "frame_period_s: the engine sets it on every trial it runs, so this is a phase "
            "stepped by hand. Set ctx.frame_period_s, or pass missing_grace_s in seconds"
        )
    return _DEFAULT_GRACE_FRAMES * period


def _check_grace(phase: str, missing_grace_s: float | None) -> None:
    if missing_grace_s is not None and not (
        math.isfinite(missing_grace_s) and missing_grace_s >= 0
    ):
        raise ValueError(f"{phase}: missing_grace_s must be >= 0 s, got {missing_grace_s!r}")


class _Gaps:
    """The frames of one phase that were read with no gaze sample.

    A gap is a run of consecutive such frames. Its length is the time from
    the first frame read without a sample to the first one read with a sample
    again, or to the last frame the phase read: the frame loop's clock at each
    read, so it is resolved to a frame and is not the tracker's own account
    of how long the eye was lost. Three columns under ``prefix``, on the
    record from the phase's first frame and kept current on every one after:
    ``<prefix>_n_gaps``, ``<prefix>_gap_max_ms`` and ``<prefix>_gap_total_ms``.
    """

    def __init__(self, prefix: str) -> None:
        self._prefix = prefix

    def start(self, ctx: TrialContext) -> None:
        self._n = 0
        self._since: float | None = None
        self._closed_s = 0.0
        self._max_s = 0.0
        # The length of the gap that ended on the frame just noted, else 0.
        self.just_closed_s = 0.0
        self._write(ctx, 0.0)

    @property
    def open_s(self) -> float | None:
        """How long the gap open on the frame just noted has lasted, or None."""
        return self._open_s

    def note(self, ctx: TrialContext, now: float, missing: bool) -> None:
        self.just_closed_s = 0.0
        if missing:
            if self._since is None:
                self._since = now
                self._n += 1
            self._open_s = now - self._since
            self._max_s = max(self._max_s, self._open_s)
            self._write(ctx, self._open_s)
            return
        if self._since is not None:
            length = now - self._since
            self._since = None
            self._closed_s += length
            self._max_s = max(self._max_s, length)
            self.just_closed_s = length
        self._open_s = None
        self._write(ctx, 0.0)

    _open_s: float | None = None

    def _write(self, ctx: TrialContext, open_s: float) -> None:
        p = self._prefix
        ctx.record[f"{p}_n_gaps"] = self._n
        ctx.record[f"{p}_gap_max_ms"] = self._max_s * 1000.0
        ctx.record[f"{p}_gap_total_ms"] = (self._closed_s + open_s) * 1000.0


def _outcome(phase: str, label: str, outcome: object) -> Outcome:
    if not isinstance(outcome, Outcome):
        raise ValueError(f"{phase}({label}=...) must be an Outcome, got {outcome!r}")
    return outcome


class AcquireFixation:
    """Wait for gaze to enter the fixation window and hold it there.

    The hold timer resets on any excursion: the subject must hold fixation
    *continuously*, not accumulate the same total with gaps in it. Optionally
    blinks the fixation point on and off, which is what draws a naive subject's
    eye to it — timed on the clock rather than on frames, so the rate is right
    whatever the refresh rate: each half of the cycle is on screen for
    ``blink_period_s``, to the nearest frame.

    ``timeout_s`` is how long the point is on screen before the trial ends
    as ``on_timeout``, to the nearest frame (``ctx.time_up``); the frame on
    which the time runs out is not drawn. ``hold_s`` is not a time on
    screen but a gaze criterion — the time between the first and the latest
    sample read inside the window — and is measured between samples, as it
    always was.

    The time from the point's appearance to acquisition goes on the record
    under ``latency_record_key`` (default ``acquire_latency_s``), once, when
    fixation is acquired. A trial that acquires fixation twice — a second
    point, a re-fixation — gives each its own name, for the reason
    :class:`HoldFixation` gives: writing a name the record already holds is
    refused with a ValueError naming it (since 3.0; 2.6 to 2.x overwrote it
    with a ``FutureWarning``). The name is checked as ``HoldFixation``'s is.

    ``hold_region`` names a second window for the hold. The eye must be seen
    inside ``region`` to start the hold, and from then on only has to stay
    inside ``hold_region``; leaving it resets the hold, and the eye has to
    enter ``region`` again. The default, None, uses ``region`` for both, as
    before.

    ``missing_grace_s`` is how long a hold already started survives frames
    with no gaze sample. The default, None, is about two frames: two
    consecutive frames without a sample are waited out, the third resets the
    hold. ``0`` resets it on the first, the rule before this option existed.
    Fixation is never acquired on a frame with no sample, and a frame with
    no sample never starts a hold. The time waited counts toward ``hold_s``.

    The phase's gaps (frames read with no sample) go on the record as
    ``<prefix>_n_gaps``, ``<prefix>_gap_max_ms`` and
    ``<prefix>_gap_total_ms``; the prefix is ``latency_record_key`` unless
    ``gap_record_prefix`` names another.
    """

    name = "acquire_fixation"

    def __init__(
        self,
        fixation_key: str = "fixation",
        region: str = "fixation",
        hold_s: float = 0.0,
        timeout_s: float = 2.0,
        on_timeout: Outcome | None = None,
        blink_period_s: float | None = None,
        onset_event: str | None = "FIX_ON",
        acquired_event: str | None = "FIX_ACQUIRED",
        *,
        latency_record_key: str = "acquire_latency_s",
        hold_region: str | None = None,
        missing_grace_s: float | None = None,
        gap_record_prefix: str | None = None,
    ) -> None:
        if on_timeout is None:
            raise ValueError("AcquireFixation needs an on_timeout outcome")
        _check_grace("AcquireFixation", missing_grace_s)
        self._missing_grace_s = missing_grace_s
        self._hold_region = hold_region
        self._fixation_key = fixation_key
        self._region = region
        self._hold_s = hold_s
        self._timeout_s = timeout_s
        self._on_timeout = on_timeout
        self._blink_period_s = blink_period_s
        self._onset_event = onset_event
        self._acquired_event = acquired_event
        self._latency_record_key = column_name(
            "AcquireFixation", "latency_record_key", latency_record_key
        )
        self._gaps = _Gaps(
            column_prefix(
                "AcquireFixation",
                "gap_record_prefix",
                gap_record_prefix or self._latency_record_key,
                _GAP_SUFFIXES,
            )
        )

    def on_enter(self, ctx: TrialContext) -> None:
        self._t0 = ctx.clock.now()
        self._blink_t = self._t0
        self._visible = True
        self._hold_start: float | None = None
        if self._hold_region is not None and self._hold_region not in ctx.regions:
            raise ValueError(
                f"AcquireFixation(hold_region={self._hold_region!r}) names a region this trial "
                f"does not have; its regions are {sorted(ctx.regions)}. Fix the name, or add "
                "the region in build_trial"
            )
        self._grace = _grace_s(ctx, "AcquireFixation", self._missing_grace_s)
        self._gaps.start(ctx)
        if self._onset_event is not None:
            ctx.emit_on_flip(self._onset_event)

    def on_frame(self, ctx: TrialContext) -> str | Outcome:
        # Before anything is drawn: the frame on which the time runs out is
        # past the timeout, so it is not this phase's to show.
        now = ctx.clock.now()
        gaze = ctx.inputs.gaze
        self._gaps.note(ctx, now, gaze is None)
        if ctx.time_up(self._t0, self._timeout_s):
            return ctx.end_undrawn(self._on_timeout)
        # Toggled before the draw for the same reason: each state is shown
        # for the period, and the frame the period runs out on already
        # belongs to the other state. Timed from the toggle itself, so the
        # cycle never drifts from the clock.
        if self._blink_period_s is not None and ctx.time_up(self._blink_t, self._blink_period_s):
            self._visible = not self._visible
            self._blink_t = now
        if self._visible:
            draw_stimuli(ctx, [self._fixation_key])

        if gaze is None:
            open_s = self._gaps.open_s
            # A hold already started waits out a short gap; nothing is
            # started, and nothing acquired, on a frame with no sample.
            if not (
                self._hold_start is not None
                and self._grace > 0
                and open_s is not None
                and open_s <= self._grace
            ):
                self._hold_start = None
            return PhaseAction.CONTINUE
        # Entering is judged against the entry window; once in, staying is
        # judged against the hold window.
        window = (
            self._hold_region
            if self._hold_start is not None and self._hold_region is not None
            else self._region
        )
        if ctx.regions[window].contains(gaze):
            if self._hold_start is None:
                self._hold_start = now
            # Tested on the same frame the hold started, not the next one:
            # hold_s=0 means "acquired as soon as gaze is inside", and a
            # phase that spent a frame deciding otherwise would report a
            # latency one frame longer than the subject actually took.
            if now - self._hold_start >= self._hold_s:
                if self._acquired_event is not None:
                    ctx.emit_on_flip(self._acquired_event)
                # Never over another phase's value in silence (HoldFixation
                # says why).
                record_once(
                    ctx,
                    self._latency_record_key,
                    now - self._t0,
                    phase="AcquireFixation",
                    argument="latency_record_key",
                )
                return PhaseAction.ADVANCE
        else:
            # Reset, not paused: the hold must be continuous, so the next
            # in-window frame starts an entirely fresh clock.
            self._hold_start = None
        return PhaseAction.CONTINUE


class HoldFixation:
    """Keep gaze inside a window for a jittered duration.

    The jitter is drawn once per trial from the session rng: a fixed foreperiod
    lets a subject time its response to the stimulus rather than react to it,
    which turns a reaction time into a guess about the clock.

    The drawn duration is how long the hold is on screen: the next phase's
    first frame appears that long after the hold's first, rounded to the
    nearest frame, half a frame up (``ctx.time_up``). Rounding to the nearest
    keeps the realised durations centred on the drawn ones. A jitter wider
    than the duration is refused, because some draws would be below zero — a
    trial with no foreperiod.

    The drawn duration goes on the record under ``duration_record_key``
    (default ``hold_duration_s``), written once, in ``on_enter``. A trial
    with two holds — a jittered foreperiod, then a fixed baseline with the
    stimulus up — gives each its own name
    (``duration_record_key="baseline_hold_s"``): under one name the second
    would replace the first, and the trials file would never hold the
    foreperiod the subject actually waited. A name the trial's record already holds
    when the hold starts — written by an earlier phase, the condition or
    ``build_trial`` — is refused with a ValueError naming the column, which
    stops the session there (since 3.0; 2.6 to 2.x overwrote it with a
    ``FutureWarning``). A name
    that is not a plain identifier, or that is one of the columns alhazen
    writes itself (``core.trial.TRIAL_RECORD_COLUMNS``), is refused here.

    ``missing_grace_s`` is how long gaze may be *unverifiable* before the
    hold ends. The default, None, is about two frames: two consecutive
    frames read with no sample are waited out and the third ends the hold
    (before review 1.2 the default was 0, and the first one ended it; pass
    ``missing_grace_s=0`` for that rule). A tracker whose live gaze is
    unfiltered, the TRACKPixx3's, reports no eye for a frame when one sample
    loses the corneal reflection; a real blink (150 ms and more) is longer
    than the default at any refresh rate in use and still ends the hold. Only
    a missing sample is waited for: a measured gaze outside the window breaks
    at once, and the hold never ends as held on a frame whose gaze is
    missing — it runs on until gaze is back, or the grace is over.

    A hold that ends because the grace ran out ends as ``on_track_lost``
    when one is given and as ``on_break`` when not (the default, and the only
    behavior before). Either way the record says which it was:
    ``<prefix>_status`` is ``held``, ``gaze_left`` (a measured sample outside
    the window) or ``track_lost`` (no sample for longer than the grace), and
    the hold's gaps are ``<prefix>_n_gaps``, ``<prefix>_gap_max_ms`` and
    ``<prefix>_gap_total_ms``. The prefix is ``duration_record_key`` unless
    ``gap_record_prefix`` names another. A gap is timed by the frame loop's
    reads, so to a frame.
    """

    name = "hold_fixation"

    def __init__(
        self,
        fixation_key: str = "fixation",
        region: str = "fixation",
        duration_s: float | None = None,
        jitter_s: float | None = None,
        on_break: Outcome | None = None,
        concurrent: list[str] | None = None,
        onset_event: str | None = None,
        *,
        foreperiod: Foreperiod | None = None,
        duration_record_key: str = "hold_duration_s",
        missing_grace_s: float | None = None,
        on_track_lost: Outcome | None = None,
        gap_record_prefix: str | None = None,
    ) -> None:
        if on_break is None:
            raise ValueError("HoldFixation needs an on_break outcome")
        _check_grace("HoldFixation", missing_grace_s)
        self._missing_grace_s = missing_grace_s
        self._on_track_lost = (
            on_break
            if on_track_lost is None
            else _outcome("HoldFixation", "on_track_lost", on_track_lost)
        )
        if foreperiod is not None:
            if duration_s is not None or jitter_s is not None:
                raise ValueError(
                    "HoldFixation takes its duration from foreperiod, or from duration_s "
                    "(and jitter_s), not both: the two would say different things"
                )
            if not isinstance(foreperiod, Foreperiod):
                raise TypeError(
                    f"HoldFixation foreperiod must be a Foreperiod "
                    f"(alhazen.config.models), got {foreperiod!r}"
                )
        else:
            duration_s = 0.5 if duration_s is None else duration_s
            jitter_s = 0.0 if jitter_s is None else jitter_s
            if jitter_s < 0:
                raise ValueError("jitter_s must be >= 0")
            if jitter_s > duration_s:
                # The draw is uniform on duration ± jitter, so part of it would
                # be below zero: those trials would have no foreperiod at all,
                # and ctx.time_up refuses a negative duration mid-session.
                # Caught here, where the numbers are written, rather than on
                # whichever trial first draws one.
                raise ValueError(
                    f"HoldFixation draws its duration from duration_s ± jitter_s, and jitter_s="
                    f"{jitter_s} is larger than duration_s={duration_s}: some trials would draw "
                    f"a negative hold. Make jitter_s <= duration_s"
                )
            # The same draw as before foreperiod existed: one rng.uniform over
            # duration ± jitter, and none at all without jitter.
            foreperiod = (
                Foreperiod(kind="uniform", min_s=duration_s - jitter_s, max_s=duration_s + jitter_s)
                if jitter_s > 0
                else Foreperiod(kind="fixed", duration_s=duration_s)
            )
        self.foreperiod = foreperiod
        self._fixation_key = fixation_key
        self._region = region
        self._on_break = on_break
        self._concurrent = list(concurrent or [])
        self._onset_event = onset_event
        self._duration_record_key = column_name(
            "HoldFixation", "duration_record_key", duration_record_key
        )
        self._prefix = column_prefix(
            "HoldFixation",
            "gap_record_prefix",
            gap_record_prefix or self._duration_record_key,
            (*_GAP_SUFFIXES, "status"),
        )
        self._gaps = _Gaps(self._prefix)
        stem = self._duration_record_key.removesuffix("_s")
        self._frames_key = f"{stem}_frames"
        self._shown_key = f"{stem}_shown_s"

    def on_enter(self, ctx: TrialContext) -> None:
        self._t0 = ctx.clock.now()
        self._grace = _grace_s(ctx, "HoldFixation", self._missing_grace_s)
        self._gaps.start(ctx)
        self._duration = self.foreperiod.sample(ctx.rng)
        # What the draw comes to on this display, and what was shown: the
        # hold's first flip to the flip that replaced it, both read when
        # flip() returned. Written when that second flip happens, whichever
        # way the hold ends, so a hold that broke says how long it lasted. A
        # hold that ended before any frame of it was flipped was shown for 0.
        if ctx.frame_period_s is not None:
            ctx.record[self._frames_key] = whole_frames(self._duration, ctx.frame_period_s)
        self._shown_from: float | None = None
        self._ended = False

        def first_flip(t: float) -> None:
            if not self._ended:
                self._shown_from = t

        ctx.on_next_flip(first_flip)
        # Through record_once, not a bare assignment: a second hold writing
        # the same column is what lost kde-vergence its foreperiod, and it
        # must not happen in silence again.
        record_once(
            ctx,
            self._duration_record_key,
            self._duration,
            phase="HoldFixation",
            argument="duration_record_key",
        )
        if self._onset_event is not None:
            ctx.emit_on_flip(self._onset_event)

    def on_frame(self, ctx: TrialContext) -> str | Outcome:
        # Checked before the completion check below, deliberately: even on the
        # frame the hold would otherwise finish on, an unverifiable sample is a
        # break, never a lucky completion.
        gaze = ctx.inputs.gaze
        self._gaps.note(ctx, ctx.clock.now(), gaze is None)
        status = f"{self._prefix}_status"
        if gaze is None:
            open_s = self._gaps.open_s
            if not (self._grace > 0 and open_s is not None and open_s <= self._grace):
                ctx.record[status] = HOLD_TRACK_LOST
                self._record_shown(ctx)
                return self._on_track_lost
            # Within the grace: neither a break nor a completion.
            draw_stimuli(ctx, [self._fixation_key, *self._concurrent])
            return PhaseAction.CONTINUE
        if not ctx.regions[self._region].contains(gaze):
            ctx.record[status] = HOLD_GAZE_LEFT
            self._record_shown(ctx)
            return self._on_break
        # Then the time, before drawing: on the frame it runs out the next
        # phase draws instead, so the hold is on screen for its duration and
        # not one frame more. The gaze read on this frame was checked above,
        # so the hold is verified up to the start of its last frame.
        if ctx.time_up(self._t0, self._duration):
            ctx.record[status] = HOLD_HELD
            self._record_shown(ctx)
            return ctx.end_undrawn(PhaseAction.ADVANCE)
        draw_stimuli(ctx, [self._fixation_key, *self._concurrent])
        return PhaseAction.CONTINUE

    def _record_shown(self, ctx: TrialContext) -> None:
        """Record, at the next flip, how long the hold was on screen."""
        self._ended = True
        shown_from = self._shown_from

        def replaced(t: float) -> None:
            ctx.record[self._shown_key] = 0.0 if shown_from is None else t - shown_from

        ctx.on_next_flip(replaced)


class StimulusResponse:
    """Show the stimulus and measure when gaze leaves the fixation window.

    **What is measured is the window exit time, not saccade onset.** The
    phase ends on the first frame whose gaze sample is no longer verifiably
    inside the window. That is later than the moment the eye began to move
    by the time the eye took to cross the window's edge (which grows with
    the window's radius and shrinks with the saccade's speed), by the
    tracker's own delay in delivering the sample, and by up to a frame of
    waiting to be read. It is the figure the session acts on while it runs
    (the latency bounds below, the next phase's start), and offline it is a
    control: the saccade's onset is measured afterwards from the recorded
    samples (``alhazen.analysis.saccades``), and the two are compared.

    It is measured from the *flip* that showed the stimulus
    (``ctx.record["t_<onset_event>"]``, stamped by the engine after the flip),
    never from the Python call that drew it. Its other end is the frame
    loop's clock on the frame that read the departing sample: the time the
    sample was read, to a frame, not the time the tracker took it and not the
    time the eye began to move. The latency bounds below compare that figure.

    It is recorded as ``<rt_record_key>_window_exit_frame``
    (``rt_ms_window_exit_frame``: milliseconds, frame read time), and under
    ``rt_record_key`` itself (``rt_ms``) with the same value, as it has
    always been; ``legacy_rt_column=False`` leaves that second column out,
    for a task that wants no column named a reaction time holding a window
    exit. The status and gap columns keep their names either way.

    **A frame with no gaze sample.** Two rules, chosen by ``on_track_lost``:

    - None, the default and the rule before review 1.2: a frame with no
      sample is "not verifiably inside", so the phase ends on it as a
      response and records that frame's reaction time. One dropped tracker
      sample is then scored as a saccade. ``<rt_record_key>_status`` is
      ``sample_missing`` on such a trial, so an analysis can exclude it.
    - an Outcome: a frame with no sample is unknown and is never a response.
      It is waited out for ``missing_grace_s`` (default None: about two
      frames, as :class:`HoldFixation` counts them). If gaze comes back
      inside the window the phase carries on; if it comes back outside, that
      sample is the departure and ``<rt_record_key>_gap_before_ms`` is the
      gap it followed (the eye left at some time within it). If it does not
      come back within the grace, or the timeout runs out while it is gone,
      the trial ends as ``on_track_lost`` with no reaction time and status
      ``track_lost``. A blink at the response is therefore unmeasured, not a
      response.

    **Latency bounds**, both off by default. ``min_latency_s`` with
    ``on_anticipation``: a departure sooner than that after the onset flip —
    including an eye already outside the window when the stimulus came on —
    keeps its reaction time on the record, has status ``anticipation`` and
    ends the trial as ``on_anticipation``. That outcome may not have
    ``success=True``: reward follows ``success``, and an anticipation is not
    rewarded. ``max_latency_s`` with ``on_late``: a departure later than
    that is recorded the same way with status ``late`` and ends as
    ``on_late``. Under the default rule a response that ended on a missing
    sample keeps status ``sample_missing`` and is still ruled on by the
    bounds.

    ``<rt_record_key>_status`` is written on every trial the phase ends
    (``RESPONSE_STATUSES``), and the phase's gaps as
    ``<rt_record_key>_n_gaps``, ``_gap_max_ms`` and ``_gap_total_ms``.

    ``timeout_s`` is how long the stimulus is on screen on a trial with no
    departure: to the nearest frame (``ctx.time_up``, counted from the flip
    before the stimulus's first frame), after which the trial ends as
    ``on_timeout`` and the stimulus goes off. Gaze is read at the start of
    each frame and departure is checked before the time, so the last
    departure counted is the one read at the start of the stimulus's last
    frame on screen: up to one frame before ``timeout_s``. Before 2.5 the
    stimulus stayed up two frames past the timeout and a departure read at
    the timeout counted.

    Where the eye *left from* is recorded too, as
    ``<depart_region>_x_dva``/``_y_dva``. A saccade is a displacement, and a
    displacement measured from an assumed origin is an assumption: the eye
    sits wherever the subject's fixation and the calibration put it, which is
    near the fixation point and not on it. The last sample verifiably inside
    the window is that origin, and it is the honest one.
    """

    # The subject answers this phase with an eye movement: the live monitor's
    # result line says "Saccade", not "No response", for a plan holding one
    # (session/runner.py). A task's own gaze-response phase sets the same.
    response_by_gaze = True

    name = "stimulus_response"

    def __init__(
        self,
        stimulus_key: str,
        depart_region: str = "fixation",
        timeout_s: float = 1.0,
        on_timeout: Outcome | None = None,
        onset_event: str = "STIM_ON",
        response_event: str | None = "RESPONSE_ONSET",
        rt_record_key: str = "rt_ms",
        concurrent: list[str] | None = None,
        start_record_prefix: str | None = None,
        *,
        on_track_lost: Outcome | None = None,
        missing_grace_s: float | None = None,
        min_latency_s: float | None = None,
        on_anticipation: Outcome | None = None,
        max_latency_s: float | None = None,
        on_late: Outcome | None = None,
        legacy_rt_column: bool = True,
    ) -> None:
        if on_timeout is None:
            raise ValueError("StimulusResponse needs an on_timeout outcome")
        _check_grace("StimulusResponse", missing_grace_s)
        if on_track_lost is None:
            if missing_grace_s is not None:
                raise ValueError(
                    "StimulusResponse(missing_grace_s=...) needs on_track_lost: the outcome for "
                    "a trial whose gaze sample stays missing past the grace. Without it a "
                    "missing sample ends the phase as a response at once (the legacy rule)"
                )
        else:
            _outcome("StimulusResponse", "on_track_lost", on_track_lost)
        for bound, value, label, outcome in (
            ("min_latency_s", min_latency_s, "on_anticipation", on_anticipation),
            ("max_latency_s", max_latency_s, "on_late", on_late),
        ):
            if (value is None) != (outcome is None):
                raise ValueError(
                    f"StimulusResponse takes {bound} and {label} together: the bound and the "
                    f"outcome of a response outside it (got {bound}={value!r}, "
                    f"{label}={outcome!r})"
                )
            if value is not None:
                _outcome("StimulusResponse", label, outcome)
                if not (math.isfinite(value) and value >= 0):
                    raise ValueError(f"StimulusResponse: {bound} must be >= 0 s, got {value!r}")
        if on_anticipation is not None and on_anticipation.success is True:
            raise ValueError(
                f"StimulusResponse(on_anticipation={on_anticipation.name}) has success=True, and "
                "reward follows success: an anticipation is recorded and not rewarded. Give it "
                "an outcome with success=False or None"
            )
        if (
            min_latency_s is not None
            and max_latency_s is not None
            and max_latency_s <= min_latency_s
        ):
            raise ValueError(
                f"StimulusResponse: max_latency_s={max_latency_s} must be greater than "
                f"min_latency_s={min_latency_s}"
            )
        self._on_track_lost = on_track_lost
        self._missing_grace_s = missing_grace_s
        self._min_latency_s = min_latency_s
        self._on_anticipation = on_anticipation
        self._max_latency_s = max_latency_s
        self._on_late = on_late
        # rt_record_key is also the prefix of the status and gap columns.
        column_prefix(
            "StimulusResponse",
            "rt_record_key",
            rt_record_key,
            (*_GAP_SUFFIXES, "status", "gap_before_ms", "window_exit_frame"),
        )
        self._legacy_rt_column = legacy_rt_column
        self._gaps = _Gaps(rt_record_key)
        self._stimulus_key = stimulus_key
        self._depart_region = depart_region
        self._timeout_s = timeout_s
        self._on_timeout = on_timeout
        self._onset_event = onset_event
        self._response_event = response_event
        self._rt_record_key = rt_record_key
        self._concurrent = list(concurrent or [])
        # Named after the region departed from, so a task that launches from
        # somewhere other than a fixation point gets columns that say so.
        self._start_prefix = start_record_prefix or depart_region

    def on_enter(self, ctx: TrialContext) -> None:
        # What the timeout is counted from: the flip before the stimulus's
        # first frame. Not the onset stamp, which is the flip OF that frame —
        # counting from it would leave the stimulus up one frame longer.
        self._t0 = ctx.clock.now()
        ctx.emit_on_flip(self._onset_event)
        self._launch: tuple[float, float] | None = None
        if self._on_track_lost is not None:
            self._grace = _grace_s(ctx, "StimulusResponse", self._missing_grace_s)
        self._gaps.start(ctx)

    def on_frame(self, ctx: TrialContext) -> str | Outcome:
        now = ctx.clock.now()
        gaze = ctx.inputs.gaze
        self._gaps.note(ctx, now, gaze is None)
        status = f"{self._rt_record_key}_status"
        inside = ctx.regions[self._depart_region].contains(gaze)
        if inside:
            # Latched every frame, including the frames before the flip: the
            # sample that matters is the last one still in the window, and
            # departure is detected on the frame after it.
            self._launch = gaze
        if gaze is None and self._on_track_lost is not None:
            # Unknown, never a response. Waited out for the grace; past it,
            # or at the timeout, nothing was measured.
            open_s = self._gaps.open_s
            if not (self._grace > 0 and open_s is not None and open_s <= self._grace):
                ctx.record[status] = RESPONSE_TRACK_LOST
                return self._on_track_lost
            if ctx.time_up(self._t0, self._timeout_s):
                ctx.record[status] = RESPONSE_TRACK_LOST
                return ctx.end_undrawn(self._on_track_lost)
            draw_stimuli(ctx, [self._stimulus_key, *self._concurrent])
            return PhaseAction.CONTINUE
        onset_t = ctx.record.get(f"t_{self._onset_event.lower()}")
        # Before the stimulus's first flip there is no honest onset time to
        # measure a reaction from, so departure is only judged after it.
        if onset_t is not None and not inside:
            # A departure ends the phase on this frame, which is shown, as it
            # always was: the next phase starts on the frame after.
            draw_stimuli(ctx, [self._stimulus_key, *self._concurrent])
            latency_s = now - onset_t
            # Flip to the frame that read the departing sample: the window
            # exit time, on the frame loop's clock. Under the legacy name too
            # unless the task asked for it to be left out.
            ctx.record[f"{self._rt_record_key}_window_exit_frame"] = latency_s * 1000.0
            if self._legacy_rt_column:
                ctx.record[self._rt_record_key] = latency_s * 1000.0
            ctx.record[f"{self._rt_record_key}_gap_before_ms"] = self._gaps.just_closed_s * 1000.0
            self._record_launch(ctx)
            if self._response_event is not None:
                ctx.emit_on_flip(self._response_event)
            then: str | Outcome = PhaseAction.ADVANCE
            ruling = RESPONSE_DEPARTED
            if self._min_latency_s is not None and latency_s < self._min_latency_s:
                assert self._on_anticipation is not None  # the constructor pairs them
                then, ruling = self._on_anticipation, RESPONSE_ANTICIPATION
            elif self._max_latency_s is not None and latency_s > self._max_latency_s:
                assert self._on_late is not None
                then, ruling = self._on_late, RESPONSE_LATE
            # The legacy rule only: what ended the phase was a frame with no
            # sample, and the status says that whatever the bounds ruled.
            ctx.record[status] = RESPONSE_SAMPLE_MISSING if gaze is None else ruling
            return then
        # The time only after the departure check: a departure read on the
        # frame the timeout runs out on is still a response. Asked before
        # drawing, so the stimulus is on screen for timeout_s and no longer.
        if ctx.time_up(self._t0, self._timeout_s):
            ctx.record[status] = RESPONSE_NONE
            return ctx.end_undrawn(self._on_timeout)
        draw_stimuli(ctx, [self._stimulus_key, *self._concurrent])
        return PhaseAction.CONTINUE

    def _record_launch(self, ctx: TrialContext) -> None:
        """Where the saccade started, in degrees.

        Nothing is written when no sample was ever verified inside the window
        — a trial whose origin is unknown must read as unknown, not as the
        centre of the screen.
        """
        if self._launch is None:
            return
        ctx.record[f"{self._start_prefix}_x_dva"] = ctx.screen.px2deg(self._launch[0])
        ctx.record[f"{self._start_prefix}_y_dva"] = ctx.screen.px2deg(self._launch[1])


class LandingCheck:
    """Wait for gaze to enter the target region — *not* where the saccade ends.

    .. warning::
       The endpoint recorded on a hit is the **first sample inside the
       region**, taken on the frame gaze crosses into it — mid-flight, for any
       window generous enough to catch a real saccade. With a 3° window a 5°
       saccade enters it 2–3° short of where it comes to rest, and that
       crossing point is what ``endpoint_x/y_dva`` and ``endpoint_error_dva``
       say. This phase answers "did the eye pass through the target?". For
       where the eye *landed*, and any analysis that filters on landing
       error, use :class:`LandingSample`. Kept as it is because experiments
       already depend on its timing and its columns.

    Where gaze arrives is recorded whether or not it was inside the target —
    on a timeout from the last verifiable sample. Recording only successful
    arrivals would leave a dataset of exactly the trials that agreed with the
    hypothesis.

    ``timeout_s`` is how long the phase is on screen without a hit, to the
    nearest frame (``ctx.time_up``); a hit read on the frame it runs out on
    still counts, since gaze is checked before the time.

    ``endpoint_dwell_s`` makes the endpoint the eye's position after the
    saccade instead. The phase still waits for gaze to enter the region, then
    runs for ``endpoint_dwell_s`` more (to the nearest frame; the frame it
    runs out on is read and not shown) and records the last measured sample
    as the endpoint. The verdict is whether *that* sample is in the region,
    so an eye that passed through and came to rest outside is a miss. The
    crossing sample is kept as ``<prefix>_entry_x_dva``/``_y_dva``, and
    LANDED is emitted at the end of the dwell, on a hit. The timeout applies
    to entering only: once the eye is in, the dwell runs to its end. None,
    the default, records the crossing as before. ``<prefix>_rule`` says
    which the row used (``first_in_window`` or ``after_dwell``). The dwell
    is a fixed time, not a detected saccade offset: :class:`LandingSample`
    has that.

    ``<prefix>_dwell_samples``, on every ``after_dwell`` row, is how many
    measured samples were read after the entry frame, through the end of the
    dwell (0 on a trial that timed out before entering). When a row that
    entered has none (a blink or a track loss right after the crossing) the
    endpoint is unknown: the crossing is not presented as where the eye came
    to rest. ``<prefix>_measured`` is False, no endpoint position or error is
    written (the entry columns are), and the verdict is ``on_unmeasured``
    when one is given and ``on_miss`` when not.

    ``on_unmeasured`` is the verdict for a trial with no endpoint to judge:
    that one, and a timeout on which no gaze sample was read at all during
    the phase (a blink or a track loss through the whole window). The trial
    is then unmeasured rather than a miss. None, the default, ends it as
    ``on_miss`` as before. ``<prefix>_measured`` is False on such a trial
    either way.

    The phase's gaps are ``<prefix>_n_gaps``, ``<prefix>_gap_max_ms`` and
    ``<prefix>_gap_total_ms``.
    """

    # The subject answers this phase with an eye movement: the live monitor's
    # result line says "Saccade", not "No response", for a plan holding one
    # (session/runner.py). A task's own gaze-response phase sets the same.
    response_by_gaze = True

    name = "landing_check"

    def __init__(
        self,
        region: str = "target",
        timeout_s: float = 0.5,
        on_hit: Outcome | str | None = None,
        on_miss: Outcome | str | None = None,
        stimulus_keys: list[str] | None = None,
        landed_event: str | None = "LANDED",
        record_prefix: str = "endpoint",
        *,
        endpoint_dwell_s: float | None = None,
        on_unmeasured: Outcome | str | None = None,
    ) -> None:
        if endpoint_dwell_s is not None and not (
            math.isfinite(endpoint_dwell_s) and endpoint_dwell_s > 0
        ):
            raise ValueError(
                f"LandingCheck: endpoint_dwell_s must be > 0 s, got {endpoint_dwell_s!r}; leave "
                "it None to record the first sample inside the region"
            )
        self._dwell_s = endpoint_dwell_s
        self._on_unmeasured = (
            None
            if on_unmeasured is None
            else _landing_verdict("LandingCheck", "on_unmeasured", on_unmeasured, both=False)
        )
        column_prefix("LandingCheck", "record_prefix", record_prefix, _LANDING_CHECK_SUFFIXES)
        self._gaps = _Gaps(record_prefix)
        # Either may be PhaseAction.ADVANCE instead of an Outcome: the
        # endpoint is on the record either way (``<prefix>_in_target``), and a
        # trial that shows feedback needs the next phase to read it and end
        # the trial, rather than this one ending it first. Anything else is
        # refused here, by the check LandingSample uses: CONTINUE in
        # particular is not "carry on" but "never end on a hit" — the phase
        # would loop to its timeout and record the hit as a miss.
        self._on_hit = _landing_verdict("LandingCheck", "on_hit", on_hit)
        self._on_miss = _landing_verdict("LandingCheck", "on_miss", on_miss)
        self._region = region
        self._timeout_s = timeout_s
        self._stimulus_keys = list(stimulus_keys or [])
        self._landed_event = landed_event
        self._prefix = record_prefix

    def on_enter(self, ctx: TrialContext) -> None:
        self._t0 = ctx.clock.now()
        self._last_gaze: tuple[float, float] | None = None
        # With endpoint_dwell_s: when gaze entered the region, and where.
        self._entered_t: float | None = None
        self._entry: tuple[float, float] | None = None
        # Measured samples read after the entry frame, through the dwell.
        self._dwell_samples = 0
        self._gaps.start(ctx)

    def _record_endpoint(
        self, ctx: TrialContext, gaze: tuple[float, float] | None, in_target: bool
    ) -> None:
        ctx.record[f"{self._prefix}_in_target"] = in_target
        ctx.record[f"{self._prefix}_measured"] = gaze is not None
        ctx.record[f"{self._prefix}_rule"] = (
            ENDPOINT_FIRST_IN_WINDOW if self._dwell_s is None else ENDPOINT_AFTER_DWELL
        )
        if self._entry is not None:
            ctx.record[f"{self._prefix}_entry_x_dva"] = ctx.screen.px2deg(self._entry[0])
            ctx.record[f"{self._prefix}_entry_y_dva"] = ctx.screen.px2deg(self._entry[1])
        if self._dwell_s is not None:
            ctx.record[f"{self._prefix}_dwell_samples"] = self._dwell_samples
        if gaze is None:
            return
        # Degrees, not pixels: a saccade endpoint in px is meaningless
        # across rigs, and Screen's conversion is the exact inverse of the
        # one that placed the target.
        ctx.record[f"{self._prefix}_x_dva"] = ctx.screen.px2deg(gaze[0])
        ctx.record[f"{self._prefix}_y_dva"] = ctx.screen.px2deg(gaze[1])
        # How far it missed by, as one number. The coordinates alone cannot be
        # averaged across a condition that moves the target: a task with left
        # and right targets averages its endpoints to roughly zero and reports
        # perfect aim. A distance from the target the trial was actually given
        # stays meaningful however the trials are grouped.
        center = ctx.regions[self._region].center
        ctx.record[f"{self._prefix}_error_dva"] = ctx.screen.px2deg(
            math.hypot(gaze[0] - center[0], gaze[1] - center[1])
        )

    def on_frame(self, ctx: TrialContext) -> str | Outcome:
        now = ctx.clock.now()
        self._gaps.note(ctx, now, ctx.inputs.gaze is None)
        if ctx.inputs.gaze is not None:
            # Latched every frame, so a track loss right before the timeout
            # still leaves a real position to fall back on.
            self._last_gaze = ctx.inputs.gaze
        if self._entered_t is not None:
            assert self._dwell_s is not None
            if ctx.inputs.gaze is not None:
                self._dwell_samples += 1
            # The dwell after entry: the sample read when it runs out is the
            # endpoint (the last measured one, on a frame with none), judged
            # where the eye is then and not where it crossed.
            if ctx.time_up(self._entered_t, self._dwell_s):
                if self._dwell_samples == 0:
                    # Nothing was read after the crossing (a blink or a track
                    # loss right behind it): the crossing is not where the
                    # eye came to rest, so there is no endpoint.
                    self._record_endpoint(ctx, None, in_target=False)
                    return ctx.end_undrawn(
                        self._on_miss if self._on_unmeasured is None else self._on_unmeasured
                    )
                hit = ctx.regions[self._region].contains(self._last_gaze)
                self._record_endpoint(ctx, self._last_gaze, in_target=hit)
                if hit and self._landed_event is not None:
                    ctx.emit_on_flip(self._landed_event)
                return ctx.end_undrawn(self._on_hit if hit else self._on_miss)
            draw_stimuli(ctx, self._stimulus_keys)
            return PhaseAction.CONTINUE
        if self._dwell_s is not None and ctx.regions[self._region].contains(ctx.inputs.gaze):
            self._entered_t = now
            self._entry = ctx.inputs.gaze
            draw_stimuli(ctx, self._stimulus_keys)
            return PhaseAction.CONTINUE
        if ctx.regions[self._region].contains(ctx.inputs.gaze):
            # A hit ends the phase on this frame, which is shown, as it
            # always was.
            draw_stimuli(ctx, self._stimulus_keys)
            self._record_endpoint(ctx, ctx.inputs.gaze, in_target=True)
            if self._landed_event is not None:
                ctx.emit_on_flip(self._landed_event)
            return self._on_hit
        # The time after the hit check, before drawing: the frame the timeout
        # runs out on is not shown, so the phase lasts timeout_s.
        if ctx.time_up(self._t0, self._timeout_s):
            self._record_endpoint(ctx, self._last_gaze, in_target=False)
            if self._last_gaze is None and self._on_unmeasured is not None:
                return ctx.end_undrawn(self._on_unmeasured)
            return ctx.end_undrawn(self._on_miss)
        draw_stimuli(ctx, self._stimulus_keys)
        return PhaseAction.CONTINUE


# Where a landing is measured from: a fixed point in centered px, or a
# function of the trial context for a figure that moves (read on the frame the
# landing is judged, so it is where the figure was *then*).
Reference = tuple[float, float] | Callable[[TrialContext], tuple[float, float]]


def _landing_verdict(
    phase: str, label: str, verdict: Outcome | str | None, *, both: bool = True
) -> Outcome | str:
    """A verdict a landing phase (``phase``, named in the error) can end
    with: an Outcome, or PhaseAction.ADVANCE.

    Checked at construction, because anything else would only show up with
    a subject in the rig: None or a typo fails on the frame the landing is
    judged, and CONTINUE never ends the phase at all — LandingCheck would
    loop until its timeout and then report the hit as a miss.
    """
    if isinstance(verdict, Outcome):
        return verdict
    if verdict == PhaseAction.ADVANCE:
        return PhaseAction.ADVANCE
    needs = "needs both on_hit and on_miss" if both else f"takes {label} as a verdict"
    raise ValueError(
        f"{phase} {needs}, and {label} is {verdict!r} — "
        "pass an Outcome each, or PhaseAction.ADVANCE to let a following phase "
        "(TrialFeedback, a pursuit) run"
    )


class LandingSample:
    """Record where the saccade came to rest, and judge *that* against the
    target.

    :class:`LandingCheck` stops on the first frame gaze is inside the region,
    which is mid-flight for any window wide enough to catch a real saccade.
    This phase ignores the region until the movement is over, keeps the last
    valid gaze sample on every frame, and tests that one endpoint once, at the
    end. It ends in exactly one of two ways:

    - **fixed dwell** (``dwell_s``): ``dwell_s`` after saccade onset — long
      enough for any saccade in the task to have finished;
    - **saccade offset** (``settle_speed_dva_per_s`` with ``max_wait_s``): on
      the first *new* gaze sample whose speed since the previous new sample is
      below the threshold, or at ``max_wait_s`` after onset if the eye never
      settles. For a task whose next phase (a pursuit) starts at the landing
      and cannot wait out a fixed dwell.

    The settle rule counts only frames that carried a new sample, told apart
    by ``InputFrame.gaze_t``: a display frame with no new sample repeats the
    last position, and a speed computed across that repeat is a false zero
    that would end the phase mid-saccade. Speed is distance over the real
    time between the two samples, never over the nominal frame period. A
    missing sample (a blink, a track loss) is never settled — the blink rule
    — and also forgets the previous sample, because a speed across a gap in
    the data says nothing about the eye.

    Saccade onset is the flip-stamped time ``ctx.record["t_<onset_event>"]``:
    by default ``RESPONSE_ONSET``, which :class:`StimulusResponse` emits when
    gaze leaves the fixation window. ``onset_event=None`` times from this
    phase's own start instead.

    The dwell and the cap are counted from that time with ``ctx.time_up``,
    before drawing. Straight after a ``StimulusResponse``, RESPONSE_ONSET is
    the flip just before this phase's first frame, so the phase is on screen
    for ``dwell_s`` (or up to ``max_wait_s``), to the nearest frame, and the
    landing is judged on the sample read ``dwell_s`` after onset — the frame
    on which the time runs out is read, judged and not drawn. A settled eye
    (the offset mode) ends the phase on the frame it is seen, which is shown,
    as before.

    ``depart_region`` names the window the saccade starts from (usually
    ``"fixation"``), and makes the phase wait for the eye to leave it. Under
    the blink rule a blink at the cue reads as departure, so it stamps the
    onset while the eye is still at fixation; without this option the first
    slow sample after the blink "settles" there and the trial ends as a miss
    at fixation. With it, a valid sample inside the window has not left yet:

    - it is never the endpoint — the endpoint is the last valid sample
      *outside* the window, and when there is none ``<prefix>_measured`` is
      False, exactly as when no valid sample arrived at all;
    - it never settles, however still the eye is;
    - it *does* stay in the speed chain, as the previous sample for the next
      one: the speed from inside the window to outside it is the saccade's
      own speed, so the first sample outside is judged on it rather than
      excused for having no predecessor.

    The dwell and the cap still run from the stamped onset: an eye that has
    not left by then is not measured, never a landing at fixation. Where the
    two windows overlap, a sample in the overlap has not left. Refused, since
    no landing could ever be a hit: a departure window that is the target
    itself (at construction), and one that contains the point the verdict is
    centred on — the target's centre or a fixed reference — when the trial
    starts. A moving figure's position is only known at the landing, so a
    callable reference is not checked. A name the trial has no region for is
    refused when the trial starts, too. ``None``, the default, leaves every
    sample eligible.

    Records, under ``record_prefix`` (default ``endpoint``, the same names
    :class:`LandingCheck` writes, so an analysis reads either):

    - ``<prefix>_measured``: False when no valid sample arrived at all (with
      ``depart_region``, none outside it). Then nothing else about the
      endpoint is written — a trial whose landing is unknown must read as
      unknown, not as the centre of the screen — and the verdict is
      ``on_unmeasured`` when one is given, and a miss when not (the default,
      the blink rule, and the only behavior before review 1.2).
    - ``<prefix>_n_gaps`` / ``_gap_max_ms`` / ``_gap_total_ms``: the frames
      this phase read with no gaze sample.
    - ``<prefix>_in_target``: the verdict.
    - ``<prefix>_x_dva`` / ``_y_dva`` / ``_error_dva``: the endpoint, and its
      distance from the reference.
    - ``<prefix>_latency_ms``: from saccade onset to the endpoint sample.
    - ``<prefix>_reference_x_dva`` / ``_y_dva``: what the error was measured
      from — for a moving figure, the only record of where it was.
    - ``<prefix>_settled`` (saccade-offset mode only): False when the phase
      ended at ``max_wait_s`` rather than on a settled sample; the endpoint is
      then the last valid sample (outside ``depart_region``, when given),
      judged the same way, and this column is what lets an analysis exclude
      it.

    ``reference`` is where the landing is measured from, in centered px, or a
    callable taking the ``TrialContext`` for a figure that moves. It defaults
    to the region's centre. When given, the verdict is "within the region's
    radius of the reference": the named region supplies the tolerance, the
    reference supplies where it is.
    """

    # The subject answers this phase with an eye movement: the live monitor's
    # result line says "Saccade", not "No response", for a plan holding one
    # (session/runner.py). A task's own gaze-response phase sets the same.
    response_by_gaze = True

    name = "landing_sample"

    def __init__(
        self,
        region: str = "target",
        on_hit: Outcome | str | None = None,
        on_miss: Outcome | str | None = None,
        *,
        dwell_s: float | None = None,
        settle_speed_dva_per_s: float | None = None,
        max_wait_s: float | None = None,
        onset_event: str | None = "RESPONSE_ONSET",
        depart_region: str | None = None,
        reference: Reference | None = None,
        stimulus_keys: list[str] | None = None,
        landed_event: str | None = "LANDED",
        record_prefix: str = "endpoint",
        on_unmeasured: Outcome | str | None = None,
    ) -> None:
        self._on_unmeasured = (
            None
            if on_unmeasured is None
            else _landing_verdict("LandingSample", "on_unmeasured", on_unmeasured, both=False)
        )
        column_prefix("LandingSample", "record_prefix", record_prefix, _LANDING_SAMPLE_SUFFIXES)
        self._gaps = _Gaps(record_prefix)
        # Either verdict may be PhaseAction.ADVANCE instead of an Outcome, as
        # in LandingCheck: the verdict is on the record either way, and a
        # trial that shows feedback or starts a pursuit at the landing needs
        # the next phase to run rather than this one ending the trial.
        self._on_hit = _landing_verdict("LandingSample", "on_hit", on_hit)
        self._on_miss = _landing_verdict("LandingSample", "on_miss", on_miss)
        # The window the eye leaves and the window it should land in are two
        # different places. Named as one, every sample on the target would
        # count as "not left yet", and no landing could ever be a hit.
        if depart_region is not None and depart_region == region:
            raise ValueError(
                f"depart_region={depart_region!r} is the target region itself: every sample on "
                "the target would count as the eye not having left yet, so no landing could "
                "ever be a hit. Name the window the saccade starts from (usually 'fixation'), "
                "or leave depart_region=None"
            )
        # Exactly one way of ending. Both given would leave it undecided which
        # one wins; neither would leave the phase with no end at all.
        if (dwell_s is None) == (settle_speed_dva_per_s is None):
            raise ValueError(
                "LandingSample ends one of two ways: pass exactly one of dwell_s (a fixed "
                "dwell from saccade onset) or settle_speed_dva_per_s together with max_wait_s "
                f"(at saccade offset); got dwell_s={dwell_s!r}, "
                f"settle_speed_dva_per_s={settle_speed_dva_per_s!r}"
            )
        if dwell_s is not None:
            # A zero dwell would sample the eye at onset — the launch point,
            # never a landing.
            if dwell_s <= 0:
                raise ValueError(f"dwell_s must be > 0 s, got {dwell_s}")
            if max_wait_s is not None:
                raise ValueError(
                    "max_wait_s caps the saccade-offset mode only; with dwell_s the dwell is "
                    "when the phase ends. Drop max_wait_s, or use settle_speed_dva_per_s"
                )
        if settle_speed_dva_per_s is not None:
            if settle_speed_dva_per_s <= 0:
                raise ValueError(
                    f"settle_speed_dva_per_s must be > 0 deg/s, got {settle_speed_dva_per_s}"
                )
            # No default cap: an eye that never slows below threshold (a
            # drift, a pursuit, a noisy tracker) would hold the trial forever.
            if max_wait_s is None or max_wait_s <= 0:
                raise ValueError(
                    "settle_speed_dva_per_s needs max_wait_s > 0: the time after onset to stop "
                    f"waiting for an eye that never settles (got max_wait_s={max_wait_s!r})"
                )
        self._region = region
        self._dwell_s = dwell_s
        self._settle_speed = settle_speed_dva_per_s
        self._max_wait_s = max_wait_s
        self._onset_event = onset_event
        self._depart_region = depart_region
        self._reference = reference
        self._stimulus_keys = list(stimulus_keys or [])
        self._landed_event = landed_event
        self._prefix = record_prefix

    def on_enter(self, ctx: TrialContext) -> None:
        if self._onset_event is None:
            self._onset_t = ctx.clock.now()
        else:
            key = f"t_{self._onset_event.lower()}"
            onset_t = ctx.record.get(key)
            if onset_t is None:
                # Loud rather than falling back to "now": a dwell timed from
                # the wrong moment is a wrong measurement that looks right.
                raise ValueError(
                    f"LandingSample times the landing from ctx.record[{key!r}], and no earlier "
                    f"phase emitted {self._onset_event}. Put a StimulusResponse with "
                    f"response_event={self._onset_event!r} before it, name the event that marks "
                    "saccade onset with onset_event=, or pass onset_event=None to time from "
                    "this phase's start"
                )
            self._onset_t = float(onset_t)
        self._check_depart_region(ctx)
        # The last valid sample that has left the departure window, and its
        # time: the endpoint, whenever the phase ends.
        self._endpoint: tuple[tuple[float, float], float] | None = None
        # Saccade-offset mode only: the previous NEW sample, the other end of
        # the next speed measurement.
        self._previous: tuple[tuple[float, float], float] | None = None
        self._gaps.start(ctx)

    def _check_depart_region(self, ctx: TrialContext) -> None:
        """Refuse, before the first frame, a departure window this trial
        cannot use: one it does not have, or one no landing could leave."""
        if self._depart_region is None:
            return
        depart = ctx.regions.get(self._depart_region)
        if depart is None:
            # Checked here rather than left to a KeyError on some later
            # frame: the list of what the trial does have is what makes a
            # typo obvious.
            raise ValueError(
                f"LandingSample(depart_region={self._depart_region!r}) names a region this trial "
                f"does not have; its regions are {sorted(ctx.regions)}. Fix the name, or add "
                "the region in build_trial"
            )
        # Where the verdict is centred, when that is known before the landing:
        # the target's centre, or a fixed reference. A moving figure is only
        # read when the landing is judged, so it cannot be checked here.
        if callable(self._reference):
            return
        centre = self._reference_px(ctx)
        if depart.contains(centre):
            raise ValueError(
                f"LandingSample's verdict is centred at {centre} px, inside depart_region "
                f"{self._depart_region!r} (centre {depart.center}, radius {depart.radius} px): "
                "an eye that landed there would count as never having left, so no landing "
                "could be a hit. Use a departure window that leaves the target outside it, or "
                "depart_region=None"
            )

    def _has_left(self, ctx: TrialContext, gaze: tuple[float, float] | None) -> bool:
        """True for a valid sample that is outside the departure window (or
        any valid sample, when there is none): one that can be a landing."""
        if gaze is None:
            return False  # the blink rule: an unverifiable eye has landed nowhere
        if self._depart_region is None:
            return True
        return not ctx.regions[self._depart_region].contains(gaze)

    def on_frame(self, ctx: TrialContext) -> str | Outcome:
        now = ctx.clock.now()
        gaze, gaze_t = ctx.inputs.gaze, ctx.inputs.gaze_t
        self._gaps.note(ctx, now, gaze is None)
        if gaze is not None and gaze_t is None and self._settle_speed is not None:
            raise ValueError(
                "LandingSample(settle_speed_dva_per_s=...) needs InputFrame.gaze_t to tell a "
                "new gaze sample from a repeated one, and this frame has a position without "
                "a time. The session's input provider sets it; a hand-built provider or a "
                "scripted InputFrame must set gaze_t too"
            )
        # Whether this sample can be a landing at all. Without a departure
        # window, any valid sample can; with one, a sample still inside it
        # cannot — a blink or a drift stamped the onset, and the saccade is
        # still to come.
        has_left = self._has_left(ctx, gaze)
        if has_left:
            assert gaze is not None  # _has_left is False for a blink
            # Latched on every frame, the target region ignored: the endpoint
            # is wherever the eye was last seen (having left) when the phase
            # ends. A dwell has no use for sample times, so the frame's time
            # stands in when a provider supplies none.
            self._endpoint = (gaze, gaze_t if gaze_t is not None else now)

        if self._settle_speed is not None:
            assert self._max_wait_s is not None  # the constructor guarantees it
            # Settle before the cap: a sample that settles on the very frame
            # the cap expires is still a real saccade offset.
            if self._settles(ctx, gaze, gaze_t, has_left):
                # A settled eye ends the phase on this frame, which is shown,
                # as it always was — drawn first, so a moving reference is
                # judged where this frame puts it.
                draw_stimuli(ctx, self._stimulus_keys)
                return self._finish(ctx, settled=True)
            # The cap, before drawing: the frame it runs out on is judged
            # (its sample is the last) and not shown, so the phase lasts at
            # most max_wait_s from onset. Nothing is drawn or advanced on it,
            # so a moving reference is judged where it was last shown.
            if ctx.time_up(self._onset_t, self._max_wait_s):
                return ctx.end_undrawn(self._finish(ctx, settled=False))
            draw_stimuli(ctx, self._stimulus_keys)
            return PhaseAction.CONTINUE

        assert self._dwell_s is not None
        # The dwell, the same way: judged on the sample read dwell_s after
        # onset, on a frame that is not shown.
        if ctx.time_up(self._onset_t, self._dwell_s):
            return ctx.end_undrawn(self._finish(ctx, settled=None))
        draw_stimuli(ctx, self._stimulus_keys)
        return PhaseAction.CONTINUE

    def _settles(
        self,
        ctx: TrialContext,
        gaze: tuple[float, float] | None,
        gaze_t: float | None,
        has_left: bool,
    ) -> bool:
        """True when this frame carries a NEW sample, outside the departure
        window, slower than the threshold."""
        if gaze is None or gaze_t is None:
            # The blink rule: an unverifiable eye is never settled. The
            # previous sample is dropped too — the next valid one has nothing
            # honest to be compared with across the gap.
            self._previous = None
            return False
        previous = self._previous
        if previous is not None:
            if gaze_t == previous[1]:
                # The same sample again: no new information, and a speed
                # computed from it would be a false zero.
                return False
            if gaze_t < previous[1]:
                raise ValueError(
                    f"gaze sample times went backwards ({previous[1]} s, then {gaze_t} s): "
                    "InputFrame.gaze_t must be the sample's time on the session clock, which "
                    "only moves forward. Check the tracker backend or input provider"
                )
        # Every new valid sample joins the chain, including one still inside
        # the departure window: the speed from the last sample inside it to
        # the first outside is the saccade's own speed, the honest measure
        # for that first sample.
        self._previous = (gaze, gaze_t)
        if previous is None:
            return False  # a speed needs two samples
        if not has_left:
            # Still inside the departure window: the eye has not landed,
            # however still it is.
            return False
        threshold = self._settle_speed
        assert threshold is not None  # only called in saccade-offset mode
        (x0, y0), t0 = previous
        # Real time between the two samples, not the frame period: a tracker
        # sample can arrive late, early or twice in one frame's span.
        distance_dva = ctx.screen.px2deg(math.hypot(gaze[0] - x0, gaze[1] - y0))
        return distance_dva / (gaze_t - t0) < threshold

    def _reference_px(self, ctx: TrialContext) -> tuple[float, float]:
        if self._reference is None:
            center: tuple[float, float] = ctx.regions[self._region].center
            return center
        if callable(self._reference):
            return self._reference(ctx)
        return self._reference

    def _finish(self, ctx: TrialContext, settled: bool | None) -> str | Outcome:
        """Record the endpoint, judge it, and end the phase with the verdict."""
        p = self._prefix
        reference = self._reference_px(ctx)
        # The window is the named region's radius around the reference: the
        # region itself when the reference is its centre, and the same
        # tolerance carried along with a figure that moves.
        window = CircleRegion(reference, ctx.regions[self._region].radius)
        position = self._endpoint[0] if self._endpoint is not None else None
        hit = window.contains(position)  # None is outside: the blink rule

        ctx.record[f"{p}_measured"] = self._endpoint is not None
        ctx.record[f"{p}_in_target"] = hit
        ctx.record[f"{p}_reference_x_dva"] = ctx.screen.px2deg(reference[0])
        ctx.record[f"{p}_reference_y_dva"] = ctx.screen.px2deg(reference[1])
        if settled is not None:
            ctx.record[f"{p}_settled"] = settled
        if self._endpoint is not None:
            (x, y), t = self._endpoint
            # Degrees, and a distance as well as the coordinates, for the
            # reasons LandingCheck gives: px mean nothing across rigs, and
            # coordinates average away across targets on opposite sides.
            ctx.record[f"{p}_x_dva"] = ctx.screen.px2deg(x)
            ctx.record[f"{p}_y_dva"] = ctx.screen.px2deg(y)
            ctx.record[f"{p}_error_dva"] = ctx.screen.px2deg(
                math.hypot(x - reference[0], y - reference[1])
            )
            ctx.record[f"{p}_latency_ms"] = (t - self._onset_t) * 1000.0
            # Emitted only for a real landing: a trial that saw no eye, or
            # whose eye never settled before the cap, did not "land".
            if self._landed_event is not None and settled is not False:
                ctx.emit_on_flip(self._landed_event)
        if self._endpoint is None and self._on_unmeasured is not None:
            return self._on_unmeasured
        return self._on_hit if hit else self._on_miss


def region_center_px(ctx: TrialContext, region: str) -> tuple[float, float]:
    """Convenience for tasks placing a stimulus on a named region."""
    value: Any = ctx.regions[region].center
    return value
